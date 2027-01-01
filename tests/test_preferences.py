from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app_config import load_voice_preferences, save_voice_preferences


class VoicePreferencesTests(unittest.TestCase):
    def test_missing_file_returns_neutral_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            self.assertEqual(load_voice_preferences(path), (0.0, 0.0, 100.0))

    def test_save_and_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            saved = save_voice_preferences(27.5, 0.35, 80.0, path=path)
            self.assertEqual(saved, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], 2)
            self.assertEqual(data["speed_percent"], 27.5)
            self.assertEqual(data["pitch_semitones"], 0.35)
            self.assertEqual(data["volume_percent"], 80.0)
            self.assertEqual(load_voice_preferences(path), (27.5, 0.35, 80.0))

    def test_old_preferences_default_volume_to_100(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            path.write_text(
                json.dumps({"speed_percent": 7.5, "pitch_semitones": 0.1}),
                encoding="utf-8",
            )
            self.assertEqual(load_voice_preferences(path), (7.5, 0.1, 100.0))

    def test_invalid_files_are_rejected_for_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            path.write_text("not-json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_voice_preferences(path)
            path.write_text(json.dumps({"speed_percent": "fast"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_voice_preferences(path)
            path.write_text(json.dumps({"speed_percent": float("nan")}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_voice_preferences(path)
            path.write_text(json.dumps({"volume_percent": "loud"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_voice_preferences(path)

    def test_save_rejects_non_finite_values(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preferences.json"
            with self.assertRaises(ValueError):
                save_voice_preferences(float("nan"), 0.0, path=path)
            with self.assertRaises(ValueError):
                save_voice_preferences(0.0, float("inf"), path=path)
            with self.assertRaises(ValueError):
                save_voice_preferences(0.0, 0.0, float("inf"), path=path)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
