"""HID transport and high-level access to one MSI power supply (Linux, /dev/hidrawN)."""
from __future__ import annotations

import glob
import os
import select
import struct
import sys
import time
from typing import Optional

from . import protocol as P


class DeviceError(Exception):
    """The power supply cannot be found or opened."""


class DeviceNotFound(DeviceError):
    pass


class PermissionDenied(DeviceError):
    pass


def _uevent_hid_id(hidraw_dir: str) -> Optional[tuple]:
    try:
        with open(os.path.join(hidraw_dir, "device", "uevent")) as f:
            for line in f:
                if line.startswith("HID_ID="):
                    parts = line.strip().split("=", 1)[1].split(":")
                    if len(parts) == 3:
                        return int(parts[1], 16), int(parts[2], 16)
    except OSError:
        pass
    return None


def list_devices() -> list:
    """Every hidraw node whose VID/PID matches a supported MSI power supply: [(path, pid, name)]."""
    found = []
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        ids = _uevent_hid_id(path)
        if ids and ids[0] == P.VID_MSI and ids[1] in P.MODELS:
            found.append(("/dev/" + os.path.basename(path), ids[1], P.MODELS[ids[1]].name))
    return found


def find_device(pid: Optional[int] = None) -> Optional[str]:
    """Path of the first supported power supply found (the hidraw number may change between boots)."""
    for path, dev_pid, _ in list_devices():
        if pid is None or dev_pid == pid:
            return path
    return None


def pid_of(device_path: str) -> Optional[int]:
    name = os.path.basename(device_path)
    ids = _uevent_hid_id(os.path.join("/sys/class/hidraw", name))
    return ids[1] if ids else None


class MsiPsu:
    """Session with one power supply. Use as a context manager; `open()` performs the handshake.

    Transport (HID report descriptor of 28 bytes, no report ID):
      request  : 64 bytes on the wire  [opcode][register][params...] zero padded
      reply    : 64 bytes on the wire  [echo opcode][echo register][data...]; 0xFE in byte 1 = rejected
      Linux    : write() takes a leading zero report-id byte (65 bytes written, 64 sent)
    """

    def __init__(self, device: Optional[str] = None, allow_write: bool = False,
                 timeout: float = 2.0, retries: int = 3, verbose: bool = False):
        self.device_path = device
        self.allow_write = allow_write
        self.timeout = timeout
        self.retries = retries
        self.verbose = verbose
        self.fd: Optional[int] = None
        self.pid: Optional[int] = None

    # -- lifecycle ---------------------------------------------------------------------
    def open(self) -> "MsiPsu":
        if self.device_path is None:
            self.device_path = find_device()
        if not self.device_path or not os.path.exists(self.device_path):
            raise DeviceNotFound("no supported MSI power supply found (0db0:56d4, 0db0:e749, "
                                 "0db0:c9eb, 0db0:aa6f, 0db0:808c)")
        self.pid = pid_of(self.device_path)
        if self.pid not in P.MODELS:
            raise DeviceNotFound(f"{self.device_path}: unsupported product ID {self.pid:04X}")
        try:
            self.fd = os.open(self.device_path, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError:
            raise PermissionDenied(f"permission denied on {self.device_path} (run as root or install the udev rule)")
        self.model = self._handshake()
        return self

    def _handshake(self) -> str:
        """FA 51: mandatory at the start of every session; the reply carries the model name."""
        return P.parse_ascii(self.transact(P.OP_HANDSHAKE, P.OP_READ, timeout=2.0))

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def __enter__(self) -> "MsiPsu":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def layout(self) -> str:
        return P.MODELS[self.pid or 0].layout if self.pid in P.MODELS else "P"

    # -- transport ---------------------------------------------------------------------
    def _write(self, buf: bytes) -> int:
        return os.write(self.fd, buf)

    def _read(self, timeout: float) -> Optional[bytes]:
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return None
        try:
            return os.read(self.fd, 512)
        except BlockingIOError:
            return None

    def _drain(self) -> None:
        while self._read(0) is not None:
            pass

    def transact(self, opcode: int, reg: int, payload: bytes = b"", timeout: Optional[float] = None,
                 retries: Optional[int] = None) -> bytes:
        """Send one request and return the full reply (echo included). Raises NakError / NoReplyError."""
        if opcode == P.OP_WRITE and not self.allow_write:
            raise PermissionError("write refused: explicit authorisation required")
        if len(payload) > P.REPORT_LEN - 2:
            raise ValueError("payload too long")
        timeout = self.timeout if timeout is None else timeout
        retries = self.retries if retries is None else retries
        tx = bytes([0x00, opcode, reg]) + payload + bytes(P.REPORT_LEN - 2 - len(payload))
        last = "no reply"
        for _ in range(max(1, retries)):
            self._drain()
            self._write(tx)
            deadline = time.monotonic() + timeout
            while True:
                rx = self._read(max(0.0, deadline - time.monotonic()))
                if rx is None:
                    break
                try:
                    P.data_of(rx, opcode, reg)
                    return rx
                except P.NakError:
                    raise
                except P.ProtocolError as e:  # unsolicited frame or reply to another command: ignore
                    last = str(e)
                    if self.verbose:
                        print(f"(ignored frame: {rx.hex(' ')})", file=sys.stderr)
        raise P.NoReplyError(f"no reply to {opcode:02X} {reg:02X} ({last})")

    def read(self, reg: int, **kw) -> bytes:
        """READ 51 <reg>: full reply frame."""
        return self.transact(P.OP_READ, reg, **kw)

    def query(self, reg: int, optional: bool = False, **kw) -> Optional[bytes]:
        """READ 51 <reg>: payload only, or None when `optional` and the register is rejected."""
        try:
            return P.data_of(self.transact(P.OP_READ, reg, **kw), P.OP_READ, reg)
        except P.NakError:
            if optional:
                return None
            raise

    def write(self, reg: int, payload: bytes = b"", **kw) -> bool:
        """WRITE 50 <reg> <payload>: False when the power supply answers 0xFE."""
        data = P.data_of(self.transact(P.OP_WRITE, reg, payload, **kw), P.OP_WRITE, reg)
        return not (data and data[0] == P.NAK)

    # -- identity ----------------------------------------------------------------------
    def info(self) -> dict:
        rev = P.parse_ascii(self.read(P.REG["REVISION"]))
        model = P.MODELS[self.pid]
        return {
            "model": P.parse_ascii(self.read(P.REG["MODEL"])),
            "handshake_model": self.model,
            "vendor": P.parse_ascii(self.read(P.REG["VENDOR"])),
            "revision": f"{rev[0]}.{rev[1:]}" if len(rev) >= 2 and rev[0].isdigit() else rev,
            "serial": P.parse_ascii(self.read(P.REG["SERIAL"])),
            "pid": f"{self.pid:04x}",
            "layout": model.layout,
            "nominal_watts": model.watts,
            "layout_validated": model.validated,
            "device": self.device_path,
        }

    # -- telemetry ---------------------------------------------------------------------
    def sample(self) -> dict:
        """One complete reading (8 to 10 frames)."""
        L = self.layout
        s = P.parse_read_all(self.read(P.REG["READ_ALL"]), L)
        vin = self.query(P.REG["VIN"], optional=True)
        s["vin_v"] = P.linear11(struct.unpack_from("<H", vin)[0]) if vin else None
        fan = self.query(P.REG["FAN_MODE"], optional=True) or b""
        mode = fan[0] if fan else -1
        s["fan_mode"] = mode
        s["fan_mode_name"] = P.FAN_MODE_NAMES.get(mode, f"unknown ({mode})")
        s["fan_custom_duty"] = fan[2] if mode == P.FAN_CUSTOM and len(fan) > 2 else 0
        duty = self.query(P.REG["FAN_DUTY"], optional=True) or b""
        s["fan_duty_percent"] = duty[0] if duty else None
        s["fan_duty_calculated_percent"] = duty[1] if len(duty) > 1 else None
        if L == "TS" and len(duty) > 3:
            s["fan_zero_fan_mode"] = duty[3] == 1
        mr = self.query(P.REG["MULTIRAIL"], optional=True)
        s["multirail"] = None if not mr else {P.MULTIRAIL_OFF: False, P.MULTIRAIL_ON: True}.get(mr[0])
        s["alerts_active"] = P.parse_alerts(self.read(P.REG["ALERTS"]), L)
        up = self.query(P.REG["UPTIME"], optional=True)
        s["uptime_s"] = struct.unpack_from("<I", up)[0] if up and len(up) >= 4 else None
        total = self.query(P.REG["UPTIME_TOTAL"], optional=True)
        s["uptime_total_s"] = struct.unpack_from("<I", total)[0] if total and len(total) >= 4 else None
        s["watts_in_est"] = P.estimate_input_watts(s.get("watts_out"), s.get("efficiency_percent"))
        s["model"] = self.model
        s["pid"] = f"{self.pid:04x}"
        s["layout"] = L
        s["nominal_watts"] = P.MODELS[self.pid].watts
        s["time"] = time.time()
        return s

    # -- control (writes) -----------------------------------------------------------------
    def set_fan(self, mode: int, duty: int = 0, save: bool = False) -> bool:
        """Fan mode: 1 silent (auto), 3 custom (fixed duty %). The unit may reject a mode with 0xFE."""
        if mode not in (P.FAN_SILENT, P.FAN_CUSTOM):
            raise ValueError("fan mode must be 1 (silent) or 3 (custom)")
        if not 0 <= duty <= 100:
            raise ValueError("duty must be within 0..100")
        ok = self.write(P.REG["FAN_MODE"], bytes([mode, 0, 0 if mode == P.FAN_SILENT else duty]))
        if ok and save:
            self.save_settings()
        return ok

    def set_zero_fan(self, enable: bool) -> bool:
        return self.write(P.REG["ZERO_FAN"], bytes([1 if enable else 0]))

    def set_multirail(self, enable: bool) -> bool:
        """Enable/disable the multi-rail OCP. Writing the current state is rejected by the unit."""
        current = self.query(P.REG["MULTIRAIL"], optional=True)
        if current and current[0] == (P.MULTIRAIL_ON if enable else P.MULTIRAIL_OFF):
            return True
        return self.write(P.REG["MULTIRAIL"], bytes([P.MULTIRAIL_ON if enable else P.MULTIRAIL_OFF]))

    def save_settings(self) -> bool:
        """Persist the current settings inside the power supply (50 F1)."""
        return self.write(P.REG["SAVE"], b"\x00")
