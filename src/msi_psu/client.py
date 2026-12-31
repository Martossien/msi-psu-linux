"""Client side: talk to the daemon over its Unix socket, or fall back to direct device access."""
from __future__ import annotations

import json
import os
import socket
from typing import Optional

from .device import DeviceError, MsiPsu
from .gpus import GpuMonitor, summarize
from .service import DEFAULT_SOCKET, RingBuffer

EMPTY_GPUS = {"gpus": [], "summary": summarize([], None), "available": False, "age_s": None, "stale": True,
              "error": "no data"}


class ClientError(Exception):
    """The daemon could not be reached or answered an error."""


class DaemonClient:
    def __init__(self, socket_path: str = DEFAULT_SOCKET, timeout: float = 5.0):
        self.socket_path = socket_path
        self.timeout = timeout

    def request(self, request: dict) -> dict:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(self.timeout)
                s.connect(self.socket_path)
                s.sendall((json.dumps(request) + "\n").encode("utf-8"))
                raw = b""
                while b"\n" not in raw:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    raw += chunk
        except OSError as e:
            raise ClientError(f"daemon unreachable on {self.socket_path}: {e}") from e
        try:
            response = json.loads(raw.decode("utf-8"))
        except ValueError as e:
            raise ClientError(f"malformed daemon reply: {e}") from e
        if not response.get("ok"):
            raise ClientError(response.get("error", "daemon error"))
        return response

    def ping(self) -> Optional[dict]:
        try:
            return self.request({"cmd": "ping"})["data"]
        except ClientError as e:
            if "unreachable" in str(e):
                return None
            raise

    def status(self) -> dict:
        return self.request({"cmd": "status"})["data"]

    def history(self, seconds: float) -> list:
        return self.request({"cmd": "history", "seconds": seconds})["data"]["points"]

    def info(self) -> Optional[dict]:
        return self.request({"cmd": "info"})["data"]

    def control(self, cmd: str, **kwargs) -> bool:
        return self.request({"cmd": cmd, **kwargs})["data"]["accepted"]

    def read(self, reg: int) -> str:
        return self.request({"cmd": "read", "reg": f"{reg:02x}"})["data"]["data"]


def daemon_available(socket_path: str = DEFAULT_SOCKET) -> bool:
    return os.path.exists(socket_path) and DaemonClient(socket_path, timeout=1.0).ping() is not None


class Source:
    """Uniform access to live data: `status()` returns one sample, `history()` a series."""

    def status(self) -> dict:
        raise NotImplementedError

    def history(self, seconds: float) -> list:
        raise NotImplementedError

    def info(self) -> Optional[dict]:
        raise NotImplementedError

    def gpus(self) -> dict:
        """Graphics card readings (see gpus.GpuMonitor.snapshot)."""
        return dict(EMPTY_GPUS)

    def close(self) -> None:
        pass

    @property
    def kind(self) -> str:
        raise NotImplementedError


class DaemonSource(Source):
    def __init__(self, socket_path: str = DEFAULT_SOCKET):
        self.client = DaemonClient(socket_path)
        self.kind_ = "daemon"
        self._gpus: Optional[dict] = None

    @property
    def kind(self) -> str:
        return "daemon"

    def status(self) -> dict:
        data = self.client.status()
        if data["sample"] is None:
            raise ClientError(f"no recent sample ({data['last_error'] or 'daemon warming up'})")
        if "gpus" in data:
            self._gpus = data["gpus"]
        return data["sample"]

    def history(self, seconds: float) -> list:
        return self.client.history(seconds)

    def info(self) -> Optional[dict]:
        return self.client.info()

    def gpus(self) -> dict:
        if self._gpus is None:
            self._gpus = self.client.request({"cmd": "gpus"})["data"]
        return self._gpus


class DirectSource(Source):
    """Polls the device itself (needs permission on /dev/hidrawN); keeps a short history for graphs."""

    def __init__(self, device: Optional[str] = None, allow_write: bool = False, history_seconds: int = 900,
                 psu_gpus: Optional[str] = None):
        self.device = MsiPsu(device=device, allow_write=allow_write)
        self.device.open()
        self.buffer = RingBuffer(max(10, int(history_seconds)))
        self._info: Optional[dict] = None
        self.gpu = GpuMonitor(selection=psu_gpus, interval=2.0)
        self.gpu.refresh()
        self.gpu.start()

    @property
    def kind(self) -> str:
        return "direct"

    def status(self) -> dict:
        sample = self.device.sample()
        self.buffer.append(sample["time"], sample.get("watts_out"), sample.get("temperature_c"))
        return sample

    def history(self, seconds: float) -> list:
        return self.buffer.history(seconds)

    def info(self) -> dict:
        if self._info is None:
            self._info = self.device.info()
        return self._info

    def gpus(self) -> dict:
        return self.gpu.snapshot()

    def close(self) -> None:
        self.gpu.stop_event.set()
        self.device.close()


def open_source(mode: str = "auto", socket_path: str = DEFAULT_SOCKET, device: Optional[str] = None,
                allow_write: bool = False, psu_gpus: Optional[str] = None) -> Source:
    """`mode` is "auto" (daemon first, else direct), "daemon" or "direct"."""
    if mode in ("auto", "daemon"):
        try:
            return DaemonSource(socket_path)
        except ClientError as e:
            if "unreachable" in str(e) and mode == "auto":
                pass
            else:
                raise
    try:
        return DirectSource(device, allow_write, psu_gpus=psu_gpus)
    except DeviceError as e:
        raise ClientError(f"daemon unavailable and direct access failed: {e}") from e
