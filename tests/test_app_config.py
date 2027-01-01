from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tts_player
from app_config import ConfigError, load_settings, write_config
from secure_store import protect_text, unprotect_text
from tts_player import (
    TTSPlayerApp,
    format_clock,
    format_pitch_semitones,
    format_speed_multiplier,
    short_device_name,
)
from tts_client import SynthesisCancelled, SynthesisResult, TTSSettings


class DpapiTests(unittest.TestCase):
    def test_roundtrip(self) -> None:
        value = "token-for-test-中文-123"
        encrypted = protect_text(value)
        self.assertNotIn(value, encrypted)
        self.assertEqual(unprotect_text(encrypted), value)

    def test_empty(self) -> None:
        self.assertEqual(unprotect_text(protect_text("")), "")


class ConfigTests(unittest.TestCase):
    def test_write_and_load_encrypts_access_token(self) -> None:
        token = "plain-token-that-must-not-appear"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            write_config(
                path=path,
                app_id="1234567890",
                access_token=token,
                voice_id="S_test",
                device_name="Playback 7/8 (2- E2x2 OTG)",
            )
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn(token, raw)
            data = json.loads(raw)
            self.assertIn("access_token_dpapi", data)
            self.assertNotIn("secret_key", data)
            self.assertNotIn("access_token", data)

            with patch.dict(os.environ, {}, clear=False):
                for key in list(os.environ):
                    if key.startswith("TTS_"):
                        os.environ.pop(key, None)
                settings = load_settings(path)
            self.assertEqual(settings.app_id, "1234567890")
            self.assertEqual(settings.access_token, token)
            self.assertEqual(settings.voice_id, "S_test")
            self.assertEqual(settings.resource_id, "seed-icl-2.0")

    def test_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            write_config(
                path=path,
                app_id="1",
                access_token="old-token",
                voice_id="S_old",
            )
            overrides = {
                "TTS_ACCESS_TOKEN": "env-token",
                "TTS_VOICE_ID": "S_env",
                "TTS_DEVICE_NAME": "Playback 7/8",
            }
            with patch.dict(os.environ, overrides, clear=False):
                settings = load_settings(path)
            self.assertEqual(settings.access_token, "env-token")
            self.assertEqual(settings.voice_id, "S_env")
            self.assertEqual(settings.device_name, "Playback 7/8")

    def test_missing_file_is_a_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ConfigError):
                load_settings(Path(folder) / "nope.json")

    def test_default_output_is_follow_system(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            write_config(
                path=path,
                app_id="1",
                access_token="token",
                voice_id="S_test",
            )
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["device_name"], "")
            self.assertEqual(load_settings(path).device_name, "")


class FormattingTests(unittest.TestCase):
    def test_format_clock(self) -> None:
        self.assertEqual(format_clock(0), "0:00")
        self.assertEqual(format_clock(7.9), "0:07")
        self.assertEqual(format_clock(61.2), "1:01")
        self.assertEqual(format_clock(3600), "60:00")
        self.assertEqual(format_clock(-1), "0:00")
        self.assertEqual(format_clock(3.99, round_up=True), "0:04")
        self.assertEqual(format_clock(3.0, round_up=True), "0:03")
        self.assertEqual(format_clock(61.2, round_up=True), "1:02")

    def test_short_device_name(self) -> None:
        self.assertEqual(
            short_device_name("Playback 7/8 (2- E2x2 OTG)"),
            "Playback 7/8 · E2x2 OTG",
        )

    def test_speed_multiplier_labels(self) -> None:
        self.assertEqual(tts_player.UI_SPEECH_RATE_MIN, -50)
        self.assertEqual(tts_player.UI_SPEECH_RATE_MAX, 100)
        self.assertEqual(format_speed_multiplier(-50), "0.500×")
        self.assertEqual(format_speed_multiplier(-49.5), "0.505×")
        self.assertEqual(format_speed_multiplier(0), "1.000×")
        self.assertEqual(format_speed_multiplier(0.5), "1.005×")
        self.assertEqual(format_speed_multiplier(27.5), "1.275×")
        self.assertEqual(format_speed_multiplier(40), "1.400×")
        self.assertEqual(format_speed_multiplier(100), "2.000×")

    def test_pitch_labels(self) -> None:
        self.assertEqual(tts_player.UI_PITCH_MIN, -1.5)
        self.assertEqual(tts_player.UI_PITCH_MAX, 1.5)
        self.assertEqual(format_pitch_semitones(0), "0.00")
        self.assertEqual(format_pitch_semitones(0.05), "+0.05")
        self.assertEqual(format_pitch_semitones(0.35), "+0.35")
        self.assertEqual(format_pitch_semitones(-0.4), "-0.40")
        self.assertEqual(format_pitch_semitones(-0.7), "-0.70")
        self.assertEqual(format_pitch_semitones(-1.5), "-1.50")
        self.assertEqual(format_pitch_semitones(1.5), "+1.50")

    def test_enter_sends_but_shift_enter_does_not(self) -> None:
        class Dummy:
            def __init__(self) -> None:
                self.sent = 0
                self.newlines = 0

            def _on_play(self) -> None:
                self.sent += 1

            def _insert_newline(self) -> None:
                self.newlines += 1

        dummy = Dummy()
        result = TTSPlayerApp._on_text_return(dummy, SimpleNamespace(state=0))
        self.assertEqual(result, "break")
        self.assertEqual(dummy.sent, 1)

        result = TTSPlayerApp._on_text_return(dummy, SimpleNamespace(state=0x0001))
        self.assertEqual(result, "break")
        self.assertEqual(dummy.sent, 1)
        self.assertEqual(dummy.newlines, 1)

    def test_pointer_release_restores_input_focus_except_from_text_itself(self) -> None:
        class Dummy:
            def __init__(self) -> None:
                self.text = object()
                self.restored = 0

            def _restore_input_focus(self) -> None:
                self.restored += 1

        dummy = Dummy()
        TTSPlayerApp._on_any_pointer_release(dummy, SimpleNamespace(widget=dummy.text))
        self.assertEqual(dummy.restored, 0)
        TTSPlayerApp._on_any_pointer_release(dummy, SimpleNamespace(widget=object()))
        self.assertEqual(dummy.restored, 1)

    def test_blocking_synthesis_can_be_cancelled_promptly(self) -> None:
        started = threading.Event()
        release = threading.Event()
        result = SynthesisResult(
            pcm=b"\x00\x00",
            sample_rate=24000,
            channels=1,
            sample_width=2,
            usage=None,
            request_id="test",
            log_id=None,
        )

        def blocking_synth(*_args, **_kwargs):
            started.set()
            release.wait(2.0)
            return result

        cancel = threading.Event()

        def trigger() -> None:
            started.wait(1.0)
            time.sleep(0.05)
            cancel.set()

        threading.Thread(target=trigger, daemon=True).start()
        t0 = time.monotonic()
        try:
            with patch.object(tts_player, "synthesize", side_effect=blocking_synth):
                with self.assertRaises(SynthesisCancelled):
                    tts_player._synthesize_cancellable(
                        "测试",
                        TTSSettings(voice_id="S_test"),
                        speech_rate=0,
                        pitch=0,
                        cancel_event=cancel,
                    )
            self.assertLess(time.monotonic() - t0, 0.5)
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
