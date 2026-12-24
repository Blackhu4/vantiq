"""Daily question: the server's own questions, opinions, trivia and guessing games, once a day in a channel."""
from __future__ import annotations

import io
import json
import logging
import random
import time
from datetime import date
from typing import Any

import discord

from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import extras, guess, mini_games as mg
from bot.services.webdata import WebError

logger = logging.getLogger("bot.question")
_rng = random.SystemRandom()
KINDS = ("own", "opinion", "trivia", "song", "artist", "number")
TRIES = {"trivia": 1, "song": 5, "artist": 5, "number": 7, "own": 5}
MAX_WAITING, MAX_STORED = 5, 300       # per member; per server
TEXT = speaker({
    "title": ("❓ Question of the day", "❓ Napi kérdés", "❓ Frage des Tages", "❓ 今日の質問"),
    "song": ("🎵 What is the title of this song?", "🎵 Mi ennek a zenének a címe?", "🎵 Wie heißt dieses Lied?", "🎵 この曲のタイトルは？"),
    "artist": ("🎤 Who sings this song?", "🎤 Ki az előadója ennek a zenének?", "🎤 Wer singt dieses Lied?", "🎤 この曲を歌っているのは誰？"),
    "number": ("🔢 I'm thinking of a number between 1 and 100. Which one is it?", "🔢 Gondoltam egy számra 1 és 100 között. Melyik az?", "🔢 Ich denke an eine Zahl zwischen 1 und 100. Welche ist es?", "🔢 1 から 100 の間の数字を思い浮かべました。いくつでしょう？"),
    "tries": ("Press the button and send your answer. You have {n} tries.", "Nyomd meg a gombot, és írd be a tipped. {n} próbálkozásod van.", "Klicke auf den Button und schick deine Antwort. Du hast {n} Versuche.", "ボタンを押して答えを送ろう。挑戦は {n} 回まで。"),
    "one": ("You can choose once.", "Egyszer választhatsz.", "Du kannst einmal wählen.", "選べるのは 1 回だけです。"),
    "open": ("Tell us in the thread!", "Írd le a szálban!", "Schreib es in den Thread!", "スレッドで教えてください！"),
    "openhere": ("Tell us here!", "Írd le ide!", "Schreib es hier!", "ここで教えてください！"),
    "by": ("Sent in by {name}", "Beküldte: {name}", "Eingesendet von {name}", "投稿者: {name}"),
    "reward": ("Right answer: {n} 🪙", "Helyes válasz: {n} 🪙", "Richtige Antwort: {n} 🪙", "正解: {n} 🪙"),
    "thread": ("Question of the day", "Napi kérdés", "Frage des Tages", "今日の質問"),
    "answer": ("✅ The answer was: **{answer}**", "✅ A helyes válasz: **{answer}**", "✅ Die Antwort war: **{answer}**", "✅ 正解: **{answer}**"),
    "winners": ("🏆 Right: {who}", "🏆 Eltalálta: {who}", "🏆 Richtig: {who}", "🏆 正解者: {who}"),
    "nobody": ("Nobody got it.", "Senki nem találta el.", "Niemand hat es gewusst.", "正解者はいませんでした。"),
    "yesterday": ("Last question: **{answer}**", "Előző kérdés: **{answer}**", "Letzte Frage: **{answer}**", "前回の答え: **{answer}**"),
    "b_answer": ("Answer", "Válasz", "Antworten", "答える"),
    "b_send": ("Send in a question", "Kérdés beküldése", "Frage einsenden", "質問を送る"),
    "over": ("This question is closed.", "Ez a kérdés már lezárult.", "Diese Frage ist geschlossen.", "この質問は締め切られました。"),
    "right": ("🎉 That's right!{coins}", "🎉 Eltaláltad!{coins}", "🎉 Richtig!{coins}", "🎉 正解です！{coins}"),
    "wrong": ("❌ That's not it. Tries left: {n}", "❌ Nem ez az. Maradt próbálkozás: {n}", "❌ Leider falsch. Versuche übrig: {n}", "❌ 違います。残り {n} 回"),
    "bigger": ("⬆️ The number is bigger. Tries left: {n}", "⬆️ A szám nagyobb. Maradt próbálkozás: {n}", "⬆️ Die Zahl ist größer. Versuche übrig: {n}", "⬆️ もっと大きい数字です。残り {n} 回"),
    "smaller": ("⬇️ The number is smaller. Tries left: {n}", "⬇️ A szám kisebb. Maradt próbálkozás: {n}", "⬇️ Die Zahl ist kleiner. Versuche übrig: {n}", "⬇️ もっと小さい数字です。残り {n} 回"),
    "lost": ("❌ That's not it. The answer comes with the next question.", "❌ Nem ez az. A megoldás a következő kérdéssel érkezik.", "❌ Leider falsch. Die Lösung kommt mit der nächsten Frage.", "❌ 違います。答えは次の質問で発表します。"),
    "already": ("You already got it right! 🎉", "Már eltaláltad! 🎉", "Du hast es schon richtig! 🎉", "すでに正解しています！ 🎉"),
    "notries": ("You have no tries left. Come back for the next question!", "Nincs több próbálkozásod. Várunk a következő kérdésnél!", "Du hast keine Versuche mehr. Bis zur nächsten Frage!", "挑戦回数を使い切りました。次の質問をお楽しみに！"),
    "digits": ("Send a whole number between 1 and 100.", "Egész számot írj 1 és 100 között.", "Schick eine ganze Zahl zwischen 1 und 100.", "1 から 100 の整数を入力してください。"),
})
# Opinions: there is no wrong answer. English, Hungarian, German, Japanese.
OPINIONS: list[tuple[str, str, str, str]] = [
    ("Which game could you play forever?", "Melyik játékkal tudnál örökké játszani?", "Welches Spiel könntest du ewig spielen?", "ずっと遊んでいられるゲームは？"),
    ("Which superpower would you choose, and why?", "Melyik szuperképességet választanád, és miért?", "Welche Superkraft würdest du wählen und warum?", "超能力を一つ選ぶなら何？その理由は？"),
    ("What was the best thing that happened to you this week?", "Mi volt a legjobb dolog, ami ezen a héten történt veled?", "Was war das Beste, das dir diese Woche passiert ist?", "今週一番良かった出来事は？"),
    ("Pizza or burger?", "Pizza vagy hamburger?", "Pizza oder Burger?", "ピザ派？バーガー派？"),
    ("Which country would you like to visit?", "Melyik országba utaznál el szívesen?", "Welches Land würdest du gern besuchen?", "行ってみたい国はどこ？"),
    ("Early bird or night owl?", "Korán kelő vagy éjszakai bagoly vagy?", "Frühaufsteher oder Nachteule?", "朝型？夜型？"),
    ("Which song is stuck in your head at the moment?", "Melyik dal jár mostanában a fejedben?", "Welches Lied hast du gerade im Kopf?", "最近頭から離れない曲は？"),
    ("Which film can you watch again and again?", "Melyik filmet tudod újra és újra megnézni?", "Welchen Film kannst du immer wieder sehen?", "何度でも観られる映画は？"),
    ("Which food can't you stand?", "Melyik ételt nem tudod megenni?", "Welches Essen magst du gar nicht?", "どうしても苦手な食べ物は？"),
    ("If you could have dinner with anybody, who would it be?", "Ha bárkivel vacsorázhatnál, ki lenne az?", "Mit wem würdest du gern einmal zu Abend essen?", "誰とでも夕食を食べられるなら誰と？"),
    ("Summer or winter?", "Nyár vagy tél?", "Sommer oder Winter?", "夏と冬、どっちが好き？"),
    ("Which app do you use the most?", "Melyik alkalmazást használod a legtöbbet?", "Welche App nutzt du am meisten?", "一番よく使うアプリは？"),
    ("What would you do with one million?", "Mit kezdenél egymillióval?", "Was würdest du mit einer Million machen?", "100万もらったら何に使う？"),
    ("What was your first game ever?", "Mi volt a legelső játékod?", "Was war dein allererstes Spiel?", "人生で最初に遊んだゲームは？"),
    ("Cats or dogs?", "Macska vagy kutya?", "Katzen oder Hunde?", "猫派？犬派？"),
    ("Which skill would you like to learn?", "Mit szeretnél megtanulni?", "Was würdest du gern lernen?", "身につけたいスキルは？"),
    ("What do you do when you're bored?", "Mit csinálsz, amikor unatkozol?", "Was machst du, wenn dir langweilig ist?", "暇なとき何をしてる？"),
    ("Which series would you recommend to everybody?", "Melyik sorozatot ajánlanád mindenkinek?", "Welche Serie würdest du allen empfehlen?", "みんなにおすすめしたいドラマやアニメは？"),
    ("Past or future: where would you travel in time?", "Múlt vagy jövő: hova utaznál az időben?", "Vergangenheit oder Zukunft: Wohin würdest du reisen?", "過去と未来、行くならどっち？"),
    ("What is your favourite snack?", "Mi a kedvenc rágcsálnivalód?", "Was ist dein Lieblingssnack?", "好きなおやつは？"),
    ("Which emoji do you use the most?", "Melyik emojit használod a legtöbbször?", "Welches Emoji benutzt du am häufigsten?", "一番よく使う絵文字は？"),
    ("What made you laugh last?", "Min nevettél legutóbb?", "Worüber hast du zuletzt gelacht?", "最近笑ったことは？"),
    ("Which place feels like home to you?", "Hol érzed magad igazán otthon?", "Wo fühlst du dich zu Hause?", "一番落ち着く場所は？"),
    ("Tea, coffee or something else?", "Tea, kávé vagy valami más?", "Tee, Kaffee oder etwas anderes?", "お茶、コーヒー、それとも別のもの？"),
    ("Which subject did you like the most at school?", "Melyik tantárgyat szeretted a legjobban?", "Welches Schulfach mochtest du am liebsten?", "一番好きだった教科は？"),
    ("Which game world would you live in?", "Melyik játék világában élnél?", "In welcher Spielwelt würdest du leben?", "住むならどのゲームの世界？"),
    ("What are you proud of this month?", "Mire vagy büszke ebben a hónapban?", "Worauf bist du diesen Monat stolz?", "今月、誇りに思うことは？"),
    ("How did you find this server?", "Hogyan találtál rá erre a szerverre?", "Wie hast du diesen Server gefunden?", "このサーバーをどうやって見つけた？"),
    ("What would the perfect weekend look like?", "Milyen lenne a tökéletes hétvégéd?", "Wie sieht dein perfektes Wochenende aus?", "理想の週末の過ごし方は？"),
    ("Keyboard and mouse or controller?", "Billentyűzet és egér, vagy kontroller?", "Tastatur und Maus oder Controller?", "キーボードとマウス派？コントローラー派？"),
]
_COL = {"en": 0, "hu": 1, "de": 2, "ja": 3}


def state(cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(cfg.get("question_state") or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def coins(cfg: dict[str, Any]) -> int:
    return max(0, min(10_000, int(cfg.get("question_reward") or 0)))


async def build(bot: Any, cfg: dict[str, Any], guild_id: int, lang: str, kind: str, used: list[str]) -> tuple[dict[str, Any], bytes | None] | None:
    """One question of this kind: its state and, for songs, the preview. None when there is none at the moment."""
    if kind == "own":
        rows = await bot.db.list_questions(guild_id, "approved")
        if not rows:
            return None
        row = rows[0]   # the oldest first, so everybody gets their turn
        return {"kind": "own", "id": row["id"], "text": row["text"], "answer": [row["answer"]] if row["answer"] else [], "by": row["user_id"]}, None
    if kind == "opinion":
        col = _COL.get(lang, 0)
        fresh = [i for i in range(len(OPINIONS)) if f"o{i}" not in used] or list(range(len(OPINIONS)))
        i = _rng.choice(fresh)
        return {"kind": kind, "text": OPINIONS[i][col], "answer": [], "mark": f"o{i}"}, None
    if kind == "trivia":
        fresh = [i for i in range(len(mg.TRIVIA)) if f"t{i}" not in used] or list(range(len(mg.TRIVIA)))
        i = _rng.choice(fresh)
        text, right, wrong = mg.TRIVIA[i][1 if lang == "hu" else 0]
        choices = [right, *wrong]
        _rng.shuffle(choices)
        return {"kind": kind, "text": text, "answer": [right], "choices": choices, "mark": f"t{i}"}, None
    if kind == "number":
        return {"kind": kind, "text": TEXT(lang, "number"), "answer": [str(_rng.randint(1, 100))]}, None
    try:
        song, sound = await guess.pick(bot.session, lang, {u[2:] for u in used if u.startswith("s:")})
    except WebError as exc:
        logger.info("Nincs zene a napi kérdéshez: %s", exc.kind)
        return None
    answers = [song.title] if kind == "song" else guess.artists(song.artist)
    return {"kind": kind, "text": TEXT(lang, kind), "answer": answers, "shown": f"{song.artist} - {song.title}", "link": song.link, "cover": song.cover, "mark": "s:" + guess.key(song)}, sound


def solution(now: dict[str, Any]) -> str:
    return str(now.get("shown") or (now.get("answer") or [""])[0])


def view(now: dict[str, Any], cfg: dict[str, Any], lang: str, closed: bool = False) -> discord.ui.View | None:
    """The buttons work after a restart: the cog listens for their ids."""
    out = discord.ui.View(timeout=None)
    if not closed and now.get("answer"):
        for i, choice in enumerate(now.get("choices") or []):
            out.add_item(discord.ui.Button(label=choice[:80], style=discord.ButtonStyle.secondary, custom_id=f"vantiq:dq:c{i}", row=0))
        if not now.get("choices"):
            out.add_item(discord.ui.Button(label=TEXT(lang, "b_answer"), emoji="✍️", style=discord.ButtonStyle.primary, custom_id="vantiq:dq:answer"))
    if not closed and cfg["question_submit"]:
        out.add_item(discord.ui.Button(label=TEXT(lang, "b_send"), emoji="📨", style=discord.ButtonStyle.secondary, custom_id="vantiq:dq:send", row=1 if now.get("choices") else 0))
    return out if out.children else None


def card(now: dict[str, Any], cfg: dict[str, Any], lang: str, author: str = "", thread: bool = False, before: str = "") -> discord.Embed:
    lines = [f"## {now['text']}", ""]
    if now.get("choices"):
        lines.append(TEXT(lang, "one"))
    elif now.get("answer"):
        lines.append(TEXT(lang, "tries", n=TRIES[now["kind"]]))
    else:
        lines.append(TEXT(lang, "open" if thread else "openhere"))
    if now.get("answer") and coins(cfg):
        lines.append(TEXT(lang, "reward", n=coins(cfg)))
    if before:
        lines += ["", "-# " + before]
    out = discord.Embed(title=TEXT(lang, "title"), description="\n".join(lines)[:4096], color=discord.Color.from_str(cfg.get("question_color") or cfg["card_color"]))
    if author:
        out.set_footer(text=TEXT(lang, "by", name=author)[:200])
    return out


async def close(bot: Any, guild: discord.Guild, cfg: dict[str, Any], lang: str) -> str:
    """End the running question: its message shows the answer and who got it. Returns the answer in one line."""
    now = state(cfg)
    if not now.get("message_id"):
        return ""
    channel = guild.get_channel(int(now.get("channel_id") or 0))
    if not now.get("answer"):
        text = None
    else:
        rows = [r for r in await bot.db.question_answers(guild.id, now["message_id"]) if r["correct"]]
        who = " ".join(f"<@{r['user_id']}>" for r in rows[:30]) + (f" +{len(rows) - 30}" if len(rows) > 30 else "")
        text = TEXT(lang, "answer", answer=discord.utils.escape_markdown(solution(now))) + "\n" + (TEXT(lang, "winners", who=who) if rows else TEXT(lang, "nobody"))
    if channel is not None:
        try:
            with literal():
                message = channel.get_partial_message(int(now["message_id"]))
                if text is None:
                    await message.edit(view=None)
                else:
                    done = discord.Embed(title=TEXT(lang, "title"), description=f"## {now['text']}\n\n{text}"[:4096], color=0x95A5A6, url=now.get("link") or None)
                    if now.get("cover"):
                        done.set_thumbnail(url=now["cover"])
                    await message.edit(embed=done, view=None)
        except discord.HTTPException:
            pass   # the message was deleted
    return TEXT(lang, "yesterday", answer=discord.utils.escape_markdown(solution(now))) if now.get("answer") else ""


async def post(bot: Any, guild: discord.Guild, cfg: dict[str, Any], today: date, kind: str | None = None) -> str | None:
    """Close the last question and send a new one. Returns what went wrong, or None."""
    channel = guild.get_channel(int(cfg["question_channel_id"] or 0))
    if not isinstance(channel, discord.TextChannel):
        return "channel"
    rights = channel.permissions_for(guild.me)
    if not (rights.view_channel and rights.send_messages and rights.embed_links):
        return "rights"
    lang, old = await bot.db.get_language(guild.id, channel.id), state(cfg)
    used = list(old.get("used") or [])
    kinds = [k for k in extras.words(cfg["question_kinds"]) if k in KINDS]
    order = [kind] if kind else (["own"] if "own" in kinds else []) + _rng.sample([k for k in kinds if k != "own"], len([k for k in kinds if k != "own"]))
    found = None
    for name in order:
        if name in ("song", "artist") and not rights.attach_files:
            continue
        found = await build(bot, cfg, guild.id, lang, name, used)
        if found:
            break
    if not found:
        return "empty"
    now, sound = found
    before = await close(bot, guild, cfg, lang)
    author = guild.get_member(int(now["by"])) if now.get("by") else None
    threaded = not now["answer"] and bool(cfg["question_thread"]) and rights.create_public_threads
    role = guild.get_role(int(cfg["question_role_id"] or 0))
    kwargs: dict[str, Any] = {"embed": card(now, cfg, lang, author.display_name if author else "", threaded, before), "allowed_mentions": discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False)}
    buttons = view(now, cfg, lang)
    if buttons:
        kwargs["view"] = buttons
    if sound:
        kwargs["file"] = discord.File(io.BytesIO(sound), "vantiq-guess.m4a" if sound[4:8] == b"ftyp" else "vantiq-guess.mp3")
    with literal():
        message = await channel.send(role.mention if role else None, **kwargs)
    if now["kind"] == "own":
        await bot.db.set_question(guild.id, now["id"], "used")
    now.update(day=today.isoformat(), channel_id=channel.id, message_id=message.id, at=int(time.time()), used=[*used, now.get("mark") or ""][-60:] if now.get("mark") else used)
    await bot.db.update_extras(guild.id, question_state=json.dumps(now, ensure_ascii=False))
    if threaded:
        try:
            await message.create_thread(name=f"{TEXT(lang, 'thread')} · {now['text']}"[:100], auto_archive_duration=1440)
        except discord.HTTPException as exc:
            logger.info("A napi kérdés szála nem jött létre (guild=%d): %s", guild.id, exc)
    return None


async def answer(bot: Any, guild_id: int, user_id: int, message_id: int, text: str, lang: str) -> str:
    """Check one answer and pay a right one. Returns the reply for the member."""
    cfg = await extras.load(bot.db, guild_id)
    now = state(cfg)
    if now.get("message_id") != message_id or not now.get("answer"):
        return TEXT(lang, "over")
    if now.get("choices") and text.isdecimal() and int(text) < len(now["choices"]):
        text = now["choices"][int(text)]
    limit, row = TRIES[now["kind"]], await bot.db.get_question_answer(guild_id, message_id, user_id)
    if row and row["correct"]:
        return TEXT(lang, "already")
    if row and row["tries"] >= limit:
        return TEXT(lang, "notries")
    number = now["kind"] == "number"
    if number and not (text.strip().isdecimal() and 1 <= int(text) <= 100):
        return TEXT(lang, "digits")
    good = int(text) == int(now["answer"][0]) if number else text in now["answer"] if now.get("choices") else guess.right(now["answer"], text)
    await bot.db.save_question_answer(guild_id, message_id, user_id, text[:200], good, int(time.time()))
    if good:
        pay = coins(cfg)
        if pay:
            await bot.db.add_coins(guild_id, user_id, pay)
        return TEXT(lang, "right", coins=f"  +{pay} 🪙" if pay else "")
    left = limit - (row["tries"] if row else 0) - 1
    if left <= 0:
        return TEXT(lang, "lost")
    return TEXT(lang, ("bigger" if int(text) < int(now["answer"][0]) else "smaller") if number else "wrong", n=left)
