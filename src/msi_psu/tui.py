"""Terminal user interface (curses, standard library) in the spirit of nvtop, for one power supply.

`render()` is a pure function (unit-testable without a terminal); `run()` drives curses.
"""
from __future__ import annotations

import curses
import locale
import time
from typing import List, Optional, Sequence

from . import protocol as P

MIN_COLS, MIN_ROWS = 80, 20
GRAPH_WINDOWS = (60, 300, 900)  # seconds
HELP = "q quit  +/− zoom graph  r refresh  ? help"
HELP_ASCII = "q quit  +/- zoom graph  r refresh  ? help"


def bar(fraction: Optional[float], width: int, ascii_mode: bool = False) -> str:
    """Horizontal gauge filled from the left in proportion to `fraction` (clamped to 0..1)."""
    fraction = 0.0 if fraction is None else max(0.0, min(1.0, fraction))
    full, empty = ("#", ".") if ascii_mode else ("█", "░")
    n = int(round(fraction * width))
    return full * n + empty * (width - n)


def area(levels: Sequence[Optional[float]], height: int, ascii_mode: bool = False) -> List[str]:
    """Vertical area chart; `levels` holds one fraction (0..1, or None) per column."""
    fill = "#" if ascii_mode else "█"
    quantized = [None if lv is None else int(lv * (height - 1) + 0.5) for lv in levels]
    rows = []
    for row in range(height):
        needed = height - 1 - row
        rows.append("".join(fill if q is not None and q >= needed else " " for q in quantized))
    return rows


def fmt(value, spec: str = ".1f", unit: str = "", none: str = "n/a") -> str:
    if value is None:
        return none
    try:
        return f"{value:{spec}}{unit}"
    except (ValueError, TypeError):
        return str(value)


def _box(title: str, lines: List[str], width: int, ascii_mode: bool, height: Optional[int] = None) -> List[str]:
    """Box of exactly `width` columns; inner lines padded to `height` lines (box frame included) when given."""
    width = max(width, len(title) + 6)
    inner = width - 4
    tl, h, tr = ("+", "-", "+") if ascii_mode else ("┌", "─", "┐")
    bl, br = ("+", "+") if ascii_mode else ("└", "┘")
    side = "|" if ascii_mode else "│"
    lines = list(lines[:max(1, (height or len(lines) + 2) - 2)])
    if height:
        lines += [""] * (height - 2 - len(lines))
    out = [f"{tl}{h} {title} {h * max(0, inner - len(title) - 1)}{tr}"]
    out += [f"{side} {ln[:inner].ljust(inner)} {side}" for ln in lines]
    out.append(f"{bl}{h * (inner + 2)}{br}")
    return out


def _hcat(left: List[str], right: List[str], total_w: int) -> List[str]:
    """Side by side; boxes of the same height line up, shorter ones keep their own height."""
    height = max(len(left), len(right))
    left = left + [""] * (height - len(left))
    right = right + [""] * (height - len(right))
    return [(a + " " + b)[:total_w].ljust(total_w) for a, b in zip(left, right)]


RAIL_LABEL = {"12v": "12V", "5v": "5V", "3v3": "3.3V"}


def _power_series(history: Sequence[dict], graph_seconds: int, columns: int) -> tuple:
    """Buckets the history into `columns` points (max per bucket), newest on the right."""
    series: List[Optional[float]] = [None] * columns
    for point in history:
        watts = point.get("watts")
        if watts is None:
            continue
        age = max(graph_seconds - point.get("t", 0), 0.0)
        idx = int((1 - age / max(graph_seconds, 1)) * (columns - 1))
        idx = min(max(idx, 0), columns - 1)
        series[idx] = watts if series[idx] is None else max(series[idx], watts)
    values = [v for v in series if v is not None]
    lo = min(values) if values else 0.0
    hi = max(max(values) if values else 1.0, lo + 1.0)
    levels = [None if v is None else (v - lo) / (hi - lo) for v in series]
    return lo, hi, levels


def _rail_lines(s: dict, ascii_mode: bool) -> List[str]:
    rails = s.get("rails", {})
    lines = []
    for name in ("12v", "5v", "3v3"):
        rail = rails.get(name)
        if rail is not None:
            volts = fmt(rail.get("volts"), "6.3f", " V")
            power = f"{rail['volts'] * rail['amps']:6.1f} W" if rail.get("volts") is not None else ""
            lines.append(f"{RAIL_LABEL[name]:<5} {volts} {fmt(rail['amps'], '7.3f', ' A')} {power}")
    for i in range(1, 6):
        rail = rails.get(f"12v{i}")
        if rail is not None:
            lines.append(f"12V{i}  {bar(rail['amps'] / 40.0, 14, ascii_mode)} {fmt(rail['amps'], '6.2f', ' A')}")
    if s.get("pins_12v2x6"):
        lines.append("12V-2x6 " + " ".join(f"{a:.1f}" for a in s["pins_12v2x6"]))
    return lines or ["waiting for the first sample"]


def render(sample: Optional[dict], history: Sequence[dict], info: Optional[dict], width: int, height: int,
           ascii_mode: bool = False, source: str = "daemon", graph_seconds: int = 60,
           message: str = "") -> List[str]:
    """One frame as a list of exactly `height` lines of exactly `width` columns."""
    s = sample or {}
    w = max(width, MIN_COLS)
    sep = "|" if ascii_mode else "·"
    deg = "" if ascii_mode else "°"
    title = s.get("model") or (info or {}).get("model") or "power supply"
    header = f" MSI {title}"
    if info:
        header += f"  {sep}  firmware {info.get('revision', '?')}  {sep}  S/N {info.get('serial', '?')}"
    header += f"  {sep}  {source} source  {sep}  {time.strftime('%H:%M:%S')}"
    window = f"{graph_seconds // 60} min" if graph_seconds < 3600 else f"{graph_seconds // 3600} h"
    tail = f" last {window} "
    header = (header + " " * w)[: max(1, w - len(tail))] + tail

    left_w = max(30, (w - 3) // 2)
    right_w = w - left_w - 3
    inner = left_w - 4
    nominal = s.get("nominal_watts") or (info or {}).get("nominal_watts") or 1300
    watts = s.get("watts_out")
    frac = (watts or 0) / nominal
    power_lines = [
        f"{fmt(watts, '6.1f', ' W', '   n/a')} / {nominal} W",
        f"{bar(frac, inner - 9, ascii_mode)} {frac * 100:5.1f}%",
        f"input  {fmt(P.estimate_input_watts(watts, s.get('efficiency_percent')), '6.1f', ' W')} (estimated)",
        f"efficiency {fmt(s.get('efficiency_percent'), '5.2f', ' %')}",
        f"mains {fmt(s.get('vin_v'), '6.1f', ' V')}",
    ]
    power_box = _box("OUTPUT POWER", power_lines, left_w, ascii_mode)

    chart_w = right_w - 10
    lo, hi, levels = _power_series(history, graph_seconds, max(10, chart_w))
    chart = area(levels, 5, ascii_mode)
    lo_label, hi_label = f"{lo:6.0f}", f"{hi:6.0f}"
    graph_lines = [
        f"{lo_label} W  {chart[4][:chart_w].ljust(chart_w)}",
        f"{'':>8}{chart[3][:chart_w].ljust(chart_w)}",
        f"{'':>8}{chart[2][:chart_w].ljust(chart_w)}",
        f"{'':>8}{chart[1][:chart_w].ljust(chart_w)}",
        f"{hi_label} W  {chart[0][:chart_w].ljust(chart_w)}",
    ]
    graph_box = _box(f"OUTPUT POWER ({window})", graph_lines, right_w, ascii_mode)

    rails_all = _rail_lines(s, ascii_mode)
    temp_box_lines = [fmt(s.get("temperature_c"), "5.1f", f" {deg}C")]
    fan_lines = [f"{fmt(s.get('fan_rpm'), '5d', ' RPM')}  {s.get('fan_mode_name', '?')}",
                 f"duty {fmt(s.get('fan_duty_percent'), '3d', ' %')}"]
    bottom_rows = max(3, height - 1 - len(power_box) - 2)
    rails_w = w - 30 - 34 - 4
    if rails_w >= 44:  # one row: temperature | fan | rails, every box as high as the row
        height_row = min(bottom_rows, len(rails_all) + 2)
        bottom = _hcat(_box("TEMPERATURE", temp_box_lines, 30, ascii_mode, height_row),
                       _hcat(_box("FAN", fan_lines, 34, ascii_mode, height_row),
                             _box("RAILS", rails_all, rails_w, ascii_mode, height_row), w - 30), w)
    else:  # narrow terminal: temperature | fan on one row, rails on the next
        top_h = 3
        rails_h = max(3, bottom_rows - top_h)
        bottom = _hcat(_box("TEMPERATURE", temp_box_lines, 30, ascii_mode, top_h),
                       _box("FAN", fan_lines, 34, ascii_mode, top_h), w)
        bottom += _box("RAILS", rails_all, w, ascii_mode, rails_h)

    alerts = s.get("alerts_active") or []
    monitored = len(P.alert_names(s.get("layout", "P")))
    alert_line = f" ALERTS: {'none active' if not alerts else 'ACTIVE -> ' + ', '.join(alerts)} ({monitored} monitored)"
    help_text = HELP_ASCII if ascii_mode else HELP
    status_line = f" uptime {P.format_duration(s.get('uptime_s'))}  {sep}  {message or help_text}"
    frame = [header] + _hcat(power_box, graph_box, w) + bottom + [alert_line, status_line]
    while len(frame) < height:
        frame.append("")
    return [ln[:w].ljust(w) for ln in frame[:height]]


def run(source, refresh: float = 0.5, ascii_mode: bool = False) -> int:
    """Run the TUI until the user presses q. `source` follows the `client.Source` interface."""
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    return curses.wrapper(_main, source, refresh, ascii_mode)


def _main(stdscr, source, refresh: float, ascii_mode: bool) -> int:
    curses.curs_set(0)
    stdscr.nodelay(True)
    stdscr.keypad(True)
    graph_idx = 0
    sample: Optional[dict] = None
    history: list = []
    info: Optional[dict] = None
    message = ""
    last_fetch = 0.0
    while True:
        if time.time() - last_fetch >= refresh:
            last_fetch = time.time()
            try:
                sample = source.status()
                history = source.history(GRAPH_WINDOWS[graph_idx])
                if info is None:
                    try:
                        info = source.info()
                    except Exception:  # noqa: BLE001 - identity is cosmetic
                        info = None
                message = ""
            except Exception as e:  # noqa: BLE001 - keep the UI alive on transient errors
                message = f"{type(e).__name__}: {e}"
        h, w = stdscr.getmaxyx()
        try:
            stdscr.erase()
            if w < MIN_COLS or h < MIN_ROWS:
                stdscr.addstr(0, 0, f"terminal too small: {MIN_COLS}x{MIN_ROWS} needed, {w}x{h} available")
            else:
                for y, line in enumerate(render(sample, history, info, w, h, ascii_mode, source.kind,
                                                GRAPH_WINDOWS[graph_idx], message)):
                    stdscr.addstr(y, 0, line)
            stdscr.refresh()
        except curses.error:
            pass
        key = stdscr.getch()
        if key in (ord("q"), ord("Q"), 27):
            return 0
        if key in (ord("+"), ord("="), curses.KEY_RIGHT):
            graph_idx = (graph_idx + 1) % len(GRAPH_WINDOWS)
        elif key in (ord("-"), ord("_"), curses.KEY_LEFT):
            graph_idx = (graph_idx - 1) % len(GRAPH_WINDOWS)
        elif key == curses.KEY_RESIZE:
            last_fetch = 0.0
        time.sleep(0.05)
