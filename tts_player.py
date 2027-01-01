"""A small desktop text-to-speech player with editable API and output settings.

Run with Python 3.10+ on Windows.  The app uses only the Python standard
library (including tkinter), calls the configured TTS HTTP v3 API, and sends raw
PCM audio directly to the configured Windows waveOut endpoint through winmm.
"""

from __future__ import annotations

import ctypes
import logging
import math
import queue
import threading
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import ttk
from typing import Callable, Optional

from app_config import (
    ConfigError,
    load_settings,
    load_voice_preferences,
    save_voice_preferences,
    write_config,
)
from audio_dsp import (
    FinePitchError,
    apply_fine_processing,
    find_ffmpeg,
    split_pitch,
    split_speed,
)
from audio_output import (
    AudioDevice,
    AudioOutputError,
    PlaybackResult,
    SYSTEM_DEFAULT_NAME,
    WAVE_MAPPER,
    get_system_default_name,
    list_output_devices,
    play_pcm,
    resolve_output_device,
)
from tts_client import (
    API_URL,
    DEFAULT_RESOURCE_ID,
    DEFAULT_SAMPLE_RATE,
    MAX_TEXT_CHARS,
    SynthesisCancelled,
    SynthesisResult,
    TTSError,
    TTSSettings,
    synthesize,
)


APP_DIR = Path(__file__).resolve().parent
LOG_DIR = APP_DIR / "logs"
DEFAULT_DEVICE = SYSTEM_DEFAULT_NAME
SYSTEM_DEFAULT_LABEL = "跟随系统（默认）"

# Cool, neutral desktop palette with a restrained steel-blue accent.
BG = "#F3F5F8"
CARD_BG = "#FFFFFF"
CARD_BORDER = "#D9E0E8"
TEXT = "#1F2933"
MUTED = "#52606D"
SOFT_MUTED = "#7B8794"
PLACEHOLDER = "#94A3B0"
ACCENT = "#2F5D8C"
ACCENT_HOVER = "#28507A"
ACCENT_PRESS = "#214263"
ACCENT_DISABLED = "#C8D5E3"
ACCENT_DISABLED_TEXT = "#7F92A7"
OUTLINE_BUTTON_HOVER = "#F2F6FB"
OUTLINE_BUTTON_PRESS = "#E6EEF7"
OUTLINE_BUTTON_DISABLED = "#F5F7FA"
TRACK = "#E0E6ED"
SUCCESS = "#2E7D4F"
SUCCESS_BG = "#EAF4EE"
SUCCESS_BORDER = "#C8E0D2"
WARN = "#8A5A13"
WARN_BG = "#FFF4DC"
WARN_BORDER = "#E7D1A7"
ERROR = "#B42318"
FOCUS_OUTLINE = "#26496F"

FONT_FAMILY = "Microsoft YaHei UI"
MONO_FONT_FAMILY = "Segoe UI"

TITLE_FONT = (FONT_FAMILY, 18, "bold")
SUBTITLE_FONT = (FONT_FAMILY, 10)
SECTION_FONT = (FONT_FAMILY, 10, "bold")
EDITOR_FONT = (FONT_FAMILY, 12)
HINT_FONT = (FONT_FAMILY, 9)
COUNT_FONT = (FONT_FAMILY, 9)
ACTION_FONT = (FONT_FAMILY, 10, "bold")
STOP_FONT = (FONT_FAMILY, 10, "bold")
META_FONT = (FONT_FAMILY, 9)
TIME_FONT = (MONO_FONT_FAMILY, 10)
BADGE_FONT = (FONT_FAMILY, 10)
BADGE_SMALL_FONT = (FONT_FAMILY, 9)

# UI ranges (narrower and finer than the API's full documented limits).
UI_SPEECH_RATE_MIN = -50     # speech_rate units; 0.500x, half speed
UI_SPEECH_RATE_MAX = 100     # 2.000x
UI_SPEECH_RATE_STEP = 0.5    # half a percent = 0.005x
UI_PITCH_MIN = -1.5          # semitones
UI_PITCH_MAX = 1.5
UI_PITCH_STEP = 0.05         # semitones
UI_VOLUME_MIN = 0           # percent of the digital output level
UI_VOLUME_MAX = 100
UI_VOLUME_STEP = 1

# Pixel measurements in this file are written for a 96-DPI design and scaled
# after DPI awareness is enabled.  Point-based fonts are scaled by Tk itself.
_UI_SCALE = 1.0


def _px(value: float) -> int:
    return max(1, int(round(value * _UI_SCALE))) if value > 0 else int(round(value * _UI_SCALE))


def configure_logging() -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    root_logger = logging.getLogger()
    if any(isinstance(handler, RotatingFileHandler) for handler in root_logger.handlers):
        return
    root_logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(
        LOG_DIR / "tts_player.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root_logger.addHandler(handler)


def format_clock(seconds: float, *, round_up: bool = False) -> str:
    if round_up:
        total = max(0, int(math.ceil(max(0.0, seconds) - 0.000001)))
    else:
        total = max(0, int(seconds + 0.0001))
    return f"{total // 60}:{total % 60:02d}"


def short_device_name(name: str) -> str:
    """A compact, human-friendly rendering of the configured output device."""

    compact = name.replace("(2- E2x2 OTG)", "· E2x2 OTG").replace(" (", " · ").rstrip(")")
    return " ".join(compact.split())


def format_speed_multiplier(speech_rate: float) -> str:
    """Map the API's rate scale to its documented multiplier (1.00x at zero)."""

    return f"{1.0 + speech_rate / 100.0:.3f}×"


def format_pitch_semitones(pitch: float) -> str:
    if abs(pitch) < 0.005:
        return "0.00"
    return f"{pitch:+.2f}"


def format_volume_percent(volume: float | int) -> str:
    return f"{int(round(float(volume)))}%"


def _step_decimal_places(step: float) -> int:
    text = format(float(step), ".10f").rstrip("0").rstrip(".")
    return len(text.split(".", 1)[1]) if "." in text else 0


def _round_rect_points(
    x1: float, y1: float, x2: float, y2: float, radius: float, steps: int = 10
) -> list[float]:
    radius = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    points: list[float] = []
    if radius <= 0:
        return [x1, y1, x2, y1, x2, y2, x1, y2]
    corners = [
        (x2 - radius, y1 + radius, -90.0),
        (x2 - radius, y2 - radius, 0.0),
        (x1 + radius, y2 - radius, 90.0),
        (x1 + radius, y1 + radius, 180.0),
    ]
    for cx, cy, start in corners:
        for index in range(steps + 1):
            angle = math.radians(start + 90.0 * index / steps)
            points.append(cx + math.cos(angle) * radius)
            points.append(cy + math.sin(angle) * radius)
    return points


class RoundButton(tk.Canvas):
    """A Canvas-based rounded button with hover, pressed, and keyboard states."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        text: str,
        command: Callable[[], None],
        width: int,
        height: int,
        background: str,
        style: str = "primary",
        font: tuple = ACTION_FONT,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=height,
            background=background,
            highlightthickness=0,
            bd=0,
            takefocus=1,
        )
        self._text = text
        self._command = command
        self._width = width
        self._height = height
        self._style = style
        self._font = tkfont.Font(root=self, font=font)
        self._enabled = True
        self._hovered = False
        self._pressed = False
        self._focused = False
        self._draw()

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Return>", self._on_key)
        self.bind("<space>", self._on_key)

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._enabled == enabled:
            return
        self._enabled = enabled
        self._pressed = False
        self._hovered = False
        self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()

    def _palette(self) -> tuple[str, str, str]:
        if self._style == "primary":
            if not self._enabled:
                return ACCENT_DISABLED, ACCENT_DISABLED, ACCENT_DISABLED_TEXT
            if self._pressed:
                return ACCENT_PRESS, ACCENT_PRESS, "#FFFFFF"
            if self._hovered:
                return ACCENT_HOVER, ACCENT_HOVER, "#FFFFFF"
            return ACCENT, ACCENT, "#FFFFFF"

        # Secondary / outline button.
        if not self._enabled:
            return OUTLINE_BUTTON_DISABLED, "#DCE3EA", "#A7B2BF"
        if self._pressed:
            return OUTLINE_BUTTON_PRESS, "#BDC7D3", TEXT
        if self._hovered:
            return OUTLINE_BUTTON_HOVER, "#B5C2D0", TEXT
        return "#FFFFFF", "#CCD5DF", TEXT

    def _draw(self) -> None:
        self.delete("all")
        fill, outline, text_color = self._palette()
        inset = _px(2) if self._focused and self._enabled else 0.5 * _UI_SCALE
        stroke = max(1, _px(1))
        shape = _round_rect_points(
            inset,
            inset,
            self._width - inset,
            self._height - inset,
            14 * _UI_SCALE,
        )
        self.create_polygon(shape, fill=fill, outline=outline, width=stroke)
        if self._focused and self._enabled:
            edge = max(1, _px(1))
            focus_shape = _round_rect_points(
                edge, edge, self._width - edge, self._height - edge, 14 * _UI_SCALE
            )
            self.create_polygon(
                focus_shape, fill="", outline=FOCUS_OUTLINE, width=max(1, _px(2))
            )
            # Put the fill back inside the focus ring without losing the ring.
            if self._style == "primary":
                inner_inset = _px(3)
                inner = _round_rect_points(
                    inner_inset,
                    inner_inset,
                    self._width - inner_inset,
                    self._height - inner_inset,
                    12 * _UI_SCALE,
                )
                fill_color, outline_color, text_color = self._palette()
                self.create_polygon(inner, fill=fill_color, outline=outline_color, width=stroke)
        self.create_text(
            self._width / 2,
            self._height / 2 - _px(1),
            text=self._text,
            fill=text_color,
            font=self._font,
        )

    def _on_enter(self, _event: tk.Event) -> None:
        if self._enabled:
            self._hovered = True
            self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        self._draw()

    def _on_press(self, event: tk.Event) -> None:
        if self._enabled and 0 <= event.x <= self._width and 0 <= event.y <= self._height:
            self._pressed = True
            self._draw()

    def _on_release(self, event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        inside = 0 <= event.x <= self._width and 0 <= event.y <= self._height
        if self._enabled and was_pressed and inside:
            self._command()

    def _on_focus_in(self, _event: tk.Event) -> None:
        self._focused = True
        self._draw()

    def _on_focus_out(self, _event: tk.Event) -> None:
        self._focused = False
        self._draw()

    def _on_key(self, _event: tk.Event) -> str:
        if self._enabled:
            self._command()
        return "break"


class SliderControl(tk.Frame):
    """A compact, theme-matched slider with labels and keyboard/mouse support."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        background: str,
        title: str,
        minimum: float,
        maximum: float,
        step: float,
        initial: float = 0.0,
        origin: float = 0.0,
        reset_value: float = 0.0,
        range_labels: tuple[str, str],
        value_formatter: Callable[[float], str],
        command: Optional[Callable[[float], None]] = None,
    ) -> None:
        super().__init__(master, bg=background)
        self._minimum = float(minimum)
        self._maximum = float(maximum)
        self._step = float(step)
        self._origin = float(origin)
        self._reset_value = float(reset_value)
        self._decimals = _step_decimal_places(self._step)
        self._step_count = int(round((self._maximum - self._minimum) / self._step))
        self._tick = max(
            0,
            min(
                self._step_count,
                int(round((float(initial) - self._minimum) / self._step)),
            ),
        )
        self._value = self._value_for_tick(self._tick)
        self._value_formatter = value_formatter
        self._command = command
        self._range_labels = range_labels
        self._hovered = False
        self._pressed = False
        self._focused = False

        self.grid_columnconfigure(0, weight=1)
        tk.Label(
            self,
            text=title,
            font=(FONT_FAMILY, 10, "bold"),
            bg=background,
            fg=TEXT,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self._value_label = tk.Label(
            self,
            text=value_formatter(self._value),
            font=(FONT_FAMILY, 10, "bold"),
            bg=background,
            fg=ACCENT,
            width=7,
            anchor="e",
        )
        self._value_label.grid(row=0, column=1, sticky="e")
        self._canvas = tk.Canvas(
            self,
            height=_px(42),
            bg=background,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
        )
        self._canvas.grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(_px(2), 0)
        )
        self._range_font = tkfont.Font(root=self, font=(FONT_FAMILY, 8))
        self._canvas.bind("<Configure>", lambda _event: self._draw())
        self._canvas.bind("<ButtonPress-1>", self._on_press)
        self._canvas.bind("<B1-Motion>", self._on_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_release)
        self._canvas.bind("<Enter>", self._on_enter)
        self._canvas.bind("<Leave>", self._on_leave)
        self._canvas.bind("<FocusIn>", self._on_focus_in)
        self._canvas.bind("<FocusOut>", self._on_focus_out)
        self._canvas.bind("<Left>", lambda _event: self._nudge(-1))
        self._canvas.bind("<Right>", lambda _event: self._nudge(1))
        self._canvas.bind("<Home>", lambda _event: self.set_value(self._minimum))
        self._canvas.bind("<End>", lambda _event: self.set_value(self._maximum))
        self._canvas.bind("<MouseWheel>", self._on_wheel)
        self._draw()

    def _value_for_tick(self, tick: int) -> float | int:
        raw = self._minimum + tick * self._step
        if self._decimals == 0:
            return int(round(raw))
        return round(raw, self._decimals)

    def get(self) -> float | int:
        return self._value

    def set_value(self, value: float | int) -> None:
        tick = int(round((float(value) - self._minimum) / self._step))
        tick = max(0, min(self._step_count, tick))
        snapped = self._value_for_tick(tick)
        changed = abs(float(snapped) - float(self._value)) > 1e-9
        self._tick = tick
        self._value = snapped
        self._value_label.configure(text=self._value_formatter(snapped))
        self._draw()
        if changed and self._command is not None:
            self._command(snapped)

    def reset(self) -> None:
        self.set_value(self._reset_value)

    def _geometry(self) -> tuple[int, int, int, int]:
        width = self._canvas.winfo_width()
        height = self._canvas.winfo_height()
        left = _px(9)
        right = max(left + 1, width - _px(9))
        return width, height, left, right

    def _x_for(self, value: float, left: int, right: int) -> float:
        fraction = (value - self._minimum) / float(self._maximum - self._minimum)
        return left + (right - left) * fraction

    def _draw(self) -> None:
        canvas = self._canvas
        canvas.delete("all")
        width, height, left, right = self._geometry()
        if width <= _px(40) or height <= 0:
            return
        track_y = _px(13)
        line_width = _px(5)
        radius = _px(8)
        canvas.create_line(
            left, track_y, right, track_y, fill=TRACK, width=line_width, capstyle="round"
        )

        origin_x = self._x_for(self._origin, left, right)
        value_x = self._x_for(self._value, left, right)
        # A small neutral tick marks the no-change position when it is inside
        # the range (for pitch, 0 is exactly in the middle).
        if self._minimum + 1e-9 < self._origin < self._maximum - 1e-9:
            canvas.create_line(
                origin_x,
                track_y + _px(7),
                origin_x,
                track_y + _px(10),
                fill="#AAB7C5",
                width=max(1, _px(1)),
            )
        if abs(value_x - origin_x) > 0.3:
            canvas.create_line(
                origin_x,
                track_y,
                value_x,
                track_y,
                fill=ACCENT,
                width=line_width,
                capstyle="round",
            )
        if self._focused:
            r = radius + _px(4)
            canvas.create_oval(
                value_x - r,
                track_y - r,
                value_x + r,
                track_y + r,
                outline="#ABC0D7",
                width=max(1, _px(1)),
            )
        canvas.create_oval(
            value_x - radius,
            track_y - radius,
            value_x + radius,
            track_y + radius,
            fill="#F1F6FC" if (self._hovered or self._pressed) else "#FFFFFF",
            outline=ACCENT,
            width=max(1, _px(2)),
        )
        label_y = height - _px(8)
        canvas.create_text(
            _px(1),
            label_y,
            text=self._range_labels[0],
            anchor="w",
            fill=SOFT_MUTED,
            font=self._range_font,
        )
        canvas.create_text(
            width - _px(1),
            label_y,
            text=self._range_labels[1],
            anchor="e",
            fill=SOFT_MUTED,
            font=self._range_font,
        )

    def _value_from_x(self, x: int) -> float | int:
        _width, _height, left, right = self._geometry()
        clamped = max(left, min(right, x))
        fraction = (clamped - left) / float(max(1, right - left))
        tick = max(0, min(self._step_count, int(round(fraction * self._step_count))))
        return self._value_for_tick(tick)

    def _on_press(self, event: tk.Event) -> None:
        self._pressed = True
        self.set_value(self._value_from_x(event.x))
        self._draw()

    def _on_drag(self, event: tk.Event) -> None:
        if self._pressed:
            self.set_value(self._value_from_x(event.x))

    def _on_release(self, _event: tk.Event) -> None:
        self._pressed = False
        self._draw()

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._draw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        self._draw()

    def _on_focus_in(self, _event: tk.Event) -> None:
        self._focused = True
        self._draw()

    def _on_focus_out(self, _event: tk.Event) -> None:
        self._focused = False
        self._draw()

    def _nudge(self, direction: int) -> str:
        self.set_value(self._value + direction * self._step)
        return "break"

    def _on_wheel(self, event: tk.Event) -> str:
        if event.delta:
            self._nudge(1 if event.delta > 0 else -1)
        return "break"


class ProgressStrip(tk.Canvas):
    """A slim rounded progress strip with idle, bouncing and determinate modes."""

    def __init__(self, master: tk.Misc, *, background: str, height: int = 8) -> None:
        super().__init__(
            master,
            height=_px(height) + _px(2),
            background=background,
            highlightthickness=0,
            bd=0,
        )
        self._state = "idle"
        self._fraction = 0.0
        self._phase = 0.0
        self._after_id: Optional[str] = None
        self.bind("<Configure>", lambda _event: self._redraw())

    def _cancel_animation(self) -> None:
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def clear(self) -> None:
        self._cancel_animation()
        self._state = "idle"
        self._fraction = 0.0
        self._redraw()

    def start_indeterminate(self) -> None:
        self._cancel_animation()
        self._state = "indeterminate"
        self._phase = 0.0
        self._tick()

    def set_progress(self, fraction: float) -> None:
        self._cancel_animation()
        self._state = "determinate"
        self._fraction = max(0.0, min(1.0, float(fraction)))
        self._redraw()

    def _tick(self) -> None:
        if self._state != "indeterminate":
            return
        self._phase = (self._phase + 0.027) % 1.0
        self._redraw()
        self._after_id = self.after(30, self._tick)

    def _redraw(self) -> None:
        self.delete("all")
        width = self.winfo_width()
        height = self.winfo_height()
        margin = _px(3)
        line_width = _px(6)
        if width <= margin * 2 + 2:
            return
        y = height / 2.0
        self.create_line(
            margin, y, width - margin, y, fill=TRACK, width=line_width, capstyle="round"
        )
        if self._state == "indeterminate":
            segment = max(float(_px(42)), width * 0.2)
            travel = max(0.0, width - segment - margin * 2 - _px(2))
            x = margin + _px(1) + travel * (0.5 - 0.5 * math.cos(self._phase * 2 * math.pi))
            self.create_line(
                x, y, x + segment, y, fill=ACCENT, width=line_width, capstyle="round"
            )
        elif self._state == "determinate" and self._fraction > 0:
            right = margin + (width - margin * 2) * self._fraction
            self.create_line(
                margin,
                y,
                max(float(margin + 1), right),
                y,
                fill=ACCENT,
                width=line_width,
                capstyle="round",
            )


def _synthesize_cancellable(
    text: str,
    settings: TTSSettings,
    *,
    speech_rate: int,
    pitch: int,
    cancel_event: threading.Event,
) -> SynthesisResult:
    """Wait for the network call in short slices so Stop takes effect at once.

    The HTTP read itself is blocking.  Running it on a small daemon helper lets
    the job worker abandon the wait immediately when Stop is pressed; the
    helper also receives the same cancel_event and exits as soon as the socket
    yields the next line or its timeout expires.
    """

    if cancel_event.is_set():
        raise SynthesisCancelled()
    done = threading.Event()
    holder: dict[str, object] = {}

    def run() -> None:
        try:
            holder["result"] = synthesize(
                text,
                settings,
                speech_rate=speech_rate,
                pitch=pitch,
                cancel_event=cancel_event,
            )
        except BaseException as exc:
            holder["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, name="tts-network", daemon=True).start()
    while not done.wait(0.05):
        if cancel_event.is_set():
            raise SynthesisCancelled()
    if cancel_event.is_set():
        raise SynthesisCancelled()
    if "error" in holder:
        raise holder["error"]  # type: ignore[misc]
    return holder["result"]  # type: ignore[return-value]


class TTSPlayerApp:
    POLL_MS = 35

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings: Optional[TTSSettings] = None
        self.config_error: Optional[str] = None
        self.device: Optional[AudioDevice] = None
        self.busy = False
        self.job_id = 0
        self.stop_event: Optional[threading.Event] = None
        self.events: queue.Queue = queue.Queue()
        self._closing = False
        self._current_duration_result: Optional[SynthesisResult] = None
        self._placeholder_text = "在这里输入或粘贴要朗读的文字……"
        self._prefs_save_after: Optional[str] = None
        self._saved_preferences: Optional[tuple[float, float, float]] = None
        self._settings_dialog: Optional[tk.Toplevel] = None
        try:
            self._initial_speed, self._initial_pitch, self._initial_volume = (
                load_voice_preferences()
            )
            self._preferences_loaded = True
        except Exception as exc:
            logging.warning("Could not load voice preferences: %s", exc)
            self._initial_speed, self._initial_pitch = 0.0, 0.0
            self._initial_volume = 100.0
            self._preferences_loaded = False

        self._build_ui()
        if self._preferences_loaded:
            self._saved_preferences = (
                self._initial_speed,
                self._initial_pitch,
                self._initial_volume,
            )
        self._show_placeholder()
        self._load_configuration()
        self._load_device(show_feedback=False)
        self._show_ready_status()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind_all("<Escape>", self._on_escape)
        self.root.bind_all(
            "<ButtonRelease-1>", self._on_any_pointer_release, add="+"
        )
        self.root.after(self.POLL_MS, self._poll_events)

    # ------------------------------------------------------------------ UI --

    def _build_ui(self) -> None:
        self.root.title("文字转语音")
        self.root.configure(bg=BG)
        icon_path = APP_DIR / "assets" / "tts_player.ico"
        if icon_path.exists():
            try:
                self.root.iconbitmap(default=str(icon_path))
            except tk.TclError:
                pass
        self.root.minsize(_px(800), _px(700))
        self.root.geometry(f"{_px(900)}x{_px(700)}")
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        self._build_header()
        self._build_editor_card()
        self._build_action_row()
        self._build_status_area()

    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.grid(row=0, column=0, sticky="ew", padx=_px(40), pady=(_px(24), _px(14)))
        header.grid_columnconfigure(0, weight=1)

        titles = tk.Frame(header, bg=BG)
        titles.grid(row=0, column=0, sticky="w")
        tk.Label(
            titles,
            text="文字转语音",
            font=TITLE_FONT,
            bg=BG,
            fg=TEXT,
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            titles,
            text="输入文字，合成后播放到所选的音频通道。",
            font=SUBTITLE_FONT,
            bg=BG,
            fg=MUTED,
            anchor="w",
        ).pack(anchor="w", pady=(_px(4), 0))

        right_header = tk.Frame(header, bg=BG)
        right_header.grid(
            row=0, column=1, sticky="e", padx=(_px(24), 0)
        )

        self.device_badge = tk.Canvas(
            right_header,
            width=_px(342),
            height=_px(46),
            bg=BG,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self.device_badge.pack(side="top", anchor="e")
        self.device_badge.bind("<Button-1>", lambda _event: self._load_device(show_feedback=True))
        self.device_badge.configure(takefocus=1)
        self.device_badge.bind("<Return>", lambda _event: self._load_device(show_feedback=True))
        self.device_badge.bind("<space>", lambda _event: self._load_device(show_feedback=True))

        self.settings_button = tk.Button(
            right_header,
            text="输入 / 输出设置",
            command=self._open_settings,
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG,
            fg=ACCENT,
            activebackground=BG,
            activeforeground=ACCENT_HOVER,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=_px(3),
            pady=_px(2),
            takefocus=0,
        )
        self.settings_button.pack(side="top", anchor="e", pady=(_px(4), 0))
        self.settings_button.bind(
            "<Enter>", lambda _e: self.settings_button.configure(fg=ACCENT_HOVER)
        )
        self.settings_button.bind(
            "<Leave>", lambda _e: self.settings_button.configure(fg=ACCENT)
        )

    def _build_editor_card(self) -> None:
        self.card = tk.Frame(
            self.root,
            bg=CARD_BG,
            highlightthickness=_px(1),
            highlightbackground=CARD_BORDER,
            highlightcolor=CARD_BORDER,
            bd=0,
        )
        self.card.grid(row=1, column=0, sticky="nsew", padx=_px(40))
        self.card.grid_columnconfigure(0, weight=1)
        self.card.grid_rowconfigure(1, weight=1)

        top = tk.Frame(self.card, bg=CARD_BG)
        top.grid(
            row=0, column=0, sticky="ew", padx=_px(26), pady=(_px(18), _px(8))
        )
        top.grid_columnconfigure(0, weight=1)
        tk.Label(
            top,
            text="要朗读的文字",
            font=SECTION_FONT,
            bg=CARD_BG,
            fg=TEXT,
        ).grid(row=0, column=0, sticky="w")
        self.count_label = tk.Label(
            top,
            text=f"0 / {MAX_TEXT_CHARS:,} 字",
            font=COUNT_FONT,
            bg=CARD_BG,
            fg=SOFT_MUTED,
        )
        self.count_label.grid(row=0, column=1, sticky="e")

        holder = tk.Frame(self.card, bg=CARD_BG)
        holder.grid(row=1, column=0, sticky="nsew", padx=_px(26))
        holder.grid_columnconfigure(0, weight=1)
        holder.grid_rowconfigure(0, weight=1)

        self.text = tk.Text(
            holder,
            wrap="char",
            undo=True,
            maxundo=-1,
            height=8,
            relief="flat",
            bd=0,
            bg="#FCFDFE",
            fg=TEXT,
            insertbackground=TEXT,
            insertwidth=_px(2),
            selectbackground="#D2E2F3",
            selectforeground=TEXT,
            highlightthickness=_px(1),
            highlightbackground="#C7D0DA",
            highlightcolor="#2F5D8C",
            padx=_px(18),
            pady=_px(15),
            font=EDITOR_FONT,
        )
        self.text.grid(row=0, column=0, sticky="nsew")
        self.text.edit_modified(False)

        # The placeholder is an overlay label, not text inside the widget.
        # That keeps it out of the undo history and never changes typed content.
        self.placeholder_label = tk.Label(
            holder,
            text=self._placeholder_text,
            font=EDITOR_FONT,
            bg="#FCFDFE",
            fg=PLACEHOLDER,
            anchor="nw",
            justify="left",
            cursor="xterm",
        )
        self.placeholder_label.bind("<Button-1>", self._on_placeholder_click)

        # A minimal scrollbar, shown only when there is enough content to scroll.
        self.scrollbar = tk.Scrollbar(
            holder,
            orient="vertical",
            command=self.text.yview,
            width=_px(11),
            relief="flat",
            bd=0,
            highlightthickness=0,
            troughcolor="#F6F8FB",
            background="#C8D1DC",
            activebackground="#B1BFCE",
            elementborderwidth=0,
        )
        self.text.configure(yscrollcommand=self._on_text_scrolled)
        self.text.bind("<<Modified>>", self._on_text_modified)
        self.text.bind("<FocusIn>", self._on_text_focus_in)
        self.text.bind("<FocusOut>", self._on_text_focus_out)
        self.text.bind("<Return>", self._on_text_return)
        self.text.bind("<KP_Enter>", self._on_text_return)

        divider = tk.Frame(self.card, height=_px(1), bg="#E3E8EE", bd=0)
        divider.grid(
            row=2, column=0, sticky="ew", padx=_px(26), pady=(_px(2), _px(8))
        )

        tuner = tk.Frame(self.card, bg=CARD_BG)
        tuner.grid(
            row=3, column=0, sticky="ew", padx=_px(26), pady=(0, _px(8))
        )
        tuner.grid_columnconfigure(0, weight=1, uniform="sound")
        tuner.grid_columnconfigure(1, weight=1, uniform="sound")
        tuner.grid_columnconfigure(2, weight=1, uniform="sound")
        self.speed_control = SliderControl(
            tuner,
            background=CARD_BG,
            title="语速",
            minimum=UI_SPEECH_RATE_MIN,
            maximum=UI_SPEECH_RATE_MAX,
            step=UI_SPEECH_RATE_STEP,
            initial=self._initial_speed,
            origin=0,
            reset_value=0,
            range_labels=("0.5×", "2.0×"),
            value_formatter=format_speed_multiplier,
            command=self._on_voice_controls_changed,
        )
        self.speed_control.grid(row=0, column=0, sticky="ew", padx=(0, _px(16)))
        self.pitch_control = SliderControl(
            tuner,
            background=CARD_BG,
            title="音调",
            minimum=UI_PITCH_MIN,
            maximum=UI_PITCH_MAX,
            step=UI_PITCH_STEP,
            initial=self._initial_pitch,
            origin=0,
            reset_value=0,
            range_labels=("-1.5", "+1.5"),
            value_formatter=format_pitch_semitones,
            command=self._on_voice_controls_changed,
        )
        self.pitch_control.grid(
            row=0, column=1, sticky="ew", padx=(_px(8), _px(8))
        )
        self.volume_control = SliderControl(
            tuner,
            background=CARD_BG,
            title="音量",
            minimum=UI_VOLUME_MIN,
            maximum=UI_VOLUME_MAX,
            step=UI_VOLUME_STEP,
            initial=self._initial_volume,
            origin=0,
            reset_value=100,
            range_labels=("0%", "100%"),
            value_formatter=format_volume_percent,
            command=self._on_voice_controls_changed,
        )
        self.volume_control.grid(row=0, column=2, sticky="ew", padx=(_px(16), 0))

        hint_row = tk.Frame(self.card, bg=CARD_BG)
        hint_row.grid(
            row=4, column=0, sticky="ew", padx=_px(26), pady=(_px(2), _px(16))
        )
        hint_row.grid_columnconfigure(0, weight=1)
        tk.Label(
            hint_row,
            text="Enter 合成并播放    ·    Shift + Enter 换行    ·    Esc 停止",
            font=HINT_FONT,
            bg=CARD_BG,
            fg=SOFT_MUTED,
        ).grid(row=0, column=0, sticky="w")
        self.reset_button = tk.Button(
            hint_row,
            text="重置参数",
            command=self._reset_voice_controls,
            font=HINT_FONT,
            bg=CARD_BG,
            fg=MUTED,
            activebackground=CARD_BG,
            activeforeground=ACCENT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=_px(3),
            pady=_px(2),
            takefocus=0,
        )
        self.reset_button.grid(row=0, column=1, sticky="e", padx=(0, _px(16)))
        self.reset_button.bind(
            "<Enter>", lambda _e: self.reset_button.configure(fg=ACCENT)
        )
        self.reset_button.bind(
            "<Leave>", lambda _e: self.reset_button.configure(fg=MUTED)
        )
        self.clear_button = tk.Button(
            hint_row,
            text="清空文字",
            command=self._clear_text,
            font=HINT_FONT,
            bg=CARD_BG,
            fg=MUTED,
            activebackground=CARD_BG,
            activeforeground=ACCENT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=_px(3),
            pady=_px(2),
            takefocus=0,
        )
        self.clear_button.grid(row=0, column=2, sticky="e")
        self.clear_button.bind("<Enter>", lambda _e: self.clear_button.configure(fg=ACCENT))
        self.clear_button.bind("<Leave>", lambda _e: self.clear_button.configure(fg=MUTED))

    def _build_action_row(self) -> None:
        actions = tk.Frame(self.root, bg=BG)
        actions.grid(row=2, column=0, sticky="ew", padx=_px(40), pady=(_px(16), 0))

        self.play_button = RoundButton(
            actions,
            text="合成并播放",
            command=self._on_play,
            width=_px(208),
            height=_px(52),
            background=BG,
            style="primary",
            font=ACTION_FONT,
        )
        self.play_button.pack(side="left")

        self.stop_button = RoundButton(
            actions,
            text="停止",
            command=self._on_stop,
            width=_px(108),
            height=_px(52),
            background=BG,
            style="outline",
            font=STOP_FONT,
        )
        self.stop_button.pack(side="left", padx=(_px(12), 0))
        self.stop_button.set_enabled(False)

        meta = tk.Frame(actions, bg=BG)
        meta.pack(side="right", pady=(0, 0))
        tk.Label(meta, text="音色", font=META_FONT, bg=BG, fg=SOFT_MUTED).pack(
            side="left", padx=(0, _px(8))
        )
        self.voice_label = tk.Label(
            meta, text="—", font=(FONT_FAMILY, 9, "bold"), bg=BG, fg=MUTED
        )
        self.voice_label.pack(side="left")

    def _build_status_area(self) -> None:
        self.status_area = tk.Frame(self.root, bg=BG)
        self.status_area.grid(
            row=3, column=0, sticky="ew", padx=_px(40), pady=(_px(14), _px(22))
        )
        self.status_area.grid_columnconfigure(0, weight=1)

        line = tk.Frame(self.status_area, bg=BG)
        line.grid(row=0, column=0, sticky="ew")
        line.grid_columnconfigure(1, weight=1)

        self.dot_canvas = tk.Canvas(
            line, width=_px(12), height=_px(16), bg=BG, highlightthickness=0, bd=0
        )
        self.dot_canvas.grid(row=0, column=0, padx=(0, _px(10)), sticky="w")
        self.message_label = tk.Label(
            line,
            text="",
            font=(FONT_FAMILY, 10),
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
        )
        self.message_label.grid(row=0, column=1, sticky="w")
        self.time_label = tk.Label(
            line, text="", font=TIME_FONT, bg=BG, fg=SOFT_MUTED, anchor="e"
        )
        self.time_label.grid(row=0, column=2, sticky="e", padx=(_px(14), 0))

        self.progress = ProgressStrip(self.status_area, background=BG)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(_px(11), 0))
        self.status_area.bind("<Configure>", self._on_status_resize)

    def _on_status_resize(self, event: tk.Event) -> None:
        self.message_label.configure(wraplength=max(_px(280), event.width - _px(130)))

    # ------------------------------------------------------------ Device UI --

    def _draw_device_badge(self) -> None:
        canvas = self.device_badge
        canvas.delete("all")
        width = _px(342)
        height = _px(46)
        if self.device is not None:
            fill, outline, dot_color, text_color = (
                SUCCESS_BG,
                SUCCESS_BORDER,
                SUCCESS,
                SUCCESS,
            )
            label = "输出"
            value = short_device_name(self.device.name)
        else:
            fill, outline, dot_color, text_color = WARN_BG, WARN_BORDER, WARN, WARN
            label = "输出"
            value = "未找到所选通道 · 点击重试"

        canvas.create_polygon(
            _round_rect_points(
                max(1, _px(1)),
                max(1, _px(1)),
                width - max(1, _px(1)),
                height - max(1, _px(1)),
                _px(22),
            ),
            fill=fill,
            outline=outline,
            width=max(1, _px(1)),
        )
        canvas.create_oval(
            _px(18), _px(19), _px(26), _px(27), fill=dot_color, outline=""
        )
        label_font = tkfont.Font(root=self.root, font=BADGE_SMALL_FONT)
        value_font = tkfont.Font(root=self.root, font=BADGE_FONT)
        x = _px(35)
        canvas.create_text(x, height / 2, text=label, anchor="w", fill=dot_color, font=label_font)
        x += label_font.measure(label) + _px(12)
        canvas.create_text(x, height / 2, text=value, anchor="w", fill=text_color, font=value_font)
        canvas.configure(cursor="hand2")

    def _load_device(self, *, show_feedback: bool) -> None:
        preferred = self.settings.device_name if self.settings else DEFAULT_DEVICE
        try:
            self.device = resolve_output_device(preferred)
        except Exception:
            logging.exception("Failed to enumerate Windows waveOut devices")
            self.device = None
        self._draw_device_badge()

        if show_feedback and not self.busy:
            if self.device is not None:
                if self.device.index == WAVE_MAPPER:
                    actual = get_system_default_name()
                    detail = f"跟随系统（当前默认：{actual}）" if actual else "跟随系统"
                else:
                    detail = self.device.name
                self._set_status(
                    "info",
                    f"输出通道：{detail}",
                    dot_color=SUCCESS,
                )
            else:
                self._set_status(
                    "device_missing",
                    f"未找到输出设备“{preferred}”，请确认声卡已连接。",
                    dot_color=WARN,
                )

    # --------------------------------------------------------------- Config --

    def _load_configuration(self) -> None:
        try:
            self.settings = load_settings()
            self.config_error = None
        except ConfigError as exc:
            self.settings = None
            self.config_error = str(exc)
            logging.error("Configuration error: %s", exc)
        except Exception as exc:
            self.settings = None
            self.config_error = f"读取配置时发生意外错误：{type(exc).__name__}: {exc}"
            logging.exception("Unexpected error while loading configuration")

        self._update_voice_label()

    def _update_voice_label(self) -> None:
        if self.settings is not None:
            voice = self.settings.voice_id
            shown = voice if len(voice) <= 24 else voice[:23] + "…"
            self.voice_label.configure(text=shown)
        else:
            self.voice_label.configure(text="—")

    # -------------------------------------------------------- Settings dialog --

    def _open_settings(self) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.lift()
            return
        if self.busy:
            self._set_status(
                "warn",
                "请先等当前合成/播放结束，再修改输入或输出设置。",
                dot_color=WARN,
            )
            return

        current = self.settings
        app_id = current.app_id if current else ""
        access_token = current.access_token if current else ""
        voice_id = current.voice_id if current else ""
        selected_device = (current.device_name if current else "").strip()
        if selected_device in (SYSTEM_DEFAULT_NAME, "跟随系统（默认）"):
            selected_device = ""

        dialog = tk.Toplevel(self.root)
        self._settings_dialog = dialog
        dialog.withdraw()
        dialog.title("输入 / 输出设置")
        dialog.configure(bg=BG)
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.protocol("WM_DELETE_WINDOW", self._cancel_settings)
        dialog.bind("<Escape>", self._on_settings_escape)
        dialog.bind("<Return>", self._on_settings_return)

        body = tk.Frame(dialog, bg=BG)
        body.pack(fill="both", expand=True, padx=_px(30), pady=_px(24))
        tk.Label(
            body,
            text="输入 / 输出设置",
            font=(FONT_FAMILY, 18, "bold"),
            bg=BG,
            fg=TEXT,
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            body,
            text="修改后会加密保存到本机配置，并立即用于下一次合成。",
            font=SUBTITLE_FONT,
            bg=BG,
            fg=MUTED,
            anchor="w",
        ).pack(anchor="w", pady=(_px(4), _px(14)))
        tk.Label(
            body,
            text="还没有保存时输入框为空；填好并保存后会记住，下次打开自动带出。",
            font=HINT_FONT,
            bg=BG,
            fg=SOFT_MUTED,
            anchor="w",
        ).pack(anchor="w", pady=(0, _px(10)))

        panel = tk.Frame(
            body,
            bg=CARD_BG,
            highlightthickness=_px(1),
            highlightbackground=CARD_BORDER,
            bd=0,
        )
        panel.pack(fill="x")
        panel.grid_columnconfigure(1, weight=1)

        def make_entry(parent: tk.Misc, variable: tk.StringVar) -> tk.Entry:
            return tk.Entry(
                parent,
                textvariable=variable,
                font=(FONT_FAMILY, 11),
                bg="#FCFDFE",
                fg=TEXT,
                insertbackground=TEXT,
                insertwidth=_px(2),
                selectbackground="#D2E2F3",
                selectforeground=TEXT,
                relief="flat",
                bd=0,
                highlightthickness=_px(1),
                highlightbackground="#C7D0DA",
                highlightcolor="#2F5D8C",
            )

        def field_label(text: str, row: int) -> None:
            top = _px(16) if row == 0 else _px(12)
            tk.Label(
                panel,
                text=text,
                font=(FONT_FAMILY, 10, "bold"),
                bg=CARD_BG,
                fg=TEXT,
                anchor="w",
            ).grid(
                row=row,
                column=0,
                sticky="w",
                padx=(_px(22), _px(14)),
                pady=(top, 0),
            )

        # The inputs are blank until something has been saved.  Values the
        # user filled in earlier are restored, so saving is remembered.
        self._settings_appid_var = tk.StringVar(master=dialog, value=app_id)
        self._settings_token_var = tk.StringVar(master=dialog, value=access_token)
        self._settings_voice_var = tk.StringVar(master=dialog, value=voice_id)
        self._settings_error_var = tk.StringVar(master=dialog, value="")

        field_label("APP ID", 0)
        self._settings_appid_entry = make_entry(panel, self._settings_appid_var)
        self._settings_appid_entry.grid(
            row=0,
            column=1,
            sticky="ew",
            padx=(0, _px(22)),
            pady=(_px(16), 0),
            ipady=_px(6),
        )

        field_label("Access Token", 1)
        token_frame = tk.Frame(panel, bg=CARD_BG)
        token_frame.grid(
            row=1,
            column=1,
            sticky="ew",
            padx=(0, _px(22)),
            pady=(_px(12), 0),
        )
        token_frame.grid_columnconfigure(0, weight=1)
        self._settings_token_entry = make_entry(token_frame, self._settings_token_var)
        self._settings_token_entry.configure(show="•")
        self._settings_token_entry.grid(
            row=0, column=0, sticky="ew", ipady=_px(6)
        )
        self._settings_show_token_button = tk.Button(
            token_frame,
            text="显示",
            command=self._toggle_settings_token,
            font=HINT_FONT,
            bg=CARD_BG,
            fg=MUTED,
            activebackground=CARD_BG,
            activeforeground=ACCENT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=_px(4),
            pady=_px(2),
            takefocus=0,
        )
        self._settings_show_token_button.grid(
            row=0, column=1, padx=(_px(6), 0), sticky="e"
        )

        field_label("音色 ID", 2)
        self._settings_voice_entry = make_entry(panel, self._settings_voice_var)
        self._settings_voice_entry.grid(
            row=2,
            column=1,
            sticky="ew",
            padx=(0, _px(22)),
            pady=(_px(12), 0),
            ipady=_px(6),
        )

        field_label("输出音频通道", 3)
        devices = list_output_devices()
        default_actual = get_system_default_name()
        self._settings_device_values = [""] + [device.name for device in devices]
        device_labels = [SYSTEM_DEFAULT_LABEL] + [device.name for device in devices]
        if selected_device and selected_device not in self._settings_device_values:
            self._settings_device_values.append(selected_device)
            device_labels.append(f"{selected_device}（未找到）")
        try:
            selected_index = self._settings_device_values.index(selected_device)
        except ValueError:
            selected_index = 0
        self._settings_device_combo = ttk.Combobox(
            panel,
            state="readonly",
            values=device_labels,
            font=(FONT_FAMILY, 10),
            width=38,
        )
        self._settings_device_combo.current(selected_index)
        self._settings_device_combo.grid(
            row=3,
            column=1,
            sticky="ew",
            padx=(0, _px(22)),
            pady=(_px(12), _px(16)),
        )

        hint_text = "“跟随系统”会跟随 Windows 当前默认输出设备。"
        if default_actual:
            hint_text += f"当前系统默认：{default_actual}"
        tk.Label(
            body,
            text=hint_text,
            font=HINT_FONT,
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
            wraplength=_px(540),
        ).pack(anchor="w", pady=(_px(9), 0))

        self._settings_error_label = tk.Label(
            body,
            textvariable=self._settings_error_var,
            font=(FONT_FAMILY, 9),
            bg=BG,
            fg=ERROR,
            anchor="w",
            justify="left",
            wraplength=_px(540),
        )
        self._settings_error_label.pack(anchor="w", pady=(_px(6), 0))

        buttons = tk.Frame(body, bg=BG)
        buttons.pack(fill="x", pady=(_px(10), 0))
        self._settings_save_button = RoundButton(
            buttons,
            text="保存设置",
            command=self._save_settings,
            width=_px(142),
            height=_px(44),
            background=BG,
            style="primary",
            font=(FONT_FAMILY, 10, "bold"),
        )
        self._settings_save_button.pack(side="right")
        self._settings_cancel_button = RoundButton(
            buttons,
            text="取消",
            command=self._cancel_settings,
            width=_px(94),
            height=_px(44),
            background=BG,
            style="outline",
            font=STOP_FONT,
        )
        self._settings_cancel_button.pack(side="right", padx=(0, _px(10)))

        dialog.update_idletasks()
        width = max(dialog.winfo_reqwidth(), _px(600))
        height = dialog.winfo_reqheight()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - width) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - height) // 2)
        dialog.geometry(f"{width}x{height}+{x}+{y}")
        dialog.deiconify()
        dialog.lift()
        # Keep this settings window modeless so the owner window stays usable
        # and can be closed directly while the settings are open.
        self._settings_appid_entry.focus_set()
        self._settings_appid_entry.selection_range(0, "end")

    def _toggle_settings_token(self) -> None:
        entry = self._settings_token_entry
        if entry.cget("show"):
            entry.configure(show="")
            self._settings_show_token_button.configure(text="隐藏")
        else:
            entry.configure(show="•")
            self._settings_show_token_button.configure(text="显示")
        entry.focus_set()
        entry.icursor("end")

    def _on_settings_escape(self, _event: tk.Event) -> str:
        self._cancel_settings()
        return "break"

    def _on_settings_return(self, _event: tk.Event) -> str:
        self._save_settings()
        return "break"

    def _cancel_settings(self) -> None:
        self._close_settings()

    def _close_settings(self) -> None:
        dialog = self._settings_dialog
        if dialog is None:
            return
        self._settings_dialog = None
        try:
            dialog.grab_release()
        except tk.TclError:
            pass
        try:
            dialog.destroy()
        except tk.TclError:
            pass
        self._restore_input_focus()

    def _save_settings(self) -> None:
        if self._settings_dialog is None:
            return
        current = self.settings
        app_id = self._settings_appid_var.get().strip()
        access_token = self._settings_token_var.get().strip()
        voice_id = self._settings_voice_var.get().strip()
        missing = []
        if not app_id:
            missing.append("APP ID")
        if not access_token:
            missing.append("Access Token")
        if not voice_id:
            missing.append("音色 ID")
        if missing:
            self._settings_error_var.set("请填写：" + "、".join(missing) + "。")
            return
        index = self._settings_device_combo.current()
        if index < 0 or index >= len(self._settings_device_values):
            self._settings_error_var.set("请选择一个输出音频通道。")
            return
        device_name = self._settings_device_values[index]

        try:
            write_config(
                app_id=app_id,
                access_token=access_token,
                voice_id=voice_id,
                resource_id=current.resource_id if current else DEFAULT_RESOURCE_ID,
                api_url=current.api_url if current else API_URL,
                sample_rate=current.sample_rate if current else DEFAULT_SAMPLE_RATE,
                device_name=device_name,
            )
            new_settings = load_settings()
        except Exception as exc:
            self._settings_error_var.set(f"保存失败：{exc}")
            return

        self.settings = new_settings
        self.config_error = None
        self._update_voice_label()
        self._load_device(show_feedback=False)
        logging.info(
            "Settings saved: voice=%s output=%s",
            new_settings.voice_id,
            device_name or "system default",
        )
        self._close_settings()
        if self.device is None:
            self._set_status(
                "device_missing",
                f"设置已保存，但未找到音频通道“{device_name}”。",
                dot_color=WARN,
            )
        else:
            self._set_status(
                "info",
                "设置已保存，立即生效。",
                dot_color=SUCCESS,
            )

    # ------------------------------------------------------------- Text input --

    def _on_text_scrolled(self, first: str, last: str) -> None:
        self.scrollbar.set(first, last)
        try:
            if float(first) <= 0.0 and float(last) >= 1.0:
                self.scrollbar.grid_remove()
            else:
                self.scrollbar.grid(
                    row=0,
                    column=1,
                    sticky="ns",
                    padx=(_px(3), _px(5)),
                    pady=_px(6),
                )
        except ValueError:
            pass

    def _update_count(self) -> None:
        count = len(self.text.get("1.0", "end-1c"))
        self.count_label.configure(
            text=f"{count:,} / {MAX_TEXT_CHARS:,} 字",
            fg=ERROR if count > MAX_TEXT_CHARS else SOFT_MUTED,
        )

    def _on_text_modified(self, _event: tk.Event) -> None:
        if not self.text.edit_modified():
            return
        self.text.edit_modified(False)
        self._update_count()
        if self.text.get("1.0", "end-1c"):
            self._clear_placeholder()
        if not self.busy:
            self.progress.clear()
            self.time_label.configure(text="")
            self._show_ready_status()

    def _clear_placeholder(self) -> None:
        self.placeholder_label.place_forget()

    def _show_placeholder(self) -> None:
        if self.text.get("1.0", "end-1c"):
            self._clear_placeholder()
            return
        self.placeholder_label.place(
            in_=self.text,
            x=0,
            y=0,
        )
        self.placeholder_label.lift()

    def _on_placeholder_click(self, _event: tk.Event) -> str:
        self.text.focus_set()
        self._clear_placeholder()
        return "break"

    def _on_text_focus_in(self, _event: tk.Event) -> None:
        self._clear_placeholder()

    def _on_text_focus_out(self, _event: tk.Event) -> None:
        if not self.busy and not self.text.get("1.0", "end-1c").strip():
            self._show_placeholder()

    def _get_text(self) -> str:
        return self.text.get("1.0", "end-1c")

    def _clear_text(self) -> None:
        self.text.delete("1.0", "end")
        self.text.configure(fg=TEXT)
        self._clear_placeholder()
        self._update_count()
        self.text.focus_set()
        if self.busy:
            # The next sentence can be composed (and cleared) while the
            # current one is still synthesizing/playing.  Keep its progress
            # and status untouched in that case.
            return
        self.progress.clear()
        self.time_label.configure(text="")
        self._show_ready_status()

    def _reset_voice_controls(self) -> None:
        self.speed_control.reset()
        self.pitch_control.reset()
        self.volume_control.reset()

    def _on_voice_controls_changed(self, _value: float | int | None = None) -> None:
        if self._closing:
            return
        if self._prefs_save_after is not None:
            try:
                self.root.after_cancel(self._prefs_save_after)
            except tk.TclError:
                pass
        self._prefs_save_after = self.root.after(200, self._save_preferences_now)

    def _save_preferences_now(self) -> None:
        self._prefs_save_after = None
        speed = round(float(self.speed_control.get()), 3)
        pitch = round(float(self.pitch_control.get()), 2)
        volume = round(float(self.volume_control.get()), 2)
        current = (speed, pitch, volume)
        if current == self._saved_preferences:
            return
        try:
            save_voice_preferences(speed, pitch, volume)
        except Exception as exc:
            logging.warning("Could not save voice preferences: %s", exc)
            return
        self._saved_preferences = current

    def _flush_preferences(self) -> None:
        if self._prefs_save_after is not None:
            try:
                self.root.after_cancel(self._prefs_save_after)
            except tk.TclError:
                pass
            self._prefs_save_after = None
        self._save_preferences_now()

    # ------------------------------------------------------------- Status UI --

    def _set_status(self, kind: str, text: str, *, dot_color: str) -> None:
        self.dot_canvas.delete("all")
        self.dot_canvas.create_oval(
            _px(2), _px(5), _px(10), _px(13), fill=dot_color, outline=""
        )
        self.message_label.configure(text=text, fg=TEXT if kind == "error" else MUTED)
        if kind == "error":
            self.message_label.configure(fg=ERROR)

    def _show_ready_status(self) -> None:
        if self.config_error:
            message = self.config_error
            if "配置缺少" in message:
                message += " 请点右上角“输入 / 输出设置”填写并保存。"
            self._set_status("config_error", message, dot_color=ERROR)
        elif self.device is None:
            preferred = self.settings.device_name if self.settings else DEFAULT_DEVICE
            self._set_status(
                "device_missing",
                f"未找到输出设备“{preferred}”，请确认声卡已连接。",
                dot_color=WARN,
            )
        else:
            self._set_status(
                "ready",
                "就绪 · 输入文字后点击“合成并播放”。",
                dot_color="#9FB0C0",
            )

    # --------------------------------------------------------------- Actions --

    def _on_text_return(self, event: tk.Event) -> Optional[str]:
        """Enter sends; Shift+Enter (including the numpad key) inserts a newline."""

        if event.state & 0x0001:  # Shift is held
            self._insert_newline()
            return "break"
        self._on_play()
        return "break"

    def _insert_newline(self) -> None:
        try:
            if self.text.tag_ranges("sel"):
                self.text.delete("sel.first", "sel.last")
            self.text.insert("insert", "\n")
            self.text.see("insert")
        except tk.TclError:
            pass

    def _on_escape(self, _event: tk.Event) -> str:
        if self._settings_dialog is not None:
            return "break"
        if self.busy:
            self._on_stop()
            return "break"
        return ""

    def _on_any_pointer_release(self, event: tk.Event) -> None:
        """Return keyboard focus to the input after touching any other control.

        Focus is restored in the same release event, not by polling, so there
        is no window in which typing goes to a slider or button.  Clicking the
        text box itself is left alone so selection and caret placement keep
        working normally.
        """

        if getattr(self, "_settings_dialog", None) is not None:
            return
        widget = getattr(event, "widget", None)
        if widget is self.text:
            return
        if widget is not None and hasattr(widget, "winfo_toplevel"):
            try:
                if widget.winfo_toplevel() is not self.root:
                    return
            except (KeyError, tk.TclError):
                return
        self._restore_input_focus()

    def _restore_input_focus(self) -> None:
        if self._closing:
            return
        try:
            if self.root.focus_get() is not self.text:
                self.text.focus_set()
        except (KeyError, tk.TclError):
            pass

    def _on_play(self) -> None:
        if self.busy:
            return
        text = self._get_text()
        if not text.strip():
            self._clear_placeholder()
            self.text.focus_set()
            self._set_status("warn", "先输入要朗读的文字。", dot_color=WARN)
            return
        if len(text) > MAX_TEXT_CHARS:
            self._set_status(
                "error",
                f"文字太长了，请控制在 {MAX_TEXT_CHARS:,} 字以内（当前 {len(text):,} 字）。",
                dot_color=ERROR,
            )
            self.text.focus_set()
            return
        if self.config_error or self.settings is None:
            self._set_status(
                "config_error", self.config_error or "配置不完整，请检查 config.json。", dot_color=ERROR
            )
            # No credentials: turn the attempt to synthesize into the place
            # where the user can enter them instead of a dead-end error.
            self._open_settings()
            return

        # Check the endpoint freshly before making a billable API request.
        self._load_device(show_feedback=False)
        if self.device is None:
            self._set_status(
                "device_missing",
                f"未找到输出设备“{self.settings.device_name}”，请确认声卡已连接。",
                dot_color=WARN,
            )
            return

        # The message is accepted at this point: clear the box immediately so
        # the next sentence can be typed while this one is synthesized/played.
        speed_percent = round(float(self.speed_control.get()), 3)
        pitch_semitones = round(float(self.pitch_control.get()), 2)
        volume_percent = int(round(float(self.volume_control.get())))
        _api_speed, fine_tempo = split_speed(speed_percent)
        _api_pitch, fine_pitch = split_pitch(pitch_semitones)
        needs_local_processing = (
            abs(fine_tempo - 1.0) > 1e-9 or abs(fine_pitch) > 1e-9
        )
        if needs_local_processing and find_ffmpeg() is None:
            self._set_status(
                "error",
                "精细语速/变调需要本机安装带 rubberband 滤镜的 ffmpeg；"
                "请安装后再试。",
                dot_color=ERROR,
            )
            return
        self._clear_text()
        self.job_id += 1
        job = self.job_id
        self.busy = True
        self.stop_event = threading.Event()
        self.play_button.set_enabled(False)
        self.stop_button.set_enabled(True)
        self.time_label.configure(text="")
        self.progress.start_indeterminate()
        self._set_status("synthesizing", "正在合成语音……", dot_color=ACCENT)
        logging.info(
            "Job %s: synthesizing %d characters (speed=%s, pitch=%s, volume=%d%%)",
            job,
            len(text),
            format_speed_multiplier(speed_percent),
            format_pitch_semitones(pitch_semitones),
            volume_percent,
        )

        worker = threading.Thread(
            target=self._run_job,
            args=(
                job,
                text,
                self.settings,
                self.device,
                self.stop_event,
                speed_percent,
                pitch_semitones,
                volume_percent,
            ),
            name=f"tts-job-{job}",
            daemon=True,
        )
        worker.start()

    def _on_stop(self) -> None:
        if not self.busy or self.stop_event is None:
            return
        self.stop_event.set()
        self.stop_button.set_enabled(False)
        self._set_status("stopping", "正在停止……", dot_color=SOFT_MUTED)

    def _run_job(
        self,
        job: int,
        text: str,
        settings: TTSSettings,
        device: AudioDevice,
        stop_event: threading.Event,
        speed_percent: float,
        pitch_semitones: float,
        volume_percent: float,
    ) -> None:
        try:
            api_speech_rate, fine_tempo = split_speed(speed_percent)
            api_pitch, fine_pitch = split_pitch(pitch_semitones)
            result = _synthesize_cancellable(
                text, settings,
                speech_rate=api_speech_rate,
                pitch=api_pitch,
                cancel_event=stop_event,
            )
            if stop_event.is_set():
                self.events.put(("cancelled", job))
                return
            if abs(fine_tempo - 1.0) > 1e-9 or abs(fine_pitch) > 1e-9:
                logging.info(
                    "Job %s: local fine adjustment (tempo x%.6f, pitch %+.2f semitones; "
                    "API speech_rate=%+d, pitch=%+d)",
                    job,
                    fine_tempo,
                    fine_pitch,
                    api_speech_rate,
                    api_pitch,
                )
                tuned_pcm = apply_fine_processing(
                    result.pcm,
                    result.sample_rate,
                    tempo=fine_tempo,
                    pitch_semitones=fine_pitch,
                    cancel_event=stop_event,
                )
                result = replace(result, pcm=tuned_pcm)
                if stop_event.is_set():
                    self.events.put(("cancelled", job))
                    return
            self.events.put(("audio_ready", job, result))

            def report(elapsed: float) -> None:
                self.events.put(("progress", job, elapsed))

            logging.info(
                "Job %s: playing %.2fs on [%d] %s at %d%% volume",
                job,
                result.duration_seconds,
                device.index,
                device.name,
                volume_percent,
            )
            played = play_pcm(
                result.pcm,
                result.sample_rate,
                device,
                stop_event=stop_event,
                on_progress=report,
                volume_percent=volume_percent,
            )
            if played.stopped:
                logging.info("Job %s: stopped after %.2fs", job, played.played_seconds)
            else:
                logging.info("Job %s: completed playback (%.2fs)", job, played.played_seconds)
            self.events.put(("finished", job, played, result))
        except SynthesisCancelled:
            self.events.put(("cancelled", job))
        except (TTSError, AudioOutputError, FinePitchError) as exc:
            logging.warning("Job %s failed: %s", job, exc)
            self.events.put(("failed", job, str(exc)))
        except Exception as exc:  # unexpected: keep the UI responsive and log details
            logging.exception("Job %s crashed", job)
            self.events.put(("failed", job, f"发生意外错误：{type(exc).__name__}: {exc}"))

    # --------------------------------------------------------- Event pump ----

    def _poll_events(self) -> None:
        if self._closing:
            return
        try:
            while True:
                event = self.events.get_nowait()
                if len(event) >= 2 and event[1] != self.job_id:
                    continue
                self._handle_event(event)
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(self.POLL_MS, self._poll_events)

    def _handle_event(self, event: tuple) -> None:
        kind = event[0]
        if kind == "audio_ready":
            result: SynthesisResult = event[2]
            self._current_duration_result = result
            total = format_clock(result.duration_seconds, round_up=True)
            self.progress.set_progress(0.0)
            self.time_label.configure(text=f"0:00 / {total}")
            target = self.device.name if self.device else DEFAULT_DEVICE
            if self.device is not None and self.device.index == WAVE_MAPPER:
                actual = get_system_default_name()
                if actual:
                    target = f"跟随系统（{actual}）"
            self._set_status(
                "playing",
                f"正在通过 {target} 播放……",
                dot_color=ACCENT,
            )
        elif kind == "progress":
            elapsed = float(event[2])
            result = self._current_duration_result
            duration = result.duration_seconds if result else 0.0
            if duration > 0:
                self.progress.set_progress(elapsed / duration)
                self.time_label.configure(
                    text=f"{format_clock(elapsed)} / {format_clock(duration, round_up=True)}"
                )
        elif kind == "finished":
            played: PlaybackResult = event[2]
            result = event[3]
            self._current_duration_result = result
            total = format_clock(result.duration_seconds, round_up=True)
            self._finish_busy()
            if played.stopped:
                self.progress.clear()
                self.time_label.configure(text="")
                self._set_status("stopped", "已停止。", dot_color=SOFT_MUTED)
            else:
                self.progress.set_progress(1.0)
                self.time_label.configure(text=f"{total} / {total}")
                if self.device is not None and self.device.index == WAVE_MAPPER:
                    done_message = "播放完成 · 已通过系统默认输出播放。"
                elif self.device is not None:
                    done_message = (
                        f"播放完成 · 已通过 {short_device_name(self.device.name)} 输出。"
                    )
                else:
                    done_message = "播放完成。"
                self._set_status(
                    "done",
                    done_message,
                    dot_color=SUCCESS,
                )
        elif kind == "cancelled":
            self._finish_busy()
            self.progress.clear()
            self.time_label.configure(text="")
            self._set_status("stopped", "已停止。", dot_color=SOFT_MUTED)
        elif kind == "failed":
            self._finish_busy()
            self.progress.clear()
            self.time_label.configure(text="")
            self._set_status("error", str(event[2]), dot_color=ERROR)

    def _finish_busy(self) -> None:
        self.busy = False
        self.stop_event = None
        self.play_button.set_enabled(True)
        self.stop_button.set_enabled(False)

    # --------------------------------------------------------------- Closing --

    def _on_close(self) -> None:
        self._flush_preferences()
        self._closing = True
        if self.stop_event is not None:
            self.stop_event.set()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _set_ui_scale(root: tk.Tk) -> None:
    """Scale hand-positioned pixel dimensions for the current display DPI."""

    global _UI_SCALE
    try:
        dpi = float(root.winfo_fpixels("1i"))
        _UI_SCALE = max(1.0, min(3.0, dpi / 96.0))
    except (tk.TclError, ValueError):
        _UI_SCALE = 1.0


def _centre_window(root: tk.Tk, width: int, height: int) -> None:
    try:
        root.update_idletasks()
        screen_width = root.winfo_screenwidth()
        screen_height = root.winfo_screenheight()
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2 - _px(18))
        root.geometry(f"{width}x{height}+{x}+{y}")
    except tk.TclError:
        pass


def main() -> int:
    _enable_dpi_awareness()
    configure_logging()
    root = tk.Tk()
    _set_ui_scale(root)

    def report_callback_exception(exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        logging.exception("Tk callback error", exc_info=(exc_type, exc, tb))

    root.report_callback_exception = report_callback_exception
    app = TTSPlayerApp(root)
    _centre_window(root, _px(900), _px(700))

    def bring_to_front() -> None:
        try:
            root.deiconify()
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
            app.text.focus_set()
            root.after(250, lambda: root.attributes("-topmost", False))
        except tk.TclError:
            pass

    root.after(120, bring_to_front)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
