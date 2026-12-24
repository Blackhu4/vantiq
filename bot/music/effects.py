"""Sound effects of /audio: ffmpeg filters, for the running song and for uploaded files."""
from __future__ import annotations

from typing import NamedTuple


class Effect(NamedTuple):
    icon: str
    filters: str
    rate: float = 1.0       # how fast the song runs, so that the position stays right


def _speed(rate: float) -> str:
    return f"asetrate=48000*{rate},aresample=48000"


_SAFE = "alimiter=limit=0.9"   # never louder than this, also not for the distorted one
EFFECTS: dict[str, Effect] = {
    "8d": Effect("🎧", "apulsator=hz=0.09:amount=0.95,aecho=0.8:0.7:40:0.25"),
    "bassboost": Effect("🔊", f"bass=g=12:f=100:w=0.7,volume=0.8,{_SAFE}"),
    "distorted": Effect("💥", "acrusher=level_in=4:level_out=1:bits=6:mode=log:aa=1,bass=g=8,volume=2,alimiter=limit=0.7"),
    "lofi": Effect("📼", f"{_speed(.92)},highpass=f=120,lowpass=f=3200,acompressor=threshold=0.1:ratio=3,aecho=0.8:0.6:55:0.15,volume=1.4,{_SAFE}", .92),
    "nightcore": Effect("🌙", _speed(1.25), 1.25),
    "slowed": Effect("🐌", f"{_speed(.85)},aecho=0.8:0.75:70|130:0.3|0.18,{_SAFE}", .85),
    "vaporwave": Effect("🌴", f"{_speed(.8)},lowpass=f=9000,tremolo=f=0.8:d=0.15", .8),
    "chipmunk": Effect("🐿️", f"{_speed(1.4)},atempo={1 / 1.4:.5f}"),
    "deep": Effect("🐻", f"{_speed(.75)},atempo={1 / .75:.5f}"),
    "karaoke": Effect("🎤", f"pan=stereo|c0=c0-0.9*c1|c1=c1-0.9*c0,volume=1.6,{_SAFE}"),
    "reverb": Effect("⛪", f"aecho=0.8:0.85:60|110|180|260:0.4|0.3|0.22|0.15,{_SAFE}"),
    "treble": Effect("✨", f"treble=g=9:f=4000,{_SAFE}"),
    "vibrato": Effect("〰️", "vibrato=f=6.5:d=0.5"),
    "tremolo": Effect("📳", "tremolo=f=6:d=0.7"),
    "radio": Effect("📻", f"highpass=f=400,lowpass=f=2800,acompressor=threshold=0.08:ratio=6,volume=1.8,{_SAFE}"),
    "underwater": Effect("🌊", f"lowpass=f=420,vibrato=f=2:d=0.2,volume=1.7,{_SAFE}"),
    "fast": Effect("⏩", "atempo=1.5", 1.5),
    "slow": Effect("⏪", "atempo=0.75", .75),
}


def chain(name: str | None) -> list[str]:
    """The ffmpeg arguments of an effect."""
    effect = EFFECTS.get(name or "")
    return ["-af", f"aresample=48000,aformat=channel_layouts=stereo,{effect.filters}"] if effect else []


def rate(name: str | None) -> float:
    effect = EFFECTS.get(name or "")
    return effect.rate if effect else 1.0
