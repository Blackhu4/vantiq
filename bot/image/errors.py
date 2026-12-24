"""Image errors with translation keys; technical details are only logged.

``user_message`` remains available for legacy pipeline consumers. Commands send
the localized ``message_key`` instead, never technical details or legacy text.
"""

from __future__ import annotations


class MediaError(Exception):
    message_key = "img_generic_err"
    user_message = "❌ A képfeldolgozás nem sikerült."

    def __init__(self, user_message: str | None = None, *, detail: str = "",
                 message_key: str | None = None) -> None:
        if message_key is not None:
            self.message_key = message_key
        if user_message is not None:
            self.user_message = user_message
        self.detail = detail
        super().__init__(detail or self.user_message)


class NoMediaError(MediaError):
    message_key = "img_no_media"
    user_message = "❌ Adj meg egy képet."


class NoTextError(MediaError):
    message_key = "img_no_text"
    user_message = "❌ Adj meg caption szöveget."


class UnsupportedMediaError(MediaError):
    message_key = "img_unsupported"
    user_message = "❌ Ez a fájltípus nem támogatott. (PNG, JPEG, WebP vagy GIF kell)"


class InvalidMediaError(MediaError):
    message_key = "img_invalid"
    user_message = "❌ A fájl sérült, vagy nem érvényes kép."


class MediaTooLargeError(MediaError):
    message_key = "img_too_large"
    user_message = "⚠️ A kép túl nagy."


class TooManyFramesError(MediaTooLargeError):
    message_key = "img_too_many_frames"
    user_message = "⚠️ A GIF túl sok képkockából áll."


class OutputTooLargeError(MediaTooLargeError):
    message_key = "img_output_large"
    user_message = "⚠️ Az eredmény túl nagy lett a feltöltéshez. Próbáld kisebb képpel."


class MediaDownloadError(MediaError):
    message_key = "img_download_err"
    user_message = "❌ A képet nem sikerült letölteni."


class ProcessingTimeoutError(MediaError):
    message_key = "img_timeout"
    user_message = "⚠️ A képfeldolgozás túl sokáig tartott."


class MediaBusyError(MediaError):
    message_key = "img_busy"
    user_message = "⏳ Most túl sok képfeldolgozás fut, próbáld újra pár másodperc múlva."


class OnlyAnimatedError(MediaError):
    message_key = "img_only_animated"


class InvalidEffectOptionError(MediaError):
    message_key = "img_invalid_option"
