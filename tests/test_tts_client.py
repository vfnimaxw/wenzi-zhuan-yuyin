from __future__ import annotations

import base64
import json
import threading
import unittest
from unittest.mock import patch

import tts_client
from tts_client import (
    SynthesisCancelled,
    TTSError,
    TTSSettings,
    _build_headers,
    parse_response_lines,
    synthesize,
)


def ndjson(*records: dict) -> list[bytes]:
    return [(json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8") for record in records]


class ParseResponseTests(unittest.TestCase):
    def test_concatenates_pcm_chunks_and_keeps_usage(self) -> None:
        pcm_a = b"\x01\x00\x02\x00"
        pcm_b = b"\x03\x00"
        lines = ndjson(
            {"code": 0, "message": "", "data": base64.b64encode(pcm_a).decode()},
            {"code": 0, "message": "", "data": base64.b64encode(pcm_b).decode()},
            {"code": 20000000, "message": "OK", "data": None, "usage": {"text_words": 3}},
        )
        pcm, usage = parse_response_lines(lines)
        self.assertEqual(pcm, pcm_a + pcm_b)
        self.assertEqual(usage, {"text_words": 3})

    def test_accepts_text_lines_and_blank_lines(self) -> None:
        data = base64.b64encode(b"\x10\x00" * 4).decode()
        pcm, _usage = parse_response_lines(
            [
                "",
                json.dumps({"code": 0, "data": data}),
                json.dumps({"code": 20000000, "message": "OK", "data": None}),
                " ",
            ]
        )
        self.assertEqual(pcm, b"\x10\x00" * 4)

    def test_api_error_is_raised(self) -> None:
        lines = ndjson({"code": 45000000, "message": "invalid access token"})
        with self.assertRaises(TTSError) as caught:
            parse_response_lines(lines)
        self.assertIn("45000000", str(caught.exception))
        self.assertIn("invalid access token", str(caught.exception))

    def test_empty_audio_is_rejected(self) -> None:
        lines = ndjson({"code": 20000000, "message": "OK", "data": None})
        with self.assertRaises(TTSError):
            parse_response_lines(lines)

    def test_missing_success_marker_is_rejected(self) -> None:
        payload = base64.b64encode(b"\x10\x00" * 4).decode()
        with self.assertRaises(TTSError) as caught:
            parse_response_lines(ndjson({"code": 0, "data": payload}))
        self.assertIn("结束标记", str(caught.exception))

    def test_malformed_line_is_rejected(self) -> None:
        with self.assertRaises(TTSError):
            parse_response_lines(["not json"])

    def test_cancel_event_is_respected(self) -> None:
        event = threading.Event()
        event.set()
        with self.assertRaises(SynthesisCancelled):
            parse_response_lines(["{}"], cancel_event=event)

    def test_stray_half_sample_is_dropped(self) -> None:
        payload = b"\x00\x00\x11"
        lines = ndjson(
            {"code": 0, "data": base64.b64encode(payload).decode()},
            {"code": 20000000, "message": "OK", "data": None},
        )
        pcm, _usage = parse_response_lines(lines)
        self.assertEqual(pcm, b"\x00\x00")


class RequestBuildingTests(unittest.TestCase):
    def settings(self) -> TTSSettings:
        return TTSSettings(
            app_id="app-123",
            access_token="token-abc",
            voice_id="S_test_voice",
        )

    def test_legacy_headers(self) -> None:
        headers = _build_headers(self.settings(), "request-1")
        self.assertEqual(headers["X-Api-App-Key"], "app-123")
        self.assertEqual(headers["X-Api-Access-Key"], "token-abc")
        self.assertEqual(headers["X-Api-Resource-Id"], "seed-icl-2.0")
        self.assertEqual(headers["X-Api-Request-Id"], "request-1")
        self.assertNotIn("X-Api-Key", headers)

    def test_api_key_header(self) -> None:
        settings = TTSSettings(api_key="new-api-key", voice_id="S_test_voice")
        headers = _build_headers(settings, "request-2")
        self.assertEqual(headers["X-Api-Key"], "new-api-key")
        self.assertNotIn("X-Api-Access-Key", headers)
        self.assertNotIn("X-Api-App-Key", headers)

    def test_missing_credentials_are_rejected(self) -> None:
        with self.assertRaises(TTSError) as empty:
            TTSSettings().validate()
        for field in ("APP ID", "Access Token", "音色 ID"):
            self.assertIn(field, str(empty.exception))
        with self.assertRaises(TTSError):
            TTSSettings(voice_id="S_test_voice").validate()
        with self.assertRaises(TTSError):
            TTSSettings(app_id="app", voice_id="S_test_voice").validate()

    def test_synthesize_uses_pcm_and_extracts_speaker(self) -> None:
        pcm = b"\x01\x00" * 12
        records = ndjson({"code": 0, "data": base64.b64encode(pcm).decode()},
                         {"code": 20000000, "message": "OK", "data": None})

        class FakeResponse:
            headers = {"X-Tt-Logid": "log-123"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return iter(records)

        with patch.object(tts_client.urllib.request, "urlopen", return_value=FakeResponse()) as call:
            result = synthesize("你好，世界。", self.settings())

        request = call.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.full_url, tts_client.API_URL)
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["req_params"]["text"], "你好，世界。")
        self.assertEqual(payload["req_params"]["speaker"], "S_test_voice")
        self.assertEqual(payload["req_params"]["audio_params"]["format"], "pcm")
        self.assertEqual(payload["req_params"]["audio_params"]["sample_rate"], 24000)
        self.assertNotIn("speech_rate", payload["req_params"]["audio_params"])
        self.assertNotIn("additions", payload["req_params"])
        self.assertEqual(request.get_header("X-api-access-key"), "token-abc")
        self.assertEqual(result.pcm, pcm)
        self.assertEqual(result.duration_seconds, 12 / 24000.0)
        self.assertEqual(result.log_id, "log-123")

    def test_speed_and_pitch_are_added_to_request(self) -> None:
        pcm = b"\x01\x00" * 12
        records = ndjson({"code": 0, "data": base64.b64encode(pcm).decode()},
                         {"code": 20000000, "message": "OK", "data": None})

        class FakeResponse:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return iter(records)

        with patch.object(tts_client.urllib.request, "urlopen", return_value=FakeResponse()) as call:
            synthesize("变声测试", self.settings(), speech_rate=25, pitch=-4)

        payload = json.loads(call.call_args.args[0].data.decode("utf-8"))
        req_params = payload["req_params"]
        self.assertEqual(req_params["audio_params"]["speech_rate"], 25)
        self.assertIsInstance(req_params["additions"], str)
        self.assertEqual(
            json.loads(req_params["additions"]),
            {"post_process": {"pitch": -4}},
        )

    def test_speed_and_pitch_accept_documented_bounds(self) -> None:
        pcm = b"\x01\x00" * 4
        records = ndjson(
            {"code": 0, "data": base64.b64encode(pcm).decode()},
            {"code": 20000000, "message": "OK", "data": None},
        )

        class FakeResponse:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                return iter(records)

        for rate, pitch in [(-50, -12), (100, 12)]:
            with patch.object(
                tts_client.urllib.request, "urlopen", return_value=FakeResponse()
            ) as call:
                synthesize("边界", self.settings(), speech_rate=rate, pitch=pitch)
            payload = json.loads(call.call_args.args[0].data.decode("utf-8"))
            self.assertEqual(
                payload["req_params"]["audio_params"]["speech_rate"], rate
            )
            self.assertEqual(
                json.loads(payload["req_params"]["additions"])["post_process"]["pitch"],
                pitch,
            )

    def test_out_of_range_and_non_integer_controls_are_rejected(self) -> None:
        with patch.object(tts_client.urllib.request, "urlopen") as call:
            for rate in (-51, 101, 1.5, "10", True):
                with self.assertRaises(TTSError):
                    synthesize("测试", self.settings(), speech_rate=rate)  # type: ignore[arg-type]
            for pitch in (-13, 13, 2.5, "2", True):
                with self.assertRaises(TTSError):
                    synthesize("测试", self.settings(), pitch=pitch)  # type: ignore[arg-type]
            call.assert_not_called()

    def test_blank_and_too_long_text_rejected(self) -> None:
        with self.assertRaises(TTSError):
            synthesize("   ", self.settings())
        with self.assertRaises(TTSError):
            synthesize("字" * (tts_client.MAX_TEXT_CHARS + 1), self.settings())

    def test_pre_cancelled_request_does_not_call_network(self) -> None:
        event = threading.Event()
        event.set()
        with patch.object(tts_client.urllib.request, "urlopen") as call:
            with self.assertRaises(SynthesisCancelled):
                synthesize("测试", self.settings(), cancel_event=event)
            call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
