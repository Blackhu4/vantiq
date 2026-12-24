"""
Betűtípusok a képszerkesztő parancsokhoz.

Csak ténylegesen elérhető fontot kínálunk: induláskor megkeressük a fájlokat (a repóba
csomagolt, SIL OFL licencű fontok a ``bot/assets/fonts`` alatt, illetve néhány ismert
rendszerútvonal), és csak azokat regisztráljuk, amelyek betölthetők és tartalmazzák a
magyar ékezetes betűket (ő, ű ...). Ismeretlen / nem elérhető font -> alapértelmezett font.

Az esmBot ``futura``/``impact``/``arial``/``roboto`` választékának szabad megfelelői:
futura -> Jost (geometrikus, Futura-szerű), impact -> Anton, arial -> Arimo (Arial-metrikus),
roboto -> Roboto Condensed. A Futura / Impact / Arial maguk nem szabad licencűek, ezért nincsenek csomagolva.
"""

from __future__ import annotations

import io
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from PIL import ImageFont

logger = logging.getLogger("bot.image")

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
HUNGARIAN_SAMPLE = "áéíóöőúüűÁÉÍÓÖŐÚÜŰ"
_NOTDEF_PROBE = "\U000F0000"  # private use plane: no real font maps it -> renders .notdef


@dataclass(frozen=True, slots=True)
class FontSpec:
    key: str
    label: str
    candidates: tuple[str, ...]   # file name in FONT_DIR, or an absolute system path
    weight: int | None = None     # "wght" axis of variable fonts (700 = bold)


FONT_SPECS: tuple[FontSpec, ...] = (
    FontSpec("futura", "futura (Jost Bold)", (
        "Jost-Variable.ttf",
        "/usr/share/fonts/truetype/jost/Jost-Bold.ttf",
    ), 700),
    FontSpec("impact", "impact (Anton)", (
        "Anton-Regular.ttf",
        "/usr/share/fonts/truetype/google-fonts/Anton-Regular.ttf",
    )),
    FontSpec("arial", "arial (Arimo Bold)", (
        "Arimo-Variable.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ), 700),
    FontSpec("roboto", "roboto (Roboto Condensed Bold)", (
        "RobotoCondensed-Variable.ttf",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoCondensed-Bold.ttf",
    ), 700),
    FontSpec("dejavu", "dejavu (DejaVu Sans Bold)", (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )),
)


def _mask_bytes(font: ImageFont.FreeTypeFont, text: str) -> bytes:
    mask = font.getmask(text)
    return bytes(mask.size) + bytes(mask)


class FontRegistry:
    """Elérhető fontok + szálbiztos betöltés (minden hívás saját FreeTypeFont példányt kap)."""

    def __init__(self, specs: tuple[FontSpec, ...] = FONT_SPECS, font_dir: Path = FONT_DIR) -> None:
        self._specs = {s.key: s for s in specs}
        self._data: dict[str, bytes] = {}
        self._glyph_cache: dict[tuple[str, str], bool] = {}
        self._glyph_lock = threading.Lock()
        for spec in specs:
            for candidate in spec.candidates:
                path = Path(candidate) if Path(candidate).is_absolute() else font_dir / candidate
                if not path.is_file():
                    continue
                try:
                    data = path.read_bytes()
                    self._data[spec.key] = data
                    font = self.load(spec.key, 32)
                    missing = [c for c in HUNGARIAN_SAMPLE if not self._has_glyph_uncached(font, c)]
                except OSError as exc:
                    self._data.pop(spec.key, None)
                    logger.warning("Font nem tölthető be (%s): %s", path, exc)
                    continue
                if missing:
                    self._data.pop(spec.key, None)
                    logger.warning("Font kihagyva, hiányzó magyar karakterek (%s): %s", path, "".join(missing))
                    continue
                break
        if self._data:
            logger.info("Képszerkesztő fontok: %s", ", ".join(self._data))
        else:
            logger.warning("Nincs elérhető caption font a %s mappában - a Pillow alap fontja lesz használva.", font_dir)

    # ------------------------------------------------------------------ query
    def available(self) -> list[FontSpec]:
        return [s for k, s in self._specs.items() if k in self._data]

    @property
    def default_key(self) -> str | None:
        if "futura" in self._data:
            return "futura"
        return next(iter(self._data), None)

    def resolve(self, key: str | None) -> str | None:
        """Ismeretlen vagy nem elérhető font -> alapértelmezett."""
        if key and key.lower() in self._data:
            return key.lower()
        return self.default_key

    # ------------------------------------------------------------------ load
    def load(self, key: str | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        size = max(1, int(size))
        key = self.resolve(key)
        if key is None:
            return ImageFont.load_default(size)
        font = ImageFont.truetype(io.BytesIO(self._data[key]), size)
        weight = self._specs[key].weight
        if weight is not None:
            try:
                font.set_variation_by_axes([weight])
            except (OSError, ValueError, AttributeError):
                pass  # static font or FreeType without variation support: regular weight
        return font

    # ------------------------------------------------------------------ glyphs
    @staticmethod
    def _has_glyph_uncached(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, char: str) -> bool:
        if char.isspace():
            return True
        try:
            return _mask_bytes(font, char) != _mask_bytes(font, _NOTDEF_PROBE)  # type: ignore[arg-type]
        except Exception:
            return False

    def has_glyph(self, key: str | None, char: str) -> bool:
        k = self.resolve(key) or "<default>"
        cache_key = (k, char)
        with self._glyph_lock:
            hit = self._glyph_cache.get(cache_key)
        if hit is None:
            hit = self._has_glyph_uncached(self.load(key, 24), char)
            with self._glyph_lock:
                if len(self._glyph_cache) > 5000:
                    self._glyph_cache.clear()
                self._glyph_cache[cache_key] = hit
        return hit

    def renderable(self, key: str | None, text: str) -> str:
        """A fontból hiányzó karakterek (pl. emoji) elhagyása, hogy ne legyen „tofu” doboz."""
        return "".join(c for c in text if self.has_glyph(key, c))


FONTS = FontRegistry()
