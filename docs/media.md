# Image editing

All editing commands live under `/media`. The former `/caption` is now
`/media caption`. Restart the bot (which syncs its command tree) or run the
existing `/owner sync` command after reloading the image-editing extension.

Examples:

- `/media caption text: get real image: <attachment> togif: True`
- `/media gif image: <attachment>` (also available as `/gif image: <attachment>`)
- `/media blur image: <attachment> radius: 5`
- `/media spin image: <attachment>`
- `/media speed image: <animated GIF> multiplier: 2`

GIF conversion requires an image attachment. A still image becomes a **single-frame
GIF**, not a moving image. Use `spin`, `bounce`, `squish`, or `slide` to add motion.
Other editing commands accept either an attachment or a public HTTPS image link;
an attachment takes precedence. Animated inputs retain timing and looping unless
the effect intentionally changes them. GIF timing is quantized to 10 ms with a
20 ms minimum frame delay.

## Available subcommands

`caption`, `gif`, `blur`, `flip` (horizontal), `flop` (vertical), `rotate`
(90/180/270 clockwise), `grayscale`, `invert`, `pixelate`, `reverse`, `speed`,
`slow` (half speed), `spin`, `stretch`, `sepia`, `sharpen`, `circle`, `crop`
(center square), `jpeg` (compression effect), `freeze` (play once, optionally stop
at a specified end frame), `unfreeze` (enable infinite looping), `bounce`,
`squish`, `slide`, `hue`.

These are independent Pillow-based effects inspired by esmBot, **not a complete
port** of esmBot's image-editing directory or its template/asset-based commands.
The `jpeg` effect adds compression artifacts but still uses the pipeline's normal
PNG/GIF output encoding.

## Languages and safety

Replies use the server's `/language` setting (`en` or `hu`), with English fallback.
Slash descriptions default to English and are localized for Hungarian clients.
Your own caption text is never translated. Font choices reflect installed fonts.

Commands share one in-flight job per user, a five-second per-command cooldown,
bounded downloads, SSRF checks for URLs, frame/pixel/output limits, and a bounded
background worker. Generated animations and stretched images are resized before
expansion to stay within the processing budget. Large results can be rejected.
