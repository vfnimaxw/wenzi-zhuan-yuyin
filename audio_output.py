"""Windows audio playback helpers for the TTS player.

Only the standard library is used.  Audio is sent to the selected Windows
waveOut endpoint, or to WAVE_MAPPER ("follow system") when the user chooses the
system default.
"""

from __future__ import annotations

import ctypes
import array
import math
import sys
import threading
import time
import warnings
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import audioop
except ImportError:  # audioop was removed in Python 3.13.
    audioop = None


class AudioOutputError(RuntimeError):
    """Raised when the target playback endpoint cannot be used."""


@dataclass(frozen=True)
class AudioDevice:
    index: int
    name: str
    channels: int


@dataclass(frozen=True)
class PlaybackResult:
    played_seconds: float
    duration_seconds: float
    stopped: bool


_WAVE_FORMAT_PCM = 1
_CALLBACK_NULL = 0
_WHDR_DONE = 0x00000001
_WHDR_PREPARED = 0x00000002
_WAVERR_STILLPLAYING = 33
WAVE_MAPPER = 0xFFFFFFFF
SYSTEM_DEFAULT_NAME = "跟随系统"


class WAVEFORMATEX(ctypes.Structure):
    # The native structure is byte-packed (18 bytes for PCM).
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.UINT),
        ("dwBytesRecorded", wintypes.UINT),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * 32),
        ("dwFormats", wintypes.DWORD),
        ("wChannels", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


_winmm = ctypes.WinDLL("winmm", use_last_error=True)

_winmm.waveOutGetNumDevs.argtypes = []
_winmm.waveOutGetNumDevs.restype = wintypes.UINT
_winmm.waveOutGetDevCapsW.argtypes = [
    ctypes.c_size_t,
    ctypes.POINTER(WAVEOUTCAPSW),
    wintypes.UINT,
]
_winmm.waveOutGetDevCapsW.restype = wintypes.UINT
_winmm.waveOutGetErrorTextW.argtypes = [wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
_winmm.waveOutGetErrorTextW.restype = wintypes.UINT
_winmm.waveOutOpen.argtypes = [
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.UINT,
    ctypes.POINTER(WAVEFORMATEX),
    ctypes.c_size_t,
    ctypes.c_size_t,
    wintypes.DWORD,
]
_winmm.waveOutOpen.restype = wintypes.UINT
_winmm.waveOutPrepareHeader.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(WAVEHDR),
    wintypes.UINT,
]
_winmm.waveOutPrepareHeader.restype = wintypes.UINT
_winmm.waveOutWrite.argtypes = [wintypes.HANDLE, ctypes.POINTER(WAVEHDR), wintypes.UINT]
_winmm.waveOutWrite.restype = wintypes.UINT
_winmm.waveOutUnprepareHeader.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(WAVEHDR),
    wintypes.UINT,
]
_winmm.waveOutUnprepareHeader.restype = wintypes.UINT
_winmm.waveOutReset.argtypes = [wintypes.HANDLE]
_winmm.waveOutReset.restype = wintypes.UINT
_winmm.waveOutClose.argtypes = [wintypes.HANDLE]
_winmm.waveOutClose.restype = wintypes.UINT


def _mm_error_text(code: int) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    try:
        _winmm.waveOutGetErrorTextW(code, buffer, len(buffer))
    except Exception:
        pass
    message = buffer.value.strip()
    return f"{message}（WinMM 错误码 {code}）" if message else f"WinMM 错误码 {code}"


def _normalise_name(name: str) -> str:
    return " ".join(name.casefold().split())


def list_output_devices() -> list[AudioDevice]:
    """Return all active Windows waveOut endpoints."""

    devices: list[AudioDevice] = []
    count = int(_winmm.waveOutGetNumDevs())
    for index in range(count):
        caps = WAVEOUTCAPSW()
        result = _winmm.waveOutGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps))
        if result == 0:
            devices.append(
                AudioDevice(index=index, name=str(caps.szPname).strip(), channels=int(caps.wChannels))
            )
    return devices


def find_playback_device(preferred_name: str) -> Optional[AudioDevice]:
    """Find the configured endpoint by exact name, with a small tolerant fallback."""

    devices = list_output_devices()
    wanted = _normalise_name(preferred_name)
    if not wanted:
        return None

    for device in devices:
        if _normalise_name(device.name) == wanted:
            return device

    # Windows sometimes changes the parenthesised prefix for the same physical
    # interface.  Only accept a name carrying the requested channel pair name;
    # never fall back to the system default endpoint.
    wanted_base = wanted.split("(", 1)[0].strip()
    if not wanted_base:
        return None
    candidates = [device for device in devices if wanted_base in _normalise_name(device.name)]
    wanted_hints = [token for token in ("e2x2", "otg") if token in wanted]
    if wanted_hints:
        hinted = [
            device
            for device in candidates
            if all(token in _normalise_name(device.name) for token in wanted_hints)
        ]
        if hinted:
            candidates = hinted
    if len(candidates) == 1:
        return candidates[0]
    return None


def system_default_device() -> AudioDevice:
    """Represent the Windows system-default output (``WAVE_MAPPER``)."""

    return AudioDevice(index=WAVE_MAPPER, name=SYSTEM_DEFAULT_NAME, channels=0)


def get_system_default_name() -> str:
    """Return the current system-default waveOut device name when available."""

    caps = WAVEOUTCAPSW()
    result = _winmm.waveOutGetDevCapsW(WAVE_MAPPER, ctypes.byref(caps), ctypes.sizeof(caps))
    if result == 0:
        name = str(caps.szPname).strip()
        # WAVE_MAPPER usually reports a generic mapper alias rather than the
        # concrete endpoint, so do not present that as the current device name.
        if name.casefold() not in {"microsoft 声音映射器", "microsoft sound mapper"}:
            return name
    return ""


def resolve_output_device(preferred_name: str) -> Optional[AudioDevice]:
    """Resolve an empty name to the live system default, otherwise a named device."""

    wanted = (preferred_name or "").strip()
    if not wanted or wanted in (SYSTEM_DEFAULT_NAME, "跟随系统（默认）"):
        return system_default_device()
    return find_playback_device(wanted)


def apply_output_volume(pcm: bytes, volume_percent: float) -> bytes:
    """Attenuate mono signed 16-bit PCM without changing its duration.

    ``volume_percent`` is clamped to 0..100.  100 is an exact no-op and 0
    produces silence.  The gain is applied in software so it never changes the
    Windows endpoint or other applications' volume.
    """

    try:
        volume = float(volume_percent)
    except (TypeError, ValueError) as exc:
        raise ValueError("音量必须是数字。") from exc
    if not math.isfinite(volume):
        raise ValueError("音量必须是有限数字。")
    volume = max(0.0, min(100.0, volume))
    if volume >= 100.0:
        return pcm
    usable = len(pcm) - (len(pcm) % 2)
    if usable == 0:
        return pcm
    if volume <= 0.0:
        return b"\x00" * usable + pcm[usable:]
    factor = volume / 100.0
    if audioop is not None:
        return audioop.mul(pcm[:usable], 2, factor) + pcm[usable:]

    # Minimal fallback for Python versions where audioop is unavailable.
    samples = array.array("h")
    samples.frombytes(pcm[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    for index, sample in enumerate(samples):
        samples[index] = int(sample * factor)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes() + pcm[usable:]


def play_pcm(
    pcm: bytes,
    sample_rate: int,
    device: AudioDevice,
    *,
    stop_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[float], None]] = None,
    volume_percent: float = 100.0,
) -> PlaybackResult:
    """Play mono signed 16-bit little-endian PCM synchronously.

    The audio is submitted to exactly ``device.index`` after optional software
    volume scaling.  Progress callbacks are throttled and receive elapsed seconds.
    """

    if not pcm:
        raise AudioOutputError("没有可播放的音频。")
    if sample_rate <= 0:
        raise AudioOutputError("音频采样率无效。")

    pcm = apply_output_volume(pcm, volume_percent)
    usable = len(pcm) - (len(pcm) % 2)
    if usable == 0:
        raise AudioOutputError("音频数据太短，无法播放。")
    duration = usable / float(sample_rate * 2)  # mono, signed 16-bit

    if stop_event is not None and stop_event.is_set():
        return PlaybackResult(played_seconds=0.0, duration_seconds=duration, stopped=True)

    fmt = WAVEFORMATEX()
    fmt.wFormatTag = _WAVE_FORMAT_PCM
    fmt.nChannels = 1
    fmt.nSamplesPerSec = int(sample_rate)
    fmt.wBitsPerSample = 16
    fmt.nBlockAlign = 2
    fmt.nAvgBytesPerSec = int(sample_rate) * 2
    fmt.cbSize = 0

    handle = wintypes.HANDLE()
    result = _winmm.waveOutOpen(
        ctypes.byref(handle),
        int(device.index),
        ctypes.byref(fmt),
        0,
        0,
        _CALLBACK_NULL,
    )
    if result != 0:
        raise AudioOutputError(
            f"无法打开播放设备“{device.name}”：{_mm_error_text(result)}"
        )

    prepared = False
    stopped = False
    started = time.monotonic()
    header = WAVEHDR()
    buffer = None

    try:
        buffer = (ctypes.c_char * usable).from_buffer_copy(pcm[:usable])
        header.lpData = ctypes.cast(buffer, ctypes.c_void_p)
        header.dwBufferLength = usable
        header.dwFlags = 0

        result = _winmm.waveOutPrepareHeader(handle, ctypes.byref(header), ctypes.sizeof(header))
        if result != 0:
            raise AudioOutputError(f"无法准备音频缓冲区：{_mm_error_text(result)}")
        prepared = True

        result = _winmm.waveOutWrite(handle, ctypes.byref(header), ctypes.sizeof(header))
        if result != 0:
            raise AudioOutputError(f"无法向播放设备写入音频：{_mm_error_text(result)}")

        last_report = -1.0
        while not (header.dwFlags & _WHDR_DONE):
            now = time.monotonic()
            if stop_event is not None and stop_event.is_set():
                stopped = True
                _winmm.waveOutReset(handle)
                break
            if on_progress is not None and now - last_report >= 0.08:
                last_report = now
                try:
                    on_progress(min(now - started, duration))
                except Exception:
                    # A display callback must never break audio playback.
                    pass
            time.sleep(0.01)

        elapsed = min(time.monotonic() - started, duration)
        if stopped:
            # waveOutReset marks queued buffers as done, but give the driver a
            # moment to release the buffer before it is unprepared.
            for _ in range(50):
                if header.dwFlags & _WHDR_DONE:
                    break
                time.sleep(0.005)
        elif on_progress is not None:
            try:
                on_progress(duration)
            except Exception:
                pass

        return PlaybackResult(
            played_seconds=float(elapsed), duration_seconds=duration, stopped=stopped
        )
    finally:
        if prepared:
            if not (header.dwFlags & _WHDR_DONE):
                _winmm.waveOutReset(handle)
                for _ in range(50):
                    if header.dwFlags & _WHDR_DONE:
                        break
                    time.sleep(0.005)
            # Unprepare can briefly return WAVERR_STILLPLAYING while reset is
            # propagating through the audio engine.
            for _ in range(50):
                unprepare = _winmm.waveOutUnprepareHeader(
                    handle, ctypes.byref(header), ctypes.sizeof(header)
                )
                if unprepare != _WAVERR_STILLPLAYING:
                    break
                time.sleep(0.01)
        _winmm.waveOutClose(handle)
        # Keep the buffer alive until waveOutClose has returned.
        _ = buffer
