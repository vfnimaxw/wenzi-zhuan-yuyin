"""Interactive helper for creating/updating config.json with a DPAPI-encrypted token."""

from __future__ import annotations

import getpass
import sys

from app_config import ConfigError, load_settings, write_config
from audio_output import resolve_output_device
from tts_client import API_URL, DEFAULT_RESOURCE_ID, DEFAULT_SAMPLE_RATE, TTSSettings


def _ask(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def main() -> int:
    current: TTSSettings | None = None
    try:
        current = load_settings()
    except ConfigError:
        current = None

    print("文字转语音 · 配置向导")
    print("Access Token 会用当前 Windows 用户的 DPAPI 加密后保存，不会明文写入磁盘。")
    print("这里不需要填写 Secret Key：本程序使用的 v3 单向流式接口不用它。")
    print()
    try:
        app_id = _ask("APP ID", current.app_id if current else "")
        voice_id = _ask("音色 ID", current.voice_id if current else "")
        token_prompt = "Access Token（留空保持现有）" if current and current.access_token else "Access Token"
        token = getpass.getpass(f"{token_prompt}: ").strip()
        if not token:
            token = current.access_token if current else ""
        resource_id = _ask(
            "资源 ID",
            (current.resource_id if current else DEFAULT_RESOURCE_ID) or DEFAULT_RESOURCE_ID,
        )
        device_name = _ask(
            "输出设备名称（输入“跟随系统”=系统默认）",
            (current.device_name if current else "") or "跟随系统",
        )
        if device_name.strip() in ("跟随系统", "跟随系统（默认）"):
            device_name = ""
        api_url = _ask("接口地址", (current.api_url if current else "") or API_URL)
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        return 1

    try:
        path = write_config(
            app_id=app_id,
            access_token=token,
            voice_id=voice_id,
            resource_id=resource_id,
            api_url=api_url,
            sample_rate=current.sample_rate if current else DEFAULT_SAMPLE_RATE,
            device_name=device_name,
        )
        # Validate newly-written config (including decrypting the token).
        check = load_settings(path)
    except Exception as exc:
        print(f"配置失败：{exc}", file=sys.stderr)
        return 1

    print(f"\n已保存：{path}")
    print("凭证：已使用 Windows DPAPI 加密（仅当前 Windows 用户可解密）。")
    device = resolve_output_device(check.device_name)
    if device is not None:
        print(f"输出通道：{device.name} 已就绪。")
    else:
        print(f"提示：当前没有找到输出设备“{check.device_name}”，请确认声卡已连接。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
