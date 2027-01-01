# 语音APIKEY工具

一个只在 Windows 本机运行的桌面文字转语音工具：输入文字，调用可配置的语音合成 HTTP API，把音频送到你选择的输出通道。默认跟随 Windows 系统默认输出，也可以在界面中改用指定的 `waveOut` 通道。

> **没有自备的 K（API 凭据）是用不了的。** 本项目不附带任何可用的 Key，也不提供共享 Key、代理或免费额度。下载后第一次打开会提示缺少 `config.json`，这是正常状态；你必须先在右上角「输入 / 输出设置」里填写自己申请的 APP ID、Access Token、音色 ID（或兼容接口的 API Key）并保存。没有这些凭据时只能打开界面，不能合成或播放语音；请不要把别人的 Key 放进本程序，也不要把自己的 Key 提交到公开仓库。

> **AI 生成声明：本项目的全部源代码、测试、文档和界面截图均由 AI 编写 / 生成。** 需求提出、参数选择及人工功能测试由使用者完成。使用前请自行审阅代码并遵守相关服务的条款。

![主界面](docs/screenshot.png)

> 截图中的 `S_demo_voice` 等为占位演示值，不是真实凭据。

填写自己的凭据在右上角的「输入 / 输出设置」里。下面这张图只把 APP ID、Access Token、音色 ID 三个凭据字段打了码，输出音频通道保留原样：

![输入 / 输出设置（凭据字段已打码）](docs/settings_dialog.png)

## 功能

- **文字转语音**：`Enter` 合成并播放，`Shift + Enter` 换行，`Esc` 或按钮停止；播放时仍可先输入下一段。
- **可改的输入**：在右上角「输入 / 输出设置」中填写 / 修改自己的 APP ID、Access Token、音色 ID。首次为空；保存后会记住，下次打开自动带出（Access Token 保持遮罩，可点「显示」查看）。
- **可改的输出**：选择「跟随系统（默认）」或具体的 Windows 音频输出通道。跟随系统时始终使用系统当前默认设备；选择具体设备时按名称匹配，找不到会提示，不会悄悄回落。
- **三根等长滑块**：语速 `0.500×`～`2.000×`（每档 `0.005×`）、音调 `-1.50`～`+1.50` 半音（每档 `0.05`）、音量 `0%`～`100%`（每档 `1%`）。默认 `1.000×` / `0.00` / `100%`。
  - 音量是播放前的软件增益，`0%` 静音、`100%` 原始电平；不会改系统或声卡音量。
  - 三个滑块的值在停止操作约 0.2 秒后自动保存，重开恢复；点「重置参数」恢复默认。
- **凭证保护**：Access Token 用 Windows DPAPI 加密后保存，磁盘没有明文；日志不记录朗读文本或凭据。
- **本地运行**：不带遥测、不监听端口，只访问配置的语音合成接口。
- **可换的 API**：界面可改 APP ID / Access Token / 音色 ID；`config.json` 里还可改 `api_url`、`resource_id`、`api_key` 等（也支持环境变量）。默认值只是一个可用的预设端点，不是写死的唯一服务；使用相同 HTTP/NDJSON 协议的服务可直接换地址和凭据。

## 环境

- Windows 10 / 11
- Python 3.10+（实际使用 3.12）
- Python 第三方依赖：无（使用标准库 Tkinter、ctypes 等）
- 可选：[FFmpeg](https://ffmpeg.org/)（带 `rubberband` 滤镜）。当语速不是整数百分比或音调不是整半音时，用它做本地精调；基础档位不需要 FFmpeg。

## 快速开始

仓库不附带 `.venv`。下载后在项目目录直接双击 **`文字转语音.exe`**（推荐，有应用图标）或 `启动文字转语音.bat`：如果还没有 `.venv`，启动器会自动寻找本机可用的 Python 3.10+（需带 tkinter），创建一次 `.venv`，然后启动程序。首次创建环境可能需要几秒，不需要提前执行 `py` 或 `pip install`。

`文字转语音.exe` 是一个很小的 Windows 入口程序（约 44 KB，用系统自带的 .NET Framework 编译器生成，源码在 `launcher.cs`），负责调用同目录的 `启动文字转语音.bat`。它不是独立单文件安装包：请保留整个项目目录，不要单独把 exe 拿走。

- 电脑需要先安装 Python 3.10+（推荐 3.12）。若未安装，到 [python.org](https://www.python.org/downloads/windows/) 下载安装，安装时勾选「Add python.exe to PATH」。
- 启动器会依次尝试 `py -3.12`、`py -3`、PATH 中的 `python`，以及常见安装目录，并实际检查版本和 tkinter。WindowsApps 里的 `python` 若只是应用商店的占位程序，会被自动跳过。
- 如果自动查找失败，可在 PowerShell 中用你实际 Python 3.10+ 的完整路径手动创建（只需创建一次）：

```powershell
& "C:\Path\to\python.exe" -m venv .venv
```

- 普通启动：双击 `文字转语音.exe`，或运行 `.\启动文字转语音.bat`。需要查看控制台报错时用 `启动文字转语音（调试）.bat`，它同样会自动准备 `.venv`。
- 创建好 `.venv` 后，可手动运行测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

也可以直接运行 `.\.venv\Scripts\python.exe tts_player.py`。

首次启动没有真实凭据：

1. 点右上角「输入 / 输出设置」。
2. 填写自己的 APP ID、Access Token、音色 ID，选择输出通道（默认跟随系统）。
3. 点「保存设置」或按 `Enter`。保存后下一次合成立即生效。

仓库不含真实凭据，也不包含 `.venv`、日志、缓存或本机配置。`config.json`、`preferences.json` 和 `logs/` 都是本机运行文件，已在 `.gitignore` 中；首次在设置里填写并保存后会自动生成。

## 安全说明

- APP ID、Access Token、音色 ID 由使用者自行申请和提供；不要把它们提交到公开仓库。
- Access Token 通过当前 Windows 用户的 DPAPI 加密；换 Windows 账号或换电脑后需要重新输入。
- 朗读文本不会写入日志，只记录字数、时长、请求 ID、语速 / 音调 / 音量等运行信息。
- 这是第三方 API 客户端，与任何接口提供方都没有隶属、合作或背书关系。接口费用、额度与使用条款由你选用的服务提供方决定。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

当前共 50 项测试，涵盖 API 请求与 NDJSON 解析、DPAPI 配置、音频设备解析、输出音量、变调 / 变速、偏好保存和取消逻辑。界面层另有手动 / 程序内验证：设置对话框、滑块等长、焦点回输入框、输出通道切换、设置保存后重新打开等。

## 文件结构

| 文件 | 作用 |
|---|---|
| `tts_player.py` | Tkinter 界面、输入 / 输出设置、播放线程、状态与进度 |
| `tts_client.py` | TTS HTTP v3 请求、NDJSON 解析、取消控制 |
| `audio_output.py` | Windows `waveOut` 设备解析、WAVE_MAPPER、软件音量和 PCM 播放 |
| `audio_dsp.py` | 亚整百分语速 / 亚半音音调的拆分、FFmpeg Rubber Band 精调 |
| `app_config.py` | 配置 / 偏好读写与环境变量覆盖 |
| `secure_store.py` | Windows DPAPI 的 ctypes 封装 |
| `configure.py` | 命令行配置向导（界面设置的备用入口） |
| `setup_env.ps1` | 首次启动时查找 Python 3.10+ 并创建 `.venv` |
| `文字转语音.exe` | 小程序入口（调用同目录的 `启动文字转语音.bat`） |
| `launcher.cs` | exe 启动器的源码 |
| `tests/` | 50 项单元测试 |
| `docs/` | 界面 / 设置对话框截图 |
| `启动文字转语音.bat` | 双击启动（`pythonw`，无控制台） |
| `config.example.json` | 配置结构示例（不含真实凭据） |

## 默认接口的参考文档

- [单向流式语音合成（HTTP）](https://docs.volcengine.com/docs/doubao-voice/unidirectional-streaming-text-to-speech-http?lang=zh)
- [鉴权方法（旧版 APP ID / Access Token）](https://docs.volcengine.com/docs/doubao-voice/authentication-method-1?lang=zh)

## 已知限制

- 仅支持 Windows；界面为中文。
- 需要网络和有效的语音合成服务凭据；**没有自备的 K 只能打开界面，不能用**，也没有内置免费额度或代理服务。
- 目前适配的是每个 `data` 分片为 base64 PCM、以 `code` 结束标记收尾的 HTTP/NDJSON 单向流式协议；换成请求 / 返回格式不同的 API 时，需要自行适配 `tts_client.py`。
- 亚整百分语速 / 亚半音音调的本地精调需要带 Rubber Band 的 FFmpeg；可在设置中的速度 / 音调档位感受到差异。
- `文字转语音.exe` 是启动入口，不是独立单文件包；未提供安装器或代码签名，首次运行可能遇到 Windows SmartScreen 提示。
- 未提供自动更新。
