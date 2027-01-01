"""Load application settings and credentials for the local TTS player."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

from secure_store import SecureStoreError, protect_text, unprotect_text
from tts_client import API_URL, DEFAULT_RESOURCE_ID, DEFAULT_SAMPLE_RATE, TTSError, TTSSettings


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PREFERENCES_PATH = BASE_DIR / "preferences.json"


class ConfigError(TTSError):
    pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError as exc:
        raise ConfigError(
            "找不到配置文件 config.json。请点右上角“输入 / 输出设置”填写并保存。"
        ) from exc
    except json.JSONDecodeError as exc:
        raise ConfigError("配置文件 config.json 不是有效的 JSON，请检查格式。") from exc
    if not isinstance(value, dict):
        raise ConfigError("配置文件 config.json 的格式不正确。")
    return value


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else None


def load_settings(path: Path | str | None = None) -> TTSSettings:
    """Load settings, allowing non-secret and secret environment overrides."""

    config_path = Path(path) if path else CONFIG_PATH
    data = _read_json(config_path)

    access_token = _env("TTS_ACCESS_TOKEN")
    if access_token is None and not _env("TTS_API_KEY"):
        encrypted = str(data.get("access_token_dpapi") or "").strip()
        plain = str(data.get("access_token") or "").strip()
        if encrypted:
            try:
                access_token = unprotect_text(encrypted)
            except SecureStoreError as exc:
                raise ConfigError(f"{exc} 请运行 configure.py 重新保存 Access Token。") from exc
        elif plain:
            # Optional developer-friendly fallback; the generated config uses DPAPI.
            access_token = plain
        else:
            access_token = ""

    api_key = _env("TTS_API_KEY") or ""
    if not api_key:
        encrypted_key = str(data.get("api_key_dpapi") or "").strip()
        if encrypted_key:
            try:
                api_key = unprotect_text(encrypted_key)
            except SecureStoreError as exc:
                raise ConfigError(f"{exc} 请运行 configure.py 重新保存 API Key。") from exc
        else:
            api_key = str(data.get("api_key") or "")

    sample_rate_text = _env("TTS_SAMPLE_RATE") or str(data.get("sample_rate", DEFAULT_SAMPLE_RATE))
    try:
        sample_rate = int(sample_rate_text)
    except (TypeError, ValueError) as exc:
        raise ConfigError("配置中的 sample_rate（采样率）必须是整数。") from exc

    settings = TTSSettings(
        app_id=_env("TTS_APP_ID") or str(data.get("app_id") or "").strip(),
        access_token=access_token or "",
        voice_id=_env("TTS_VOICE_ID") or str(data.get("voice_id") or "").strip(),
        resource_id=_env("TTS_RESOURCE_ID")
        or str(data.get("resource_id") or DEFAULT_RESOURCE_ID).strip(),
        api_key=api_key.strip(),
        api_url=_env("TTS_API_URL") or str(data.get("api_url") or API_URL).strip(),
        sample_rate=sample_rate,
        # Empty means "follow the Windows system default".  A named endpoint
        # can still be selected explicitly from the settings dialog.
        device_name=(_env("TTS_DEVICE_NAME") or str(data.get("device_name") or "")).strip(),
    )
    try:
        settings.validate()
    except TTSError as exc:
        raise ConfigError(str(exc)) from exc
    return settings


def write_config(
    *,
    app_id: str,
    access_token: str = "",
    voice_id: str,
    resource_id: str = DEFAULT_RESOURCE_ID,
    api_key: str = "",
    api_url: str = API_URL,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    device_name: str = "",
    path: Path | str | None = None,
) -> Path:
    """Write config.json, encrypting secrets with Windows DPAPI.

    The supplied Secret Key is intentionally not part of the config: the v3
    unidirectional endpoint used by this app authenticates with APP ID and
    Access Token (or a newer API Key).
    """

    config_path = Path(path) if path else CONFIG_PATH
    if not (api_key or (app_id and access_token and voice_id)):
        raise ConfigError("缺少 APP ID、Access Token 或音色 ID。")

    data: dict[str, Any] = {
        "app_id": app_id.strip(),
        "voice_id": voice_id.strip(),
        "resource_id": resource_id.strip() or DEFAULT_RESOURCE_ID,
        "api_url": api_url.strip() or API_URL,
        "sample_rate": int(sample_rate),
        "device_name": device_name.strip(),
    }
    if api_key:
        data["api_key_dpapi"] = protect_text(api_key)
    else:
        data["access_token_dpapi"] = protect_text(access_token)
    config_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return config_path


def _finite_number(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label}偏好必须是数字。")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}偏好必须是数字。") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label}偏好必须是有限数字。")
    return number


def load_voice_preferences(
    path: Path | str | None = None,
) -> tuple[float, float, float]:
    """Load saved speed/pitch/volume values; missing values use neutral defaults."""

    preferences_path = Path(path) if path else PREFERENCES_PATH
    try:
        with preferences_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return 0.0, 0.0, 100.0
    if not isinstance(data, dict):
        raise ValueError("声音参数偏好文件格式不正确。")
    speed = _finite_number(data.get("speed_percent", 0.0), "语速")
    pitch = _finite_number(data.get("pitch_semitones", 0.0), "音调")
    # Older preference files only contained speed and pitch.
    volume = _finite_number(data.get("volume_percent", 100.0), "音量")
    return speed, pitch, volume


def save_voice_preferences(
    speed_percent: float,
    pitch_semitones: float,
    volume_percent: float = 100.0,
    path: Path | str | None = None,
) -> Path:
    """Atomically save speed (percent points), pitch (semitones), and output volume."""

    preferences_path = Path(path) if path else PREFERENCES_PATH
    speed = _finite_number(speed_percent, "语速")
    pitch = _finite_number(pitch_semitones, "音调")
    volume = _finite_number(volume_percent, "音量")
    preferences_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 2,
        "speed_percent": round(speed, 3),
        "pitch_semitones": round(pitch, 2),
        "volume_percent": round(volume, 2),
    }
    temp_path = preferences_path.with_name(preferences_path.name + ".tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temp_path, preferences_path)
    return preferences_path
