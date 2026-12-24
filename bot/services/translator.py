"""Short texts (headlines) in the language of a server.

Tried in this order: DeepL with the owner's own key (best quality, 500 000 characters a month are free), Google's public
translation address (the one /tts already uses for speech), MyMemory. Only public headlines are ever sent out.
"""
from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import Any

import aiohttp

from bot.services.webdata import WebError, get_json
from config import Config

logger = logging.getLogger("bot.translator")
KEEP, REST = 3000, 600
_known: OrderedDict[tuple[str, str], str] = OrderedDict()
_resting: dict[str, float] = {}     # engine -> when it may be asked again after a failure


async def _deepl(session: aiohttp.ClientSession, text: str, source: str, target: str) -> str:
    host = "api-free.deepl.com" if Config.DEEPL_API_KEY.endswith(":fx") else "api.deepl.com"
    async with session.post(f"https://{host}/v2/translate", json={"text": [text], **({} if source == "auto" else {"source_lang": source.upper()}), "target_lang": {"en": "EN-US"}.get(target, target.upper())},
                            headers={"Authorization": f"DeepL-Auth-Key {Config.DEEPL_API_KEY}"}, timeout=aiohttp.ClientTimeout(total=12)) as resp:
        if resp.status != 200:
            raise WebError("limit" if resp.status in (429, 456) else "down")
        return str((await resp.json())["translations"][0]["text"])


async def _google(session: aiohttp.ClientSession, text: str, source: str, target: str) -> str:
    data = await get_json(session, "https://translate.googleapis.com/translate_a/single", params={"client": "gtx", "sl": source, "tl": target, "dt": "t", "q": text}, keep=0)
    return "".join(part[0] for part in data[0] if part and part[0])


async def _mymemory(session: aiohttp.ClientSession, text: str, source: str, target: str) -> str:
    data = await get_json(session, "https://api.mymemory.translated.net/get", params={"q": text[:480], "langpair": f"{'Autodetect' if source == 'auto' else source}|{target}"}, keep=0)
    found = str(data["responseData"]["translatedText"])
    if str(data.get("responseStatus")) != "200" or found.startswith("MYMEMORY WARNING"):
        raise WebError("limit")
    return found


async def translate(session: Any, text: str, source: str, target: str) -> str | None:
    """The text in ``target``, or None when no service answers."""
    text = text.strip()
    if not text or source == target:
        return text
    key = (target, text)
    if key in _known:
        _known.move_to_end(key)
        return _known[key]
    for name, engine in (("deepl", _deepl), ("google", _google), ("mymemory", _mymemory)):
        if name == "deepl" and not Config.DEEPL_API_KEY or _resting.get(name, 0) > time.monotonic():
            continue
        try:
            found = (await engine(session, text, source, target)).strip()
        except (WebError, aiohttp.ClientError, TimeoutError, KeyError, IndexError, TypeError, ValueError) as exc:
            _resting[name] = time.monotonic() + REST
            logger.warning("Fordító nem elérhető (%s): %s", name, exc)
            continue
        if found:
            _known[key] = found
            while len(_known) > KEEP:
                _known.popitem(last=False)
            return found
    return None
