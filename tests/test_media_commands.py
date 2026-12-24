"""Media effects, grouped registration, localization and interaction safety."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image

from bot.cogs.image_editing import ImageEditingCog, clean_caption_text
from bot.core.database import Database
from bot.core.errors import handle_app_command_error
from bot.core.i18n import CommandTranslator, STRINGS, t
from bot.image.caption import caption_job
from bot.image.effects import ANIMATION_EFFECTS, EFFECTS, FRAME_EFFECTS, effect_job, to_gif_job
from bot.image.errors import (
    InvalidEffectOptionError, InvalidMediaError, MediaBusyError, OnlyAnimatedError,
    OutputTooLargeError, ProcessingTimeoutError, TooManyFramesError,
)
from bot.image.processing import CancelToken, MediaLimits, open_media
from tests.test_image_editing import FakeAttachment, encode, fake_bot, fake_interaction, gif_bytes, picture


class Effects(unittest.TestCase):
    def setUp(self):
        self.static = encode(picture(), "PNG")
        frames = [Image.new("RGBA", (80, 40), c) for c in ("red", "green", "blue")]
        self.animated = encode(frames[0], "GIF", save_all=True, append_images=frames[1:],
                               duration=[60, 100, 140], loop=3)

    def result(self, effect, data=None, **options):
        output, ext = effect_job(data or self.static, effect, options)
        return open_media(output), ext

    def test_all_frame_effects_accept_static_and_animated(self):
        for effect in sorted(FRAME_EFFECTS):
            for data, ext in ((self.static, "png"), (self.animated, "gif")):
                with self.subTest(effect=effect, ext=ext):
                    result, actual_ext = self.result(effect, data)
                    self.assertEqual(actual_ext, ext)
                    if ext == "gif":
                        self.assertEqual(result.durations, [60, 100, 140])
                        self.assertEqual(result.loop, 3)

    def test_gif_conversion_and_caption_force_gif(self):
        for fmt in ("PNG", "JPEG", "WEBP"):
            with self.subTest(fmt=fmt):
                data = encode(picture(), fmt)
                output, ext = to_gif_job(data)
                self.assertEqual(ext, "gif")
                with Image.open(io.BytesIO(output)) as img:
                    self.assertEqual(img.format, "GIF")
                    self.assertEqual(img.n_frames, 1)
                    self.assertEqual(img.info["duration"], 100)
                output, ext = caption_job(data, "árvíztűrő", "futura", togif=True)
                self.assertEqual(ext, "gif")
                self.assertGreater(open_media(output).size[1], 200)
        for job in (to_gif_job, lambda d: caption_job(d, "test", "futura", togif=True)):
            output, ext = job(self.animated)
            result = open_media(output)
            self.assertEqual(result.durations, [60, 100, 140])
            self.assertEqual(result.loop, 3)

    def test_reverse_reverses_frames_and_durations(self):
        result, ext = self.result("reverse", self.animated)
        self.assertEqual(ext, "gif")
        self.assertEqual(result.durations, [140, 100, 60])
        self.assertEqual(result.frames[0].getpixel((0, 0)), (0, 0, 255, 255))
        self.assertEqual(result.loop, 3)

    def test_speed_slow_and_freeze(self):
        result, _ = self.result("speed", self.animated, multiplier=2)
        self.assertEqual(result.durations, [30, 50, 70])
        result, _ = self.result("slow", self.animated)
        self.assertEqual(result.durations, [120, 200, 280])
        result, ext = self.result("freeze", self.animated, frame=3)
        self.assertEqual(ext, "gif")
        self.assertTrue(result.animated)
        self.assertIsNone(result.loop)
        self.assertEqual(result.frames[-1].getpixel((0, 0)), (0, 0, 255, 255))
        result, _ = self.result("freeze", self.animated, frame=2)
        self.assertEqual(len(result.frames), 2)
        self.assertEqual(result.durations, [60, 100])

    def test_animated_only_commands_reject_still_input(self):
        for effect in ("reverse", "speed", "slow"):
            with self.subTest(effect=effect), self.assertRaises(OnlyAnimatedError):
                self.result(effect)

    def test_freeze_unfreeze_and_nonlooping_input(self):
        result, _ = self.result("unfreeze", self.animated)
        self.assertEqual(result.durations, [60, 100, 140])
        self.assertEqual(result.loop, 0)
        frozen, _ = effect_job(self.animated, "freeze", {})
        with Image.open(io.BytesIO(frozen)) as image:
            self.assertNotIn("loop", image.info)
        converted, _ = to_gif_job(frozen)
        self.assertIsNone(open_media(converted).loop)
        unfrozen, _ = effect_job(frozen, "unfreeze", {})
        self.assertEqual(open_media(unfrozen).loop, 0)

    def test_generated_motion_and_budgets(self):
        limits = MediaLimits(max_animated_pixels=24 * 48 * 48, max_animated_side=60)
        for effect in sorted(ANIMATION_EFFECTS):
            with self.subTest(effect=effect):
                output, ext = effect_job(self.static, effect, {}, limits)
                result = open_media(output)
                self.assertEqual(ext, "gif")
                self.assertGreater(len(result.frames), 1)
                w, h = result.size
                self.assertLessEqual(max(w, h), 60)
                self.assertLessEqual(w * h * len(result.frames), limits.max_animated_pixels)
                self.assertEqual(sum(result.durations), 24 * 60)

    def test_geometry_color_and_alpha(self):
        img = Image.new("RGBA", (8, 4), (10, 20, 30, 0))
        img.putpixel((0, 0), (255, 0, 0, 255))
        data = encode(img, "PNG")
        result, _ = self.result("flip", data)
        self.assertEqual(result.frames[0].getpixel((7, 0)), (255, 0, 0, 255))
        result, _ = self.result("flop", data)
        self.assertEqual(result.frames[0].getpixel((0, 3)), (255, 0, 0, 255))
        result, _ = self.result("rotate", data, degrees=90)
        self.assertEqual(result.size, (4, 8))
        self.assertEqual(result.frames[0].getpixel((3, 0)), (255, 0, 0, 255))
        result, _ = self.result("stretch", data, factor=2)
        self.assertEqual(result.size, (16, 4))
        result, _ = self.result("stretch", data, factor=2, vertical=True)
        self.assertEqual(result.size, (8, 8))
        for effect in ("grayscale", "invert", "sepia", "hue"):
            result, _ = self.result(effect, data)
            self.assertEqual(result.frames[0].getpixel((1, 1))[3], 0)
        result, _ = self.result("invert", data)
        self.assertEqual(result.frames[0].getpixel((0, 0)), (0, 255, 255, 255))
        result, _ = self.result("circle")
        self.assertEqual(result.size, (200, 200))
        self.assertEqual(result.frames[0].getpixel((0, 0))[3], 0)

    def test_validation_cancellation_and_output_limits(self):
        for effect, options in (("rotate", {"degrees": 91}), ("speed", {"multiplier": float("nan")}),
                                ("blur", {"radius": 100}), ("freeze", {"frame": 99}),
                                ("stretch", {"factor": -1}), ("jpeg", {"quality": 0}),
                                ("unknown", {})):
            with self.subTest(effect=effect), self.assertRaises(InvalidEffectOptionError):
                effect_job(self.animated, effect, options)
        token = CancelToken()
        token.cancel()
        with self.assertRaises(ProcessingTimeoutError):
            effect_job(self.static, "spin", {}, token=token)
        with self.assertRaises(OutputTooLargeError):
            effect_job(self.static, "gif", {}, MediaLimits(max_output_bytes=10))
        with self.assertRaises(TooManyFramesError):
            effect_job(gif_bytes(n=4), "unfreeze", {}, MediaLimits(max_frames=3))
        with self.assertRaises(InvalidMediaError):
            effect_job(b"not an image", "gif", {})


class MediaCog(unittest.IsolatedAsyncioTestCase):
    def attachment(self, animated=False):
        return FakeAttachment(gif_bytes() if animated else encode(picture(), "PNG"),
                              "input.gif" if animated else "input.png", "image/gif" if animated else "image/png")

    async def test_every_command_callback_is_bound_and_sends_a_file(self):
        cog = ImageEditingCog(fake_bot("en"))
        for command in cog.media.commands:
            with self.subTest(command=command.name):
                inter = fake_interaction()
                kwargs = {"image": self.attachment(animated=command.name in {"reverse", "speed", "slow", "unfreeze"})}
                if command.name == "caption":
                    kwargs.update(text="test", togif=True)
                await command.callback(command.binding, inter, **kwargs)
                self.assertEqual(len(inter.followup.sent), 1)
                file = inter.followup.sent[0][1]["file"]
                self.assertTrue(file.filename.startswith(command.name + "."))
                file.close()
                self.assertEqual(cog._running, set())

    async def test_english_hungarian_and_fallback_replies(self):
        for lang in ("en", "hu", "unsupported"):
            with self.subTest(lang=lang):
                cog = ImageEditingCog(fake_bot(lang))
                inter = fake_interaction()
                await cog.run_media(inter, "blur")
                self.assertEqual(inter.response.sent[0][0], t(lang, "img_no_media"))
                self.assertTrue(inter.response.sent[0][1]["ephemeral"])
                cog.bot.db.get_language.assert_awaited_once_with(1)
                inter = fake_interaction()
                await cog.run_media(inter, "reverse", image=self.attachment())
                self.assertEqual(inter.followup.sent[0][0], t(lang, "img_only_animated"))

    async def test_worker_errors_are_localized_and_release_lock(self):
        for error in (MediaBusyError(), OutputTooLargeError(), TooManyFramesError(), ProcessingTimeoutError()):
            for lang in ("en", "hu"):
                with self.subTest(error=type(error).__name__, lang=lang):
                    cog = ImageEditingCog(fake_bot(lang))
                    cog.worker.run = AsyncMock(side_effect=error)
                    inter = fake_interaction()
                    await cog.run_media(inter, "gif", image=self.attachment())
                    self.assertEqual(inter.followup.sent[0][0], cog.error_message(lang, error))
                    self.assertEqual(cog._running, set())

    async def test_shared_user_lock_and_permissions(self):
        cog = ImageEditingCog(fake_bot("en"))
        cog._running.add(42)
        inter = fake_interaction()
        await cog.run_media(inter, "flip")
        self.assertEqual(inter.response.sent[0][0], t("en", "img_running"))
        cog._running.clear()
        inter = fake_interaction(attach_files=False)
        await cog.run_media(inter, "gif", image=self.attachment())
        self.assertEqual(inter.response.sent[0][0], t("en", "img_no_attach"))

    async def test_cooldown_is_localized_and_not_sent_twice(self):
        for lang in ("en", "hu"):
            cog = ImageEditingCog(fake_bot(lang))
            inter = fake_interaction()
            error = app_commands.CommandOnCooldown(app_commands.Cooldown(1, 5), 2.5)
            await cog.cog_app_command_error(inter, error)
            await handle_app_command_error(inter, error)
            self.assertEqual(len(inter.response.sent), 1)
            self.assertEqual(inter.followup.sent, [])
            self.assertEqual(inter.response.sent[0][0], t(lang, "cooldown", s=2.5))

    async def test_metadata_localization_and_cooldowns(self):
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        cog = ImageEditingCog(fake_bot("en"))
        await bot.add_cog(cog)
        translator = CommandTranslator()
        payload = await cog.media.get_translated_payload(bot.tree, translator)
        self.assertEqual(len(payload["options"]), 25)
        self.assertEqual(payload["description_localizations"]["hu"], STRINGS["media_desc"]["hu"])
        self.assertEqual(set(c.name for c in cog.media.commands), EFFECTS | {"caption"})
        for command, serialized in zip(cog.media.commands, payload["options"]):
            self.assertEqual(serialized["description"], STRINGS[f"media_{command.name}_desc"]["en"])
            self.assertIn("hu", serialized["description_localizations"])
            for option in serialized["options"]:
                self.assertIn("hu", option["description_localizations"])
            inter = fake_interaction()
            self.assertTrue(await command._check_can_run(inter))
            with self.assertRaises(app_commands.CommandOnCooldown):
                await command._check_can_run(inter)
        self.assertIsNone(bot.tree.get_command("caption"))
        self.assertTrue(bot.tree.get_command("gif").parameters[0].required)
        await bot.remove_cog(cog.qualified_name)
        self.assertIsNone(bot.tree.get_command("media"))
        self.assertIsNone(bot.tree.get_command("gif"))
        await bot.close()

    async def test_database_language_default_and_explicit_hungarian(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "media.db")
            await db.connect()
            try:
                self.assertEqual(await db.get_language(None), "en")
                self.assertEqual(await db.get_language(123), "en")
                await db.execute("INSERT INTO guild_settings (guild_id) VALUES (?)", (123,))
                self.assertEqual(await db.get_language(123), "en")
                await db.execute("UPDATE guild_settings SET language = 'hu' WHERE guild_id = ?", (123,))
                self.assertEqual(await db.get_language(123), "hu")
            finally:
                await db.close()

    def test_mention_fallback_language(self):
        self.assertEqual(clean_caption_text("<@123> <@&123> <#123>", None), "@user @role #channel")
        self.assertEqual(clean_caption_text("<@123> <@&123> <#123>", None, "hu"),
                         "@felhasználó @rang #csatorna")


if __name__ == "__main__":
    unittest.main()
