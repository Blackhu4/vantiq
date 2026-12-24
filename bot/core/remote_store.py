"""MongoDB or Redis as the place where the data lives.

The bot's queries are SQL, so SQLite stays the engine it works with, on a local working copy. With DATABASE_URL set,
the external database holds the real data: every changed row is written there within seconds, and a new or empty
machine is filled from there before the bot starts. Nothing in the rest of the code has to know about it.

* SQLite triggers note which rows changed (table ``_sync_log``), also when the external database is down.
* ``revision`` grows with every write. A copy whose revision differs from the external one is old and is replaced
  (after a backup of the file), so two machines can be used one after the other, but not at the same time.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import aiosqlite

logger = logging.getLogger("bot.database")
CHUNK = 500
FILES = ("branding.json", "sale_calendar.json")   # small settings files next to the database


class RemoteError(RuntimeError):
    """The external database can't be used; the text is for the log."""


class Store(Protocol):
    """Blocking calls; they run in a thread."""

    def meta(self) -> dict[str, Any]: ...
    def write(self, changes: dict[str, dict[int, dict[str, Any] | None]], meta: dict[str, Any]) -> None: ...
    def tables(self) -> list[str]: ...
    def rows(self, table: str) -> Any: ...
    def clear(self) -> None: ...
    def close(self) -> None: ...


def _pack(value: Any) -> Any:
    return {"$b64": base64.b64encode(value).decode()} if isinstance(value, bytes) else value


def _unpack(value: Any) -> Any:
    return base64.b64decode(value["$b64"]) if isinstance(value, dict) and "$b64" in value else value


class RedisStore:
    """One hash per table: ``vantiq:t:<table>`` with the row number as field and the row as JSON."""

    def __init__(self, url: str, name: str, client: Any = None) -> None:
        if client is None:
            try:
                import redis
            except ImportError as exc:
                raise RemoteError("a Redis használatához: pip install redis") from exc
            client = redis.Redis.from_url(url, socket_timeout=20, socket_connect_timeout=10)
        self.db, self.name = client, name

    def meta(self) -> dict[str, Any]:
        raw = self.db.get(f"{self.name}:meta")
        return json.loads(raw) if raw else {}

    def write(self, changes: dict[str, dict[int, dict[str, Any] | None]], meta: dict[str, Any]) -> None:
        pipe = self.db.pipeline(transaction=True)   # MULTI: all of it or nothing
        for table, rows in changes.items():
            pipe.sadd(f"{self.name}:tables", table)
            gone = [str(k) for k, v in rows.items() if v is None]
            kept = {str(k): json.dumps({c: _pack(x) for c, x in v.items()}, ensure_ascii=False) for k, v in rows.items() if v is not None}
            if gone:
                pipe.hdel(f"{self.name}:t:{table}", *gone)
            if kept:
                pipe.hset(f"{self.name}:t:{table}", mapping=kept)
        pipe.set(f"{self.name}:meta", json.dumps(meta))
        pipe.execute()

    def tables(self) -> list[str]:
        return [t.decode() if isinstance(t, bytes) else t for t in self.db.smembers(f"{self.name}:tables")]

    def rows(self, table: str) -> Any:
        for key, raw in self.db.hscan_iter(f"{self.name}:t:{table}", count=CHUNK):
            yield int(key), {c: _unpack(x) for c, x in json.loads(raw).items()}

    def clear(self) -> None:
        for table in self.tables():
            self.db.delete(f"{self.name}:t:{table}")
        self.db.delete(f"{self.name}:tables", f"{self.name}:meta")

    def close(self) -> None:
        self.db.close()


class MongoStore:
    """One collection per table, the row number is ``_id``."""

    def __init__(self, url: str, name: str, client: Any = None) -> None:
        try:
            import pymongo
        except ImportError as exc:
            raise RemoteError("a MongoDB használatához: pip install pymongo") from exc
        self.py = pymongo
        self.client = client if client is not None else pymongo.MongoClient(url, serverSelectionTimeoutMS=10_000, appname="Vantiq")
        path = urlparse(url).path.strip("/")
        self.db = self.client[path or name]

    def meta(self) -> dict[str, Any]:
        return {k: v for k, v in (self.db["_vantiq"].find_one({"_id": "meta"}) or {}).items() if k != "_id"}

    def write(self, changes: dict[str, dict[int, dict[str, Any] | None]], meta: dict[str, Any]) -> None:
        for table, rows in changes.items():
            work = [self.py.DeleteOne({"_id": k}) if v is None else self.py.ReplaceOne({"_id": k}, {"row": v}, upsert=True) for k, v in rows.items()]
            for at in range(0, len(work), CHUNK):
                self.db[f"t_{table}"].bulk_write(work[at:at + CHUNK], ordered=False)
        # Last: if the connection breaks before this, the same rows are simply written again.
        self.db["_vantiq"].replace_one({"_id": "meta"}, meta, upsert=True)

    def tables(self) -> list[str]:
        return [n[2:] for n in self.db.list_collection_names() if n.startswith("t_")]

    def rows(self, table: str) -> Any:
        for doc in self.db[f"t_{table}"].find({}, batch_size=CHUNK):
            yield int(doc["_id"]), {c: bytes(x) if isinstance(x, bytes) else x for c, x in doc["row"].items()}

    def clear(self) -> None:
        for table in self.tables():
            self.db.drop_collection(f"t_{table}")
        self.db.drop_collection("_vantiq")

    def close(self) -> None:
        self.client.close()


def open_store(url: str, name: str) -> Store | None:
    scheme = urlparse(url).scheme
    if not url or scheme in ("sqlite", "file"):
        return None
    if scheme in ("redis", "rediss", "unix"):
        return RedisStore(url, name)
    if scheme in ("mongodb", "mongodb+srv"):
        return MongoStore(url, name)
    raise RemoteError(f"ismeretlen DATABASE_URL típus: {scheme or url[:20]!r} (mongodb://, mongodb+srv://, redis:// vagy rediss:// kell)")


class RemoteSync:
    def __init__(self, conn: aiosqlite.Connection, path: Path, store: Store, files: Path | None = None, every: float = 2.0) -> None:
        self.conn, self.path, self.store, self.files, self.every = conn, path, store, files, every
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.revision, self.writer = 0, ""
        self.last_ok = 0.0
        self.error: str | None = None
        self._stamps: dict[str, float] = {}

    async def _all(self, sql: str, args: tuple = ()) -> list[Any]:
        async with self.conn.execute(sql, args) as cur:
            return list(await cur.fetchall())

    async def _tables(self) -> list[str]:
        return [r[0] for r in await self._all("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '\\_sync%' ESCAPE '\\'")]

    # ---------------------------------------------------------------- start
    async def start(self) -> None:
        await self.conn.execute("PRAGMA recursive_triggers = ON")   # INSERT OR REPLACE has to report the row it removes
        await self.conn.execute("CREATE TABLE IF NOT EXISTS _sync_log (tbl TEXT NOT NULL, rid INTEGER NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (tbl, rid)) WITHOUT ROWID")
        await self.conn.execute("CREATE TABLE IF NOT EXISTS _sync_state (id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL, seq INTEGER NOT NULL, writer TEXT NOT NULL)")
        await self.conn.execute("INSERT OR IGNORE INTO _sync_state VALUES (1, 0, 0, ?)", (secrets.token_hex(8),))
        await self.conn.commit()
        self.revision, self.writer = tuple((await self._all("SELECT revision, writer FROM _sync_state"))[0])
        try:
            meta = await asyncio.to_thread(self.store.meta)
        except Exception as exc:  # noqa: BLE001 - every driver has its own errors
            if not self.revision:   # nothing here yet: starting empty would look like lost data
                raise RemoteError(f"a külső adatbázis nem érhető el: {exc}") from exc
            logger.error("A külső adatbázis most nem érhető el, a bot a helyi másolattal indul, és később pótolja: %s", exc)
            meta = {"revision": self.revision}
            self.error = str(exc)
        remote = int(meta.get("revision") or 0)
        if remote and not self._ours(meta):
            await self._restore(remote)
        await self._triggers()
        if not remote:
            await self._everything()
        self._task = asyncio.create_task(self._loop())

    def _ours(self, meta: dict[str, Any]) -> bool:
        """The revision this copy knows, or one more that this copy wrote itself just before a crash or a time-out."""
        remote = int(meta.get("revision") or 0)
        return remote == self.revision or remote == self.revision + 1 and meta.get("writer") == self.writer

    async def _triggers(self) -> None:
        for table in await self._tables():
            for event, row in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                extra = (f"UPDATE _sync_state SET seq = seq + 1; INSERT INTO _sync_log VALUES ('{table}', OLD.rowid, (SELECT seq FROM _sync_state)) "
                         "ON CONFLICT(tbl, rid) DO UPDATE SET n = excluded.n;" if event == "UPDATE" else "")   # a changed key moves the row
                await self.conn.execute(
                    f'CREATE TRIGGER IF NOT EXISTS "_sync_{table}_{event.lower()}" AFTER {event} ON "{table}" BEGIN {extra} '
                    f"UPDATE _sync_state SET seq = seq + 1; INSERT INTO _sync_log VALUES ('{table}', {row}.rowid, (SELECT seq FROM _sync_state)) "
                    "ON CONFLICT(tbl, rid) DO UPDATE SET n = excluded.n; END")
        await self.conn.commit()

    async def _everything(self) -> None:
        """First use: the existing SQLite data moves over."""
        for table in await self._tables():
            await self.conn.execute(f"INSERT INTO _sync_log SELECT '{table}', rowid, 0 FROM \"{table}\" WHERE true ON CONFLICT(tbl, rid) DO UPDATE SET n = excluded.n")
        await self.conn.commit()
        logger.info("A meglévő adatok átköltöznek a külső adatbázisba.")
        while await self.push():
            pass

    async def _restore(self, revision: int) -> None:
        tables = await self._tables()
        used = [t for t in tables if (await self._all(f'SELECT EXISTS (SELECT 1 FROM "{t}")'))[0][0]]
        if used and self.path.exists():
            await self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            backup = self.path.with_name(f"{self.path.stem}-before-sync-{int(time.time())}{self.path.suffix}")
            await asyncio.to_thread(shutil.copy2, self.path, backup)
            logger.warning("A helyi adatbázis nem egyezik a külsővel; a külső az érvényes. A helyi mentése: %s", backup.name)
        await self.conn.execute("PRAGMA foreign_keys = OFF")
        for row in await self._all("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE '\\_sync\\_%' ESCAPE '\\'"):
            await self.conn.execute(f'DROP TRIGGER "{row[0]}"')
        await self.conn.commit()
        count = 0
        try:
            for table in tables:
                await self.conn.execute(f'DELETE FROM "{table}"')
            for table in await asyncio.to_thread(self.store.tables):
                if table == "_files":
                    for _key, row in await asyncio.to_thread(lambda: list(self.store.rows("_files"))):
                        if self.files and row.get("name") in FILES:
                            (self.files / row["name"]).write_text(row["text"], "utf-8")
                    continue
                if table not in tables:
                    logger.warning("Ismeretlen tábla a külső adatbázisban, kihagyva: %s", table)
                    continue
                known = {c[1] for c in await self._all(f'PRAGMA table_info("{table}")')}
                reader = await asyncio.to_thread(lambda t=table: iter(self.store.rows(t)))
                while batch := await asyncio.to_thread(lambda r=reader: [x for _, x in zip(range(CHUNK), r)]):
                    for rid, row in batch:
                        columns = [c for c in row if c in known]
                        await self.conn.execute(f'INSERT INTO "{table}" (rowid, {", ".join(chr(34) + c + chr(34) for c in columns)}) VALUES (?{", ?" * len(columns)})',
                                                (rid, *(row[c] for c in columns)))
                        count += 1
            await self.conn.execute("DELETE FROM _sync_log")
            await self.conn.execute("UPDATE _sync_state SET revision = ?", (revision,))
            await self.conn.commit()
        except Exception as exc:
            await self.conn.rollback()   # the old local data is still complete
            raise RemoteError(f"az adatok nem tölthetők be a külső adatbázisból: {exc}") from exc
        finally:
            await self.conn.execute("PRAGMA foreign_keys = ON")
        self.revision = revision
        logger.info("%d sor betöltve a külső adatbázisból.", count)

    # ---------------------------------------------------------------- while running
    def _changed_files(self) -> dict[int, dict[str, Any] | None]:
        out: dict[int, dict[str, Any] | None] = {}
        for key, name in enumerate(FILES, 1):
            path = self.files / name if self.files else None
            if path is None or not path.exists():
                continue
            stamp = path.stat().st_mtime
            if self._stamps.get(name) != stamp:
                out[key] = {"name": name, "text": path.read_text("utf-8")}
                self._stamps[name] = stamp
        return out

    async def push(self) -> int:
        """Write the changed rows out. Returns how many entries were done; 0 means everything is saved."""
        async with self._lock:
            log = await self._all("SELECT tbl, rid, n FROM _sync_log ORDER BY n LIMIT ?", (CHUNK * 4,))
            files = await asyncio.to_thread(self._changed_files)
            if not log and not files:
                return 0
            changes: dict[str, dict[int, dict[str, Any] | None]] = {"_files": files} if files else {}
            wanted: dict[str, list[int]] = {}
            for table, rid, _n in log:
                wanted.setdefault(table, []).append(rid)
            for table, ids in wanted.items():
                rows: dict[int, dict[str, Any] | None] = dict.fromkeys(ids)
                for at in range(0, len(ids), CHUNK):
                    part = ids[at:at + CHUNK]
                    async with self.conn.execute(f'SELECT rowid AS _rid, * FROM "{table}" WHERE rowid IN ({",".join("?" * len(part))})', part) as cur:
                        for row in await cur.fetchall():
                            values = dict(row)
                            rows[values.pop("_rid")] = values
                changes[table] = rows
            revision = self.revision + 1
            try:
                meta = await asyncio.to_thread(self.store.meta)
                if not self._ours(meta):
                    raise RemoteError("egy másik bot is ír ebbe az adatbázisba; állítsd le az egyiket, és indítsd újra ezt")
                await asyncio.to_thread(self.store.write, changes, {"revision": revision, "writer": self.writer, "updated_at": int(time.time())})
            except Exception:
                for row in files.values():
                    self._stamps.pop(row["name"], None)   # type: ignore[index]
                raise
            # Rows that changed again meanwhile carry a higher number and stay in the log.
            await self.conn.executemany("DELETE FROM _sync_log WHERE tbl = ? AND rid = ? AND n = ?", [tuple(r) for r in log])
            await self.conn.execute("UPDATE _sync_state SET revision = ?", (revision,))
            await self.conn.commit()
            self.revision, self.last_ok = revision, time.time()
            if self.error:
                logger.info("A külső adatbázis újra elérhető, minden változás mentve.")
            self.error = None
            return len(log) + len(files)

    async def _loop(self) -> None:
        wait = self.every
        while True:
            await asyncio.sleep(wait)
            try:
                while await self.push() >= CHUNK * 4:
                    pass
                wait = self.every
            except Exception as exc:  # noqa: BLE001
                if self.error is None:
                    logger.error("A külső adatbázisba most nem lehet írni; a változások megmaradnak és később pótolódnak: %s", exc)
                self.error = str(exc) or type(exc).__name__
                wait = min(60.0, max(5.0, wait * 2))

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            while await self.push():
                pass
        except Exception as exc:  # noqa: BLE001
            logger.error("A legutolsó változások csak helyben vannak meg, a következő induláskor pótolódnak: %s", exc)
        await asyncio.to_thread(self.store.close)
