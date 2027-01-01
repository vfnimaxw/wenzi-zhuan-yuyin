from __future__ import annotations

import array
import math
import threading
import time
import unittest
from unittest.mock import patch

import audio_dsp
from audio_dsp import (
    apply_fine_pitch,
    apply_fine_processing,
    find_ffmpeg,
    split_pitch,
    split_speed,
)
from tts_client import SynthesisCancelled


class PitchSplitTests(unittest.TestCase):
    def test_split_into_api_integer_and_local_remainder(self) -> None:
        cases = {
            -1.5: (-2, 0.5),
            -1.45: (-1, -0.45),
            -0.7: (-1, 0.3),
            -0.65: (-1, 0.35),
            -0.5: (0, -0.5),
            -0.35: (0, -0.35),
            -0.05: (0, -0.05),
            0.0: (0, 0.0),
            0.05: (0, 0.05),
            0.35: (0, 0.35),
            0.5: (0, 0.5),
            0.65: (1, -0.35),
            0.7: (1, -0.3),
            1.45: (1, 0.45),
            1.5: (2, -0.5),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                whole, remainder = split_pitch(value)
                self.assertEqual((whole, remainder), expected)
                self.assertAlmostEqual(whole + remainder, value, places=6)
                self.assertLessEqual(abs(remainder), 0.5)

    def test_split_speed_into_api_percent_and_local_tempo(self) -> None:
        for value, expected_rate in [
            (-50.0, -50),
            (-49.5, -50),
            (0.0, 0),
            (27.0, 27),
            (27.5, 27),
            (40.0, 40),
            (99.5, 99),
            (100.0, 100),
        ]:
            with self.subTest(value=value):
                rate, tempo = split_speed(value)
                self.assertEqual(rate, expected_rate)
                self.assertGreaterEqual(tempo, 1.0)
                target = 1.0 + value / 100.0
                achieved = (1.0 + rate / 100.0) * tempo
                self.assertAlmostEqual(achieved, target, places=9)
        self.assertEqual(split_speed(27.0)[1], 1.0)
        self.assertEqual(split_speed(40.0)[1], 1.0)
        self.assertEqual(split_speed(-50.0)[1], 1.0)
        self.assertEqual(split_speed(100.0)[1], 1.0)

    def test_ffmpeg_probe_is_not_stuck_at_missing(self) -> None:
        with patch.object(audio_dsp.shutil, "which", return_value=None), \
             patch.object(audio_dsp.Path, "is_file", return_value=False), \
             patch.dict(
                 audio_dsp.os.environ, {"TTS_FFMPEG": "", "FFMPEG_PATH": ""}, clear=False
             ):
            self.assertIsNone(audio_dsp.find_ffmpeg())
        with patch.object(
            audio_dsp.shutil, "which", return_value="C:/new/ffmpeg.exe"
        ):
            self.assertEqual(audio_dsp.find_ffmpeg(), "C:/new/ffmpeg.exe")


class FinePitchTests(unittest.TestCase):
    def test_rubberband_shifts_frequency_without_changing_duration(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("ffmpeg is not installed")

        sample_rate = 24000
        seconds = 0.6
        source_hz = 220.0
        samples = array.array(
            "h",
            (
                int(round(9000 * math.sin(2 * math.pi * source_hz * i / sample_rate)))
                for i in range(int(sample_rate * seconds))
            ),
        )
        shifted = apply_fine_pitch(samples.tobytes(), sample_rate, 0.5)
        self.assertEqual(len(shifted), len(samples.tobytes()))

        output = array.array("h")
        output.frombytes(shifted)
        # Estimate frequency from upward zero crossings in the interior, away
        # from any filter edge effects.
        start = int(0.1 * sample_rate)
        end = int(0.5 * sample_rate)
        crossings = 0
        for i in range(start + 1, end):
            if output[i - 1] <= 0 < output[i]:
                crossings += 1
        measured_hz = crossings / ((end - start) / sample_rate)
        expected_hz = source_hz * 2 ** (0.5 / 12)
        self.assertLess(abs(measured_hz - expected_hz) / expected_hz, 0.02)

    def test_zero_shift_is_a_noop(self) -> None:
        pcm = b"\x01\x00\x02\x00"
        self.assertIs(apply_fine_pitch(pcm, 24000, 0.0), pcm)

    def test_precancelled_fine_processing_raises_without_ffmpeg(self) -> None:
        event = threading.Event()
        event.set()
        with self.assertRaises(SynthesisCancelled):
            apply_fine_processing(
                b"\x00\x00" * 1000,
                24000,
                pitch_semitones=0.5,
                cancel_event=event,
            )

    def test_cancel_interrupts_running_ffmpeg(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("ffmpeg is not installed")
        event = threading.Event()
        payload = b"\x00\x00" * (24000 * 120)  # 120 s, enough for ffmpeg to still run
        timer = threading.Timer(0.05, event.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(SynthesisCancelled):
                apply_fine_processing(
                    payload,
                    24000,
                    pitch_semitones=0.5,
                    cancel_event=event,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 2.5)

    def test_small_tempo_change_speeds_up_without_changing_pitch(self) -> None:
        if find_ffmpeg() is None:
            self.skipTest("ffmpeg is not installed")

        sample_rate = 24000
        seconds = 2.0
        source_hz = 220.0
        samples = array.array(
            "h",
            (
                int(round(9000 * math.sin(2 * math.pi * source_hz * i / sample_rate)))
                for i in range(int(sample_rate * seconds))
            ),
        )
        adjusted = apply_fine_processing(
            samples.tobytes(), sample_rate, tempo=1.005, pitch_semitones=0.0
        )
        out = array.array("h")
        out.frombytes(adjusted)
        duration_ratio = len(out) / float(len(samples))
        self.assertLess(abs(duration_ratio - 1.0 / 1.005), 0.002)

        # Use autocorrelation on the interior to confirm pitch stayed at 220 Hz.
        start = int(0.25 * sample_rate)
        frame_len = 4096
        frame = [out[start + i] for i in range(frame_len)]
        mean = sum(frame) / frame_len
        centered = [value - mean for value in frame]
        best_lag, best_value = 0, -1.0
        for lag in range(80, 140):
            corr = sum(centered[i] * centered[i + lag] for i in range(frame_len - lag))
            if corr > best_value:
                best_lag, best_value = lag, corr
        measured_hz = sample_rate / best_lag
        self.assertLess(abs(measured_hz - source_hz) / source_hz, 0.015)


if __name__ == "__main__":
    unittest.main()
