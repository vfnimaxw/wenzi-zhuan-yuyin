from __future__ import annotations

import threading
import unittest
import struct

import audio_output


class AudioOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.devices = audio_output.list_output_devices()

    def test_matched_device_is_the_explicit_7_8_endpoint(self) -> None:
        device = audio_output.find_playback_device("Playback 7/8 (2- E2x2 OTG)")
        if device is None:
            self.skipTest("Playback 7/8 endpoint is not attached on this machine")
        self.assertIn("Playback 7/8", device.name)
        self.assertIn("E2x2 OTG", device.name)

    def test_missing_device_does_not_fall_back_to_default(self) -> None:
        self.assertIsNone(audio_output.find_playback_device("definitely-no-such-device-xyz"))

    def test_empty_preference_means_follow_system_default(self) -> None:
        for name in ("", audio_output.SYSTEM_DEFAULT_NAME, "跟随系统（默认）"):
            with self.subTest(name=name):
                device = audio_output.resolve_output_device(name)
                self.assertIsNotNone(device)
                self.assertEqual(device.index, audio_output.WAVE_MAPPER)
                self.assertEqual(device.name, audio_output.SYSTEM_DEFAULT_NAME)

    def test_resolving_a_missing_named_device_returns_none(self) -> None:
        self.assertIsNone(audio_output.resolve_output_device("definitely-no-such-device-xyz"))

    def test_output_volume_scales_samples_and_keeps_length(self) -> None:
        pcm = struct.pack("<4h", 1000, -1000, 30000, -30000)
        self.assertEqual(audio_output.apply_output_volume(pcm, 100), pcm)
        self.assertEqual(
            struct.unpack("<4h", audio_output.apply_output_volume(pcm, 50)),
            (500, -500, 15000, -15000),
        )
        self.assertEqual(audio_output.apply_output_volume(pcm, 0), b"\x00" * len(pcm))
        self.assertEqual(len(audio_output.apply_output_volume(pcm, 25)), len(pcm))
        self.assertEqual(audio_output.apply_output_volume(pcm, -10), b"\x00" * len(pcm))
        self.assertEqual(audio_output.apply_output_volume(pcm, 150), pcm)

    def test_empty_pcm_is_rejected(self) -> None:
        device = audio_output.find_playback_device("Playback 7/8 (2- E2x2 OTG)")
        if device is None:
            self.skipTest("Playback 7/8 endpoint is not attached on this machine")
        with self.assertRaises(audio_output.AudioOutputError):
            audio_output.play_pcm(b"", 24000, device)

    def test_precancelled_play_does_not_emit_sound(self) -> None:
        device = audio_output.find_playback_device("Playback 7/8 (2- E2x2 OTG)")
        if device is None:
            self.skipTest("Playback 7/8 endpoint is not attached on this machine")
        event = threading.Event()
        event.set()
        result = audio_output.play_pcm(b"\x00\x00" * 24000, 24000, device, stop_event=event)
        self.assertTrue(result.stopped)
        self.assertEqual(result.played_seconds, 0.0)


if __name__ == "__main__":
    unittest.main()
