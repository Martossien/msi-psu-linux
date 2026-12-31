"""Protocol layer for MSI power supplies with a USB-HID monitoring interface.

Pure functions and constants only: no I/O. Everything here is derived from the HID report
descriptor and from real frames captured on a MEG Ai1300P PCIE5 (VID 0x0DB0, PID 0x56D4,
firmware 1.1). See docs/PROTOCOL.md for the full description and the credits.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

VID_MSI = 0x0DB0
REPORT_LEN = 64
NAK = 0xFE

# Opcodes (first byte of a request, echoed in the first byte of the reply).
OP_HANDSHAKE = 0xFA
OP_READ = 0x51
OP_WRITE = 0x50

# Registers (second byte of a request, echoed in the second byte of the reply).
REG = {
    "VENDOR": 0x10, "MODEL": 0x11, "REVISION": 0x12, "SERIAL": 0x13,
    "VIN": 0x20, "V12_RAILS": 0x22, "I12_RAILS": 0x23, "V12": 0x24, "I12": 0x25,
    "V5": 0x26, "I5": 0x27, "V33": 0x28, "I33": 0x29,
    "WATTS": 0x2A, "EFFICIENCY": 0x2B, "TEMP": 0x30,
    "FAN_RPM": 0x40, "FAN_MODE": 0x41, "FAN_DUTY": 0x42, "ZERO_FAN": 0x43,
    "MULTIRAIL": 0xC0, "BUZZER": 0xC4,
    "UPTIME": 0xD0, "UPTIME_TOTAL": 0xD1,
    "READ_ALL": 0xE0, "ALERTS": 0xE1, "SAVE": 0xF1,
}

FAN_SILENT = 1     # auto curve, fan stopped at low load
FAN_CUSTOM = 3     # fixed duty cycle
FAN_MODE_NAMES = {0: "unknown", 1: "silent", 2: "balanced", 3: "custom"}

MULTIRAIL_ON = 2
MULTIRAIL_OFF = 1

# Alert names in the order of the ALERT_NAMES table used by the "P" layout.
ALERT_NAMES_P = [
    "OVP_12V", "OVP_5V", "OVP_3_3V", "UVP_12V", "UVP_5V", "UVP_3_3V",
    "OCP_12V", "OCP_5V", "OCP_3_3V", "OCP_12V1", "OCP_12V2", "OCP_12V3",
    "OCP_12V4", "OCP_12V5", "OPP", "OTP", "Fan", "AC",
]
# Vendor alert table (30 entries): 0-17 as above, 18-29 the per-pin 12V-2x6 over-current alerts.
_ALERT_TABLE = ALERT_NAMES_P + [f"OCP_12V2x6_{c}_{p}" for c in (1, 2) for p in range(1, 7)]
# Indices of the vendor table carried by the 0xE1 reply, per layout (one byte per index).
ALERT_INDEX = {
    "P": list(range(18)),
    "T": [0, 1, 2, 3, 4, 5, 6, 7, 8, 14, 15, 16, 17],
    "TS": [6, 7, 8] + list(range(18, 30)) + [14, 15, 16],
}


def alert_names(layout: str) -> list:
    """Alerts monitored by a layout, in the byte order of the 0xE1 reply."""
    return [_ALERT_TABLE[i] for i in ALERT_INDEX[layout]]


@dataclass(frozen=True)
class ModelInfo:
    pid: int
    name: str
    layout: str      # "P": Ai1000P/Ai1300P, "T": Ai1600T, "TS": Ai1300TS/Ai1600TS
    watts: int       # nominal output power
    validated: bool  # layout verified on real hardware by this project


MODELS = {
    0x56D4: ModelInfo(0x56D4, "MEG Ai1300P PCIE5", "P", 1300, True),
    0xE749: ModelInfo(0xE749, "MEG Ai1000P PCIE5", "P", 1000, False),
    0xC9EB: ModelInfo(0xC9EB, "MEG Ai1600T", "T", 1600, False),
    0xAA6F: ModelInfo(0xAA6F, "MPG Ai1300TS PCIE5", "TS", 1300, False),
    0x808C: ModelInfo(0x808C, "MPG Ai1600TS PCIE5", "TS", 1600, False),
}


class ProtocolError(Exception):
    """Malformed or rejected frame."""


class NakError(ProtocolError):
    """The power supply rejected a command (0xFE)."""


class NoReplyError(ProtocolError):
    """No reply from the power supply."""


# --------------------------------------------------------------------------- decoding

def linear11(raw: int, signed: bool = True) -> float:
    """Decode a PMBus LINEAR11 word: 11-bit mantissa (signed by default) * 2**(5-bit signed exponent)."""
    exp = (raw >> 11) & 0x1F
    if exp >= 16:
        exp -= 32
    mant = raw & 0x7FF
    if signed and mant >= 1024:
        mant -= 2048
    return mant * (2.0 ** exp)


def _u16(data: bytes, off: int) -> int:
    return data[off] | (data[off + 1] << 8)


def data_of(frame: bytes, opcode: int, reg: int) -> bytes:
    """Validate the echo of a reply and return the payload that follows it."""
    for k in (0, 1):  # tolerate a report-id prefix added by the HID layer
        if len(frame) > k + 1 and frame[k] == opcode:
            if frame[k + 1] == reg:
                return frame[k + 2:]
            if frame[k + 1] == NAK:
                raise NakError(f"command {opcode:02X} {reg:02X} rejected by the power supply (0xFE)")
    raise ProtocolError("unexpected reply: " + frame[:8].hex(" "))


def parse_ascii(frame: bytes) -> str:
    return data_of(frame, frame[0], frame[1]).split(b"\x00", 1)[0].decode("ascii", "replace").strip()


def parse_u32(frame: bytes) -> int:
    return struct.unpack_from("<I", data_of(frame, OP_READ, frame[1]))[0]


def parse_scalar(frame: bytes, signed: bool = True) -> float:
    return linear11(_u16(data_of(frame, OP_READ, frame[1]), 0), signed)


# --------------------------------------------------------------------------- 0xE0 "read all"

def _pair(data: bytes, off: int) -> tuple:
    return linear11(_u16(data, off)), linear11(_u16(data, off + 2))


def parse_read_all(frame: bytes, layout: str) -> dict:
    """Parse a reply to 51 E0 for one of the three known layouts.

    P  (Ai1000P / Ai1300P): 20 LINEAR11 words: 12V1..12V5 (V,I), 12V (V,I), 5V (V,I),
       3.3V (V,I), watts, efficiency, temperature, fan RPM.
    T  (Ai1600T): 10 words: 12V, 5V, 3.3V (V,I each), watts, efficiency, temperature, fan.
    TS (Ai1300TS / Ai1600TS): currents only (12V, 5V, 3.3V, then twelve 12V-2x6 pin currents),
       watts, efficiency, uint16 temperature, fan.
    """
    data = data_of(frame, OP_READ, REG["READ_ALL"])
    out: dict = {"rails": {}, "pins_12v2x6": []}

    if layout == "TS":
        if len(data) < 38:
            raise ProtocolError("51 E0 reply too short")
        # data offsets (reply byte minus the 2-byte echo): currents 0-5, twelve pin currents 6-29,
        # watts 30, efficiency 32, uint16 temperature 34, fan 36.
        out["rails"]["12v"] = {"volts": None, "amps": linear11(_u16(data, 0))}
        out["rails"]["5v"] = {"volts": None, "amps": linear11(_u16(data, 2))}
        out["rails"]["3v3"] = {"volts": None, "amps": linear11(_u16(data, 4))}
        out["pins_12v2x6"] = [linear11(_u16(data, 6 + 2 * i)) for i in range(12)]
        out["watts_out"] = linear11(_u16(data, 30))
        out["efficiency_percent"] = linear11(_u16(data, 32))
        out["temperature_c"] = float(_u16(data, 34))
        out["fan_rpm"] = round(linear11(_u16(data, 36), signed=False))
        return out

    need = 40 if layout == "P" else 20
    if len(data) < need:
        raise ProtocolError("51 E0 reply too short")

    if layout == "P":
        for i in range(1, 6):
            out["rails"][f"12v{i}"] = dict(zip(("volts", "amps"), _pair(data, 4 * (i - 1))))
    out["rails"]["12v"] = dict(zip(("volts", "amps"), _pair(data, 20 if layout == "P" else 0)))
    out["rails"]["5v"] = dict(zip(("volts", "amps"), _pair(data, 24 if layout == "P" else 4)))
    out["rails"]["3v3"] = dict(zip(("volts", "amps"), _pair(data, 28 if layout == "P" else 8)))
    base = 32 if layout == "P" else 12
    out["watts_out"] = linear11(_u16(data, base))
    out["efficiency_percent"] = linear11(_u16(data, base + 2))
    out["temperature_c"] = linear11(_u16(data, base + 4))
    # A stopped fan answers 0x0800, which is 0 RPM as LINEAR11 (not 2048 as a plain integer).
    out["fan_rpm"] = round(linear11(_u16(data, base + 6), signed=False))
    return out


# --------------------------------------------------------------------------- 0xE1 alerts

def parse_alerts(frame: bytes, layout: str) -> list:
    """Names of the alerts currently active."""
    data = data_of(frame, OP_READ, REG["ALERTS"])
    names = alert_names(layout)
    return [name for i, name in enumerate(names) if i < len(data) and data[i] != 0]


# --------------------------------------------------------------------------- formatting helpers

def format_duration(seconds: Optional[int]) -> str:
    if seconds is None:
        return "n/a"
    d, rem = divmod(int(seconds), 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return f"{d}d {h:02d}:{m:02d}:{s:02d}"


def estimate_input_watts(watts_out: Optional[float], efficiency_percent: Optional[float]) -> Optional[float]:
    if not watts_out or not efficiency_percent or efficiency_percent <= 0:
        return None
    return round(watts_out / (efficiency_percent / 100.0), 1)


def to_prometheus(sample: dict, stats: Optional[dict] = None, extra: Optional[dict] = None) -> str:
    """Prometheus text exposition (0.0.4) for one sample.

    `stats` optionally carries windowed aggregates: {"1m": {"avg": .., "max": ..}, "5m": {...}}.
    """
    lines = [
        "# HELP msi_psu_up 1 when the last poll succeeded.",
        "# TYPE msi_psu_up gauge",
        "# HELP msi_psu_watts_out Output power of the power supply in watts.",
        "# TYPE msi_psu_watts_out gauge",
        "# HELP msi_psu_watts_in_est Estimated input power (output / efficiency) in watts.",
        "# TYPE msi_psu_watts_in_est gauge",
        "# HELP msi_psu_efficiency_percent Efficiency reported by the power supply.",
        "# TYPE msi_psu_efficiency_percent gauge",
        "# HELP msi_psu_temperature_celsius Internal temperature.",
        "# TYPE msi_psu_temperature_celsius gauge",
        "# HELP msi_psu_fan_rpm Fan speed in revolutions per minute.",
        "# TYPE msi_psu_fan_rpm gauge",
        "# HELP msi_psu_rail_voltage_volts Rail voltage.",
        "# TYPE msi_psu_rail_voltage_volts gauge",
        "# HELP msi_psu_rail_current_amps Rail current.",
        "# TYPE msi_psu_rail_current_amps gauge",
        "# HELP msi_psu_alert_active Protection alert currently active (1) or not (0).",
        "# TYPE msi_psu_alert_active gauge",
    ]

    def g(name: str, value, labels: Optional[dict] = None) -> None:
        tag = "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}" if labels else ""
        lines.append(f"{name}{tag} {value}")

    up = 1 if sample else 0
    g("msi_psu_up", up)
    if sample:
        rails = sample.get("rails", {})
        g("msi_psu_watts_out", f"{sample['watts_out']:.1f}" if sample.get("watts_out") is not None else "NaN")
        g("msi_psu_watts_in_est", sample.get("watts_in_est") if sample.get("watts_in_est") is not None else "NaN")
        eff = sample.get("efficiency_percent")
        temp = sample.get("temperature_c")
        g("msi_psu_efficiency_percent", f"{eff:.2f}" if eff is not None else "NaN")
        g("msi_psu_temperature_celsius", f"{temp:.1f}" if temp is not None else "NaN")
        g("msi_psu_fan_rpm", sample.get("fan_rpm", "NaN"))
        g("msi_psu_fan_duty_percent", sample.get("fan_duty_percent", "NaN"))
        g("msi_psu_fan_mode", sample.get("fan_mode", "NaN"))
        g("msi_psu_input_voltage_volts", f"{sample['vin_v']:.1f}" if sample.get("vin_v") is not None else "NaN")
        g("msi_psu_uptime_seconds", sample.get("uptime_s", "NaN"))
        g("msi_psu_uptime_total_seconds", sample.get("uptime_total_s", "NaN"))
        g("msi_psu_nominal_watts", sample.get("nominal_watts", "NaN"))
        g("msi_psu_multirail", -1 if sample.get("multirail") is None else int(sample["multirail"]))
        for name, rail in rails.items():
            if rail.get("volts") is not None:
                g("msi_psu_rail_voltage_volts", f"{rail['volts']:.4f}", {"rail": name})
            g("msi_psu_rail_current_amps", f"{rail['amps']:.4f}", {"rail": name})
        for i, amps in enumerate(sample.get("pins_12v2x6", [])):
            g("msi_psu_12v2x6_pin_current_amps", f"{amps:.3f}", {"connector": 1 + i // 6, "pin": 1 + i % 6})
        for name in alert_names(sample.get("layout", "P")):
            g("msi_psu_alert_active", 1 if name in sample.get("alerts_active", []) else 0, {"alert": name})
    if stats:
        for window, agg in stats.items():
            g("msi_psu_watts_out_avg", f"{agg['avg']:.1f}", {"window": window})
            g("msi_psu_watts_out_max", f"{agg['max']:.1f}", {"window": window})
            g("msi_psu_temperature_celsius_max", f"{agg['tmax']:.1f}", {"window": window})
    if extra:
        for name, value in extra.items():
            g(name, value)
    return "\n".join(lines) + "\n"
