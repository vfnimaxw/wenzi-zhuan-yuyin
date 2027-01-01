"""Local fine speed/pitch post-processing for sub-unit adjustments.

The configured HTTP TTS API accepts integer ``speech_rate`` percent points and
integer ``post_process.pitch`` semitones.  For the UI's finer steps, the
largest API-covered part is requested from the service and the tiny remainder
is applied locally with FFmpeg's high-quality Rubber Band filter.  A single
pass handles both a fractional tempo and a fractional pitch when needed.
"""

from __future__ import annotations

import os
import math
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from tts_client import SynthesisCancelled


class FinePitchError(RuntimeError):
    """Raised when local fine speed/pitch processing cannot be completed."""


def find_ffmpeg() -> Optional[str]:
    """Locate an ffmpeg executable, including a per-user WinGet install."""

    override = os.environ.get("TTS_FFMPEG") or os.environ.get("FFMPEG_PATH")
    if override and Path(override).is_file():
        return str(Path(override))

    found = shutil.which("ffmpeg")
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if packages.is_dir():
            # WinGet's Gyan FFmpeg package (and similar ones) puts ffmpeg.exe
            # beneath a package-specific versioned directory.
            for candidate in packages.glob("*FFmpeg*/**/bin/ffmpeg.exe"):
                if candidate.is_file():
                    return str(candidate)

    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    for candidate in (
        Path(program_files) / "ffmpeg" / "bin" / "ffmpeg.exe",
        Path(program_files) / "ffmpeg" / "ffmpeg.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def split_pitch(semitones: float) -> tuple[int, float]:
    """Split a fractional semitone setting into API integer + local remainder."""

    total = round(float(semitones), 2)
    whole = int(round(total))
    remainder = round(total - whole, 2)
    return whole, remainder


def split_speed(speed_percent: float) -> tuple[int, float]:
    """Split a percent-point speed setting into API integer + local tempo factor.

    ``speed_percent`` uses the API's nominal scale (-50=0.500x, 0=1.000x,
    100=2.000x).  The API receives the whole percent; the returned tempo
    multiplier (>= 1.0) covers the remaining half-percent steps.
    """

    total = round(float(speed_percent), 3)
    api_rate = int(math.floor(total + 1e-9))
    if abs(total - api_rate) < 1e-9:
        return api_rate, 1.0
    ratio = (1.0 + total / 100.0) / (1.0 + api_rate / 100.0)
    return api_rate, ratio


def apply_fine_processing(
    pcm: bytes,
    sample_rate: int,
    *,
    tempo: float = 1.0,
    pitch_semitones: float = 0.0,
    timeout: Optional[float] = None,
    cancel_event: Optional[threading.Event] = None,
) -> bytes:
    """Apply a small tempo and/or pitch shift to mono signed 16-bit PCM.

    ``tempo`` > 1 speeds speech up, while pitch stays unchanged.  Pitch is in
    semitones.  A no-op returns the original bytes without launching ffmpeg.
    """

    if cancel_event is not None and cancel_event.is_set():
        raise SynthesisCancelled()
    if not pcm:
        raise FinePitchError("没有可处理的音频数据。")
    if sample_rate <= 0:
        raise FinePitchError("音频采样率无效。")
    tempo_value = float(tempo)
    shift = float(pitch_semitones)
    if tempo_value <= 0:
        raise FinePitchError("语速微调参数无效。")
    if abs(tempo_value - 1.0) < 1e-9 and abs(shift) < 1e-9:
        return pcm
    if abs(shift) > 12.0:
        raise FinePitchError("音调微调超出允许范围。")

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise FinePitchError(
            "精细语速/变调需要本机安装带 rubberband 滤镜的 ffmpeg，"
            "但没有找到 ffmpeg。"
        )

    factor = 2.0 ** (shift / 12.0)
    filter_arg = (
        f"rubberband=tempo={tempo_value:.12f}:pitch={factor:.12f}:"
        "pitchq=quality:window=long:formant=preserved"
    )
    command = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "s16le",
        "-ar",
        str(int(sample_rate)),
        "-ac",
        "1",
        "-i",
        "pipe:0",
        "-af",
        filter_arg,
        "-f",
        "s16le",
        "-ar",
        str(int(sample_rate)),
        "-ac",
        "1",
        "pipe:1",
    ]
    if timeout is None:
        duration = len(pcm) / float(sample_rate * 2)
        timeout = max(30.0, duration * 4.0 / tempo_value + 15.0)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise FinePitchError("找不到 ffmpeg，无法进行精细语速/变调。") from exc
    except OSError as exc:
        raise FinePitchError(f"无法启动 ffmpeg：{exc}") from exc

    input_data: Optional[bytes] = pcm
    stdout = b""
    stderr = b""
    while True:
        if cancel_event is not None and cancel_event.is_set():
            _stop_process(process)
            raise SynthesisCancelled()
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            _stop_process(process)
            raise FinePitchError("精细语速/变调处理超时。")
        try:
            stdout, stderr = process.communicate(
                input=input_data, timeout=min(0.05, remaining)
            )
            break
        except subprocess.TimeoutExpired:
            # communicate() keeps its pipe reader threads across calls; only
            # pass the input bytes once.
            input_data = None

    if cancel_event is not None and cancel_event.is_set():
        raise SynthesisCancelled()
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        if "rubberband" in detail.lower():
            message = "精细语速/变调需要带 rubberband 滤镜的 ffmpeg。"
        else:
            message = "精细语速/变调处理失败。"
        if detail:
            message += f"（{_short(detail)}）"
        raise FinePitchError(message)

    output = stdout
    if not output:
        raise FinePitchError("精细语速/变调处理没有返回音频。")
    if len(output) % 2:
        output = output[:-1]
    return output


def _stop_process(process: subprocess.Popen) -> None:
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.communicate()
    except Exception:
        pass


def apply_fine_pitch(
    pcm: bytes,
    sample_rate: int,
    semitones: float,
    *,
    timeout: Optional[float] = None,
) -> bytes:
    """Apply only a fine pitch shift (duration preserved)."""

    return apply_fine_processing(
        pcm,
        sample_rate,
        pitch_semitones=semitones,
        timeout=timeout,
    )


def _short(text: str, limit: int = 220) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"
