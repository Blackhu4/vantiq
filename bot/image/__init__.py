"""
Vantiq képszerkesztő csomag (esmBot MediaCommand ihlette architektúra, Python/Pillow).

- ``media``      - honnan jön a kép (csatolmány, link ...), méret/típus előszűrés
- ``processing`` - közös pipeline: biztonságos megnyitás, képkockák, kódolás, háttérszálas worker
- ``fonts``      - ténylegesen elérhető betűtípusok, fallback
- ``caption``    - a /media caption effekt
- ``effects``    - közös /media képszerkesztő és animációs effektek
- ``errors``     - magyar, felhasználóbarát hibák

Új parancs (pl. /flip): egy ``frame -> frame`` függvény + ``processing.map_frames`` a cogban.
"""
