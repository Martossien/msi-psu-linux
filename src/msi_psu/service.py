"""msi-psu daemon: polls one power supply and serves the data over a Unix socket and HTTP.

The daemon is the only process touching the /dev/hidraw node. Clients (`msi-psu status`,
`msi-psu tui`, ...) query it through the socket, so they need no privilege. Control commands
(writes to the power supply) are only accepted when the daemon was started with
``--allow-write`` AND the client runs as root (checked with SO_PEERCRED).
"""
from __future__ import annotations

import json
import logging
import os
import socket
import struct
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from . import __version__
from . import protocol as P
from .device import DeviceError, MsiPsu
from .gpus import GpuMonitor, gpus_to_prometheus, selection_from_env

log = logging.getLogger("msi_psu.daemon")

API_VERSION = 1
DEFAULT_SOCKET = "/run/msi-psu/msi-psu.sock"
DEFAULT_HTTP_BIND = "127.0.0.1"
DEFAULT_HTTP_PORT = 9460
MAX_REQUEST = 64 * 1024


class RingBuffer:
    """Fixed-size series of (timestamp, watts, temperature), with windowed aggregates."""

    def __init__(self, maxlen: int):
        self.points = deque(maxlen=maxlen)

    def append(self, t: float, watts: Optional[float], temp: Optional[float]) -> None:
        self.points.append((t, watts, temp))

    def history(self, seconds: float) -> list:
        cutoff = time.time() - seconds
        return [{"t": round(t - cutoff, 3), "watts": w, "temperature_c": c}
                for t, w, c in self.points if t >= cutoff]

    def stats(self, windows=(("1m", 60), ("5m", 300), ("15m", 900))) -> dict:
        now = time.time()
        out = {}
        for label, span in windows:
            watts = [w for t, w, _ in self.points if t >= now - span and w is not None]
            temps = [c for t, _, c in self.points if t >= now - span and c is not None]
            if watts:
                out[label] = {"avg": sum(watts) / len(watts), "max": max(watts),
                              "tmax": max(temps) if temps else 0.0, "samples": len(watts)}
        return out


class Sampler(threading.Thread):
    """Polls the power supply at a fixed period; reopens it after repeated failures (replug, USB switch)."""

    def __init__(self, device: Optional[str], interval: float, allow_write: bool, buffer_size: int,
                 factory: Callable[[], MsiPsu] = MsiPsu):
        super().__init__(name="sampler", daemon=True)
        self.interval = interval
        self.factory = factory
        self.buffer = RingBuffer(buffer_size)
        self.lock = threading.Lock()
        self.device: Optional[MsiPsu] = None
        self.device_arg = device
        self.allow_write = allow_write
        self.stop_event = threading.Event()
        self.last_sample: Optional[dict] = None
        self.last_ok: float = 0.0
        self.last_error: Optional[str] = None
        self.poll_errors = 0
        self.reopens = 0
        self.info: Optional[dict] = None

    def _open(self) -> None:
        if self.device is not None:
            try:
                self.device.close()
            except OSError:
                pass
        dev = self.factory(device=self.device_arg, allow_write=self.allow_write)
        dev.open()
        self.device = dev
        self.reopens += 1
        self.info = None  # refreshed lazily

    def run(self) -> None:
        errors = 0
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                with self.lock:
                    if self.device is None:
                        self._open()
                    sample = self.device.sample()
                if self.info is None:
                    with self.lock:
                        self.info = self.device.info()
                self.last_sample = sample
                self.last_ok = time.time()
                self.last_error = None
                errors = 0
                self.buffer.append(sample["time"], sample.get("watts_out"), sample.get("temperature_c"))
            except (P.ProtocolError, DeviceError, OSError, ValueError) as e:
                errors += 1
                self.poll_errors += 1
                self.last_error = f"{type(e).__name__}: {e}"
                log.warning("poll failed (%d in a row): %s", errors, self.last_error)
                if errors >= 3 and self.device is not None:
                    with self.lock:
                        log.info("reopening the device")
                        try:
                            self._open()
                        except (DeviceError, P.ProtocolError, OSError):
                            self.device = None
                    errors = 0
            self.stop_event.wait(max(0.05, self.interval - (time.monotonic() - started)))

    def control(self, fn: Callable[[MsiPsu], bool]) -> bool:
        """Run a control operation on the sampling device under the lock."""
        with self.lock:
            if self.device is None:
                raise DeviceError("power supply not connected")
            return fn(self.device)

    def status(self) -> dict:
        age = None if not self.last_ok else round(time.time() - self.last_ok, 3)
        stale = self.last_ok == 0 or (age is not None and age > max(5.0, 3 * self.interval))
        return {
            "sample": None if stale else self.last_sample,
            "sample_age_s": age,
            "stale": stale,
            "poll_errors": self.poll_errors,
            "last_error": self.last_error,
            "interval": self.interval,
        }


class Daemon:
    def __init__(self, device: Optional[str] = None, interval: float = 1.0,
                 socket_path: str = DEFAULT_SOCKET, http_bind: Optional[str] = DEFAULT_HTTP_BIND,
                 http_port: int = DEFAULT_HTTP_PORT, allow_write: bool = False,
                 history_seconds: int = 3600, factory: Callable[[], MsiPsu] = MsiPsu,
                 psu_gpus: Optional[str] = None, gpu_query=None):
        self.interval = interval
        self.socket_path = socket_path
        self.http_addr = (http_bind, http_port) if http_bind else None
        self.allow_write = allow_write
        buffer_size = max(10, int(history_seconds / max(interval, 0.05)))
        self.sampler = Sampler(device, interval, allow_write, buffer_size, factory)
        self.started = time.time()
        self.stop_event = threading.Event()
        self._server: Optional[socket.socket] = None
        self._http: Optional[ThreadingHTTPServer] = None
        query = gpu_query if gpu_query is not None else _default_gpu_query
        self.gpu = GpuMonitor(selection=psu_gpus if psu_gpus is not None else selection_from_env(),
                              interval=max(1.0, min(5.0, interval * 2)), query=query or _default_gpu_query)

    # -- permissions -------------------------------------------------------------------
    def control_allowed(self, peer_uid: int) -> bool:
        return self.allow_write and peer_uid == 0

    # -- lifecycle ---------------------------------------------------------------------
    def start(self) -> None:
        os.makedirs(os.path.dirname(self.socket_path), exist_ok=True)
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(self.socket_path)
        os.chmod(self.socket_path, 0o666)  # telemetry is readable by every local user; control stays root-only
        self._server.listen(8)
        if self.http_addr:
            self._http = ThreadingHTTPServer(self.http_addr, make_http_handler(self))
            threading.Thread(target=self._http.serve_forever, name="http", daemon=True).start()
            log.info("Prometheus endpoint on http://%s:%d/metrics", *self.http_addr)
        self.sampler.start()
        self.gpu.refresh()
        self.gpu.start()
        threading.Thread(target=self._accept_loop, name="socket", daemon=True).start()
        log.info("listening on %s (write commands %s)", self.socket_path,
                 "enabled for root" if self.allow_write else "disabled")

    def run(self) -> None:
        self.start()
        try:
            while not self.stop_event.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        self.stop_event.set()
        self.sampler.stop_event.set()
        self.gpu.stop_event.set()
        if self._http:
            self._http.shutdown()
            self._http.server_close()
        if self._server:
            try:
                self._server.close()
            finally:
                try:
                    os.unlink(self.socket_path)
                except FileNotFoundError:
                    pass

    # -- unix socket API -----------------------------------------------------------------
    def _accept_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve_conn, args=(conn,), daemon=True).start()

    def _serve_conn(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(5.0)
            try:
                raw = b""
                while b"\n" not in raw and len(raw) < MAX_REQUEST:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                raw = raw.split(b"\n", 1)[0]
                request = json.loads(raw.decode("utf-8")) if raw else {}
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                uid = peer_uid(conn)
                response = self.dispatch(request, uid)
            except (ValueError, TypeError) as e:
                response = {"ok": False, "error": f"bad request: {e}"}
            except Exception as e:  # noqa: BLE001 - reported to the client, daemon keeps running
                log.exception("request failed")
                response = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            try:
                conn.sendall((json.dumps(response, default=str) + "\n").encode("utf-8"))
            except OSError:
                pass

    def dispatch(self, request: dict, peer_uid: int = -1) -> dict:
        cmd = request.get("cmd")
        data: object = None
        if cmd == "ping":
            data = {"api": API_VERSION, "version": __version__, "uptime_s": round(time.time() - self.started, 1),
                    "interval": self.sampler.interval, "allow_write": self.allow_write, "pid": os.getpid()}
        elif cmd == "status":
            data = dict(self.sampler.status(), gpus=self.gpu.snapshot())
        elif cmd == "gpus":
            data = self.gpu.snapshot()
        elif cmd == "history":
            seconds = min(max(float(request.get("seconds", 60)), 1.0), 86400.0)
            data = {"points": self.sampler.buffer.history(seconds), "seconds": seconds}
        elif cmd == "stats":
            data = self.sampler.buffer.stats()
        elif cmd == "info":
            data = self.sampler.info
            if data is None:
                with self.sampler.lock:
                    data = self.sampler.device.info() if self.sampler.device else None
                self.sampler.info = data
        elif cmd == "read":  # read-only raw register (51 <reg>), hex payload
            reg = int(str(request.get("reg", "")), 16)
            if not 0 <= reg <= 0xFF:
                raise ValueError("reg must be a hexadecimal byte")
            data = {"reg": f"{reg:02x}", "data": self.sampler.control(lambda d: d.query(reg).hex(" "))}
        elif cmd in ("fan", "zero_fan", "multirail", "save"):
            if not self.control_allowed(peer_uid):
                return {"ok": False, "error": "control refused: daemon started without --allow-write, "
                                              "or client is not root", "code": "forbidden"}
            data = {"accepted": self._control(cmd, request)}
        else:
            return {"ok": False, "error": f"unknown command {cmd!r}", "code": "unknown_command"}
        return {"ok": True, "api": API_VERSION, "data": data}

    def _control(self, cmd: str, request: dict) -> bool:
        if cmd == "fan":
            mode = request.get("mode")
            if mode not in ("silent", "custom"):
                raise ValueError("mode must be 'silent' or 'custom'")
            duty = int(request.get("duty", 0))
            if not 0 <= duty <= 100:
                raise ValueError("duty must be within 0..100")
            fan_mode = P.FAN_SILENT if mode == "silent" else P.FAN_CUSTOM
            save = bool(request.get("save", False))
            fn = lambda d: d.set_fan(fan_mode, duty, save)  # noqa: E731
        elif cmd == "zero_fan":
            enable = bool(request.get("enable"))
            fn = lambda d: d.set_zero_fan(enable)  # noqa: E731
        elif cmd == "multirail":
            enable = bool(request.get("enable"))
            fn = lambda d: d.set_multirail(enable)  # noqa: E731
        else:
            fn = lambda d: d.save_settings()  # noqa: E731
        return self.sampler.control(fn)

    # -- HTTP --------------------------------------------------------------------------
    def prometheus(self) -> str:
        status = self.sampler.status()
        extra = {
            "msi_psu_poll_errors_total": status["poll_errors"],
            "msi_psu_device_reopens_total": self.sampler.reopens,
            "msi_psu_daemon_uptime_seconds": round(time.time() - self.started, 1),
        }
        if status["sample_age_s"] is not None:
            extra["msi_psu_sample_age_seconds"] = status["sample_age_s"]
        return (P.to_prometheus(status["sample"], self.sampler.buffer.stats(), extra)
                + gpus_to_prometheus(self.gpu.snapshot()))


def _default_gpu_query():
    from .gpus import query_nvidia_smi
    return query_nvidia_smi()


def peer_uid(conn: socket.socket) -> int:
    """UID of the process on the other end of a Unix socket (Linux SO_PEERCRED)."""
    try:
        _pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        return uid
    except OSError:
        return -1


def make_http_handler(daemon: Daemon):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"msi-psu/{__version__}"

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/metrics":
                self._send(200, daemon.prometheus().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            elif path in ("/status.json", "/status"):
                status = daemon.sampler.status()
                body = json.dumps({"ok": status["sample"] is not None, **status}, default=str).encode("utf-8")
                self._send(200 if status["sample"] else 503, body, "application/json")
            elif path == "/healthz":
                self._send(200, b"ok\n", "text/plain")
            else:
                self._send(404, b"not found\n", "text/plain")

        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            log.debug("%s %s", self.address_string(), fmt % args)

    return Handler
