"""Client for a configurable HTTP unidirectional TTS API (v3 protocol)."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import operator
import socket
import threading
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Iterable, Optional


logger = logging.getLogger(__name__)

API_URL = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"
DEFAULT_RESOURCE_ID = "seed-icl-2.0"
DEFAULT_SAMPLE_RATE = 24000
MAX_TEXT_CHARS = 10_000
SPEECH_RATE_MIN = -50
SPEECH_RATE_MAX = 100
PITCH_MIN = -12
PITCH_MAX = 12


class TTSError(RuntimeError):
    """A user-presentable synthesis error."""


class SynthesisCancelled(Exception):
    """Raised internally when the user stops a synthesis in progress."""


@dataclass(frozen=True)
class TTSSettings:
    app_id: str = ""
    access_token: str = field(default="", repr=False)
    voice_id: str = ""
    resource_id: str = DEFAULT_RESOURCE_ID
    api_key: str = field(default="", repr=False)
    api_url: str = API_URL
    sample_rate: int = DEFAULT_SAMPLE_RATE
    device_name: str = ""

    def validate(self) -> None:
        missing = []
        if not self.voice_id.strip():
            missing.append("音色 ID")
        if not 8000 <= int(self.sample_rate) <= 48000:
            raise TTSError("配置中的采样率无效。")
        if not self.api_key:
            if not self.app_id.strip():
                missing.append("APP ID")
            if not self.access_token.strip():
                missing.append("Access Token")
        if missing:
            raise TTSError("配置缺少：" + "、".join(missing) + "。")


@dataclass(frozen=True)
class SynthesisResult:
    pcm: bytes
    sample_rate: int
    channels: int
    sample_width: int
    usage: Optional[dict]
    request_id: str
    log_id: Optional[str]

    @property
    def duration_seconds(self) -> float:
        return len(self.pcm) / float(self.sample_rate * self.channels * self.sample_width)


def _short(text: str, limit: int = 260) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1] + "…"


def _error_detail(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return "服务端没有返回错误说明"
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            message = obj.get("message") or obj.get("error") or obj.get("detail")
            if message:
                return _short(str(message))
    except (json.JSONDecodeError, TypeError):
        pass
    return _short(text)


def parse_response_lines(
    lines: Iterable[bytes | str],
    cancel_event: Optional[threading.Event] = None,
) -> tuple[bytes, Optional[dict]]:
    """Decode the newline-delimited JSON audio stream.

    The API emits records shaped like ``{"code": 0, "data": "<base64 PCM>"}``
    and ends with ``{"code": 20000000, "message": "OK", "data": null}``.
    """

    if cancel_event is not None and cancel_event.is_set():
        raise SynthesisCancelled()

    audio = bytearray()
    usage: Optional[dict] = None
    saw_success_marker = False

    for raw in lines:
        if cancel_event is not None and cancel_event.is_set():
            raise SynthesisCancelled()
        if isinstance(raw, bytes):
            line = raw.strip()
            if not line:
                continue
            try:
                text = line.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise TTSError("语音合成接口返回了无法解析的数据。") from exc
        else:
            text = raw.strip()
            if not text:
                continue
        if text.startswith("data:"):
            text = text[5:].strip()
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TTSError("语音合成接口返回了无法解析的数据。") from exc
        if not isinstance(obj, dict):
            raise TTSError("语音合成接口返回了意外的数据格式。")

        code = obj.get("code")
        message = str(obj.get("message") or "")
        if code is None:
            raise TTSError("语音合成接口返回了缺少状态码的数据。")
        try:
            code_int = int(code)
        except (TypeError, ValueError) as exc:
            raise TTSError("语音合成接口返回了无效的状态码。") from exc

        data = obj.get("data")
        if isinstance(data, str) and data:
            try:
                audio.extend(base64.b64decode(data, validate=True))
            except (ValueError, binascii.Error) as exc:
                raise TTSError("语音合成接口返回的音频数据无法解码。") from exc
        if isinstance(obj.get("usage"), dict):
            usage = obj["usage"]

        if code_int == 20000000:
            saw_success_marker = True
        elif code_int != 0:
            detail = _short(message) if message else "服务端返回错误"
            raise TTSError(f"语音合成失败（错误码 {code_int}）：{detail}")

    if not saw_success_marker:
        if audio:
            raise TTSError("语音合成响应提前结束，未收到成功结束标记。")
        raise TTSError("语音合成没有返回成功结束标记。")
    if not audio:
        raise TTSError("语音合成成功，但没有返回音频数据。")

    # PCM16 samples are two bytes long.  Be tolerant of a stray half sample.
    if len(audio) % 2:
        del audio[-1]
    return bytes(audio), usage


def _build_headers(settings: TTSSettings, request_id: str) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "X-Api-Resource-Id": settings.resource_id.strip() or DEFAULT_RESOURCE_ID,
        "X-Api-Request-Id": request_id,
    }
    if settings.api_key:
        headers["X-Api-Key"] = settings.api_key
    else:
        # Legacy console credentials, verified against the v3 endpoint.
        headers["X-Api-App-Key"] = settings.app_id
        headers["X-Api-Access-Key"] = settings.access_token
    return headers


def _checked_int(value: object, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise TTSError(f"{label}必须是整数。")
    try:
        number = operator.index(value)  # accepts ints, rejects floats and strings
    except TypeError as exc:
        raise TTSError(f"{label}必须是整数。") from exc
    if not minimum <= number <= maximum:
        raise TTSError(f"{label}超出范围（{minimum} 到 {maximum}）。")
    return int(number)


def synthesize(
    text: str,
    settings: TTSSettings,
    *,
    speech_rate: int = 0,
    pitch: int = 0,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 90.0,
) -> SynthesisResult:
    """Synthesize text to mono signed 16-bit little-endian PCM.

    ``speech_rate`` is the API's speed adjustment (-50..100, where 0 is normal,
    100 is 2x and -50 is 0.5x).  ``pitch`` is the API's post-process pitch
    adjustment in semitones (-12..12, where 0 leaves the voice unchanged).
    """

    if cancel_event is not None and cancel_event.is_set():
        raise SynthesisCancelled()
    if not text or not text.strip():
        raise TTSError("请先输入要朗读的文字。")
    if len(text) > MAX_TEXT_CHARS:
        raise TTSError(
            f"文字太长了，请控制在 {MAX_TEXT_CHARS:,} 字以内（当前 {len(text):,} 字）。"
        )
    settings.validate()
    checked_speech_rate = _checked_int(
        speech_rate, "语速参数", SPEECH_RATE_MIN, SPEECH_RATE_MAX
    )
    checked_pitch = _checked_int(pitch, "音调参数", PITCH_MIN, PITCH_MAX)

    request_id = str(uuid.uuid4())
    audio_params: dict[str, object] = {
        "format": "pcm",
        "sample_rate": int(settings.sample_rate),
    }
    if checked_speech_rate != 0:
        audio_params["speech_rate"] = checked_speech_rate

    req_params: dict[str, object] = {
        "text": text,
        "speaker": settings.voice_id,
        "audio_params": audio_params,
    }
    if checked_pitch != 0:
        # The HTTP API expects additions to be a JSON-serialized string.
        req_params["additions"] = json.dumps(
            {"post_process": {"pitch": checked_pitch}},
            ensure_ascii=False,
            separators=(",", ":"),
        )

    payload = {
        "user": {"uid": "tts-desktop-player"},
        "req_params": req_params,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        settings.api_url or API_URL,
        data=body,
        headers=_build_headers(settings, request_id),
        method="POST",
    )

    logger.info(
        "TTS request %s: %d characters (speech_rate=%+d, pitch=%+d)",
        request_id,
        len(text),
        checked_speech_rate,
        checked_pitch,
    )
    log_id: Optional[str] = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            log_id = response.headers.get("X-Tt-Logid") or response.headers.get("x-tt-logid")
            pcm, usage = parse_response_lines(response, cancel_event=cancel_event)
    except SynthesisCancelled:
        logger.info("TTS request %s cancelled", request_id)
        raise
    except urllib.error.HTTPError as exc:
        log_id = exc.headers.get("X-Tt-Logid") if exc.headers else None
        try:
            raw = exc.read(16_384)
        except Exception:
            raw = b""
        detail = _error_detail(raw)
        logger.warning(
            "TTS request %s HTTP %s: %s (logid=%s)", request_id, exc.code, detail, log_id
        )
        raise TTSError(f"语音合成接口返回 HTTP {exc.code}：{detail}") from exc
    except urllib.error.URLError as exc:
        logger.warning("TTS request %s network error: %s", request_id, exc.reason)
        raise TTSError(f"无法连接语音合成服务，请检查网络：{_short(str(exc.reason))}") from exc
    except (TimeoutError, socket.timeout) as exc:
        logger.warning("TTS request %s timed out", request_id)
        raise TTSError("语音合成请求超时，请检查网络后重试。") from exc
    except TTSError as exc:
        logger.warning("TTS request %s failed: %s (logid=%s)", request_id, exc, log_id)
        # Keep the API's message while still including useful request context in logs.
        raise

    result = SynthesisResult(
        pcm=pcm,
        sample_rate=int(settings.sample_rate),
        channels=1,
        sample_width=2,
        usage=usage,
        request_id=request_id,
        log_id=log_id,
    )
    logger.info(
        "TTS request %s OK: %.2fs PCM, %d bytes (logid=%s)",
        request_id,
        result.duration_seconds,
        len(pcm),
        log_id,
    )
    return result
