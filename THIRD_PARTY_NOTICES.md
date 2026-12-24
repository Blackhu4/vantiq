# Third-party notices

Vantiq itself is under the licence in [LICENSE](LICENSE). These parts belong to other people and keep their own licences.
The Python packages in `requirements.txt` are not part of this repository; each one has its own licence.

## esmBot

The idea and the layout of `/media caption` (font size, margins, the white bar) and the structure of `bot/image/` follow
[esmBot](https://github.com/esmBot/esmBot). The code is an independent rewrite in Python with Pillow. esmBot is under the MIT License:

```text
MIT License

Copyright (c) 2026 Essem

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Fonts

`bot/assets/fonts/` holds fonts under the SIL Open Font License 1.1. The licence texts are next to them (`OFL-*.txt`).

| File | Font |
|---|---|
| `Jost-Variable.ttf` | Jost, The Jost Project Authors |
| `Anton-Regular.ttf` | Anton, The Anton Project Authors |
| `Arimo-Variable.ttf` | Arimo, The Arimo Project Authors |
| `RobotoCondensed-Variable.ttf` | Roboto Condensed, The Roboto Project Authors |
| `NotoSansCJK-Subset.otf` | Noto Sans CJK, reduced to the characters the bot needs |

## Icons

`bot/resources/icons/` and the pictures in `docs/images/` use
[Material Symbols](https://github.com/google/material-design-icons) by Google, Apache License 2.0
(https://www.apache.org/licenses/LICENSE-2.0). The icons were recoloured and saved as PNG.

## Hungarian word lists

`bot/resources/hu_words.txt.gz` and `hu_names.txt.gz` were made from the Hungarian dictionary Magyar Ispell by László Németh and
Ferenc Godó (GPL / LGPL / MPL). Its notice is in `bot/resources/HU_WORDS_LICENSE.txt`.

## Name days

`bot/resources/namedays.json` holds data of two packages, both under the MIT License:
[`nevnap`](https://github.com/nevadavid/nevnap) 1.1.1 by David Uri (Hungary; two mistakes, May 8 and July 26, were corrected) and
[`namedays`](https://github.com/filiptammergard/namedays) 5.0.1 by Filip Tammergård (Germany, Czechia, Poland, Sweden, Norway, Denmark).
