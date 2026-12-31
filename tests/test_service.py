"""Daemon and client tests over a real Unix socket and HTTP server, with a simulated power supply."""
import json
import os
import tempfile
import time
import unittest
import urllib.request

from msi_psu import gpus as G
from msi_psu.client import ClientError, DaemonClient, daemon_available
from msi_psu.service import Daemon, peer_uid
from tests.test_device import FakePsu, hx


class FakeFactory:
    """Hands out simulated power supplies; writes are answered 0xFC (accepted)."""

    def __init__(self, replies=None):
        self.replies = replies or {(0x50, 0x41): hx("50 41 03"), (0x50, 0xF1): hx("50 f1 fc")}
        self.created = 0

    def __call__(self, device=None, allow_write=False):
        self.created += 1
        return FakePsu(replies=self.replies, allow_write=allow_write)


def wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class DaemonTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock = os.path.join(self.tmp.name, "msi-psu.sock")
        self.factory = FakeFactory()

    def tearDown(self):
        if getattr(self, "daemon", None):
            self.daemon.stop()
        self.tmp.cleanup()

    def start(self, **kw):
        kw.setdefault("http_port", 0)
        kw.setdefault("gpu_query", G.GpuMonitor(query=lambda: None).query)
        self.daemon = Daemon(interval=0.02, socket_path=self.sock, factory=self.factory, **kw)
        self.daemon.start()
        self.assertTrue(wait_for(lambda: self.daemon.sampler.last_sample is not None))


class TestDaemon(DaemonTestCase):
    def test_socket_api(self):
        self.start()
        self.assertTrue(daemon_available(self.sock))
        client = DaemonClient(self.sock)
        ping = client.ping()
        self.assertEqual(ping["api"], 1)
        self.assertFalse(ping["allow_write"])
        status = client.status()
        self.assertAlmostEqual(status["sample"]["watts_out"], 178.0)
        self.assertFalse(status["stale"])
        self.assertTrue(wait_for(lambda: len(client.history(5)) >= 2))
        info = client.info()
        self.assertEqual(info["serial"], "20250907-00104")
        self.assertIn("gpus", status)
        self.assertEqual(client.read(0xE0)[:8], "ff d2 13")

    def test_bad_and_unknown_requests(self):
        self.start()
        with self.assertRaises(ClientError):
            DaemonClient(self.sock).request({"cmd": "nope"})
        with self.assertRaises(ClientError):
            DaemonClient(self.sock).request({"cmd": "read", "reg": "zz"})
        self.assertEqual(os.stat(self.sock).st_mode & 0o777, 0o666)

    def test_control_refused_without_opt_in(self):
        self.start()
        response = self.daemon.dispatch({"cmd": "fan", "mode": "custom", "duty": 40}, peer_uid=0)
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "forbidden")

    def test_control_refused_for_non_root(self):
        self.start(allow_write=True)
        response = self.daemon.dispatch({"cmd": "fan", "mode": "custom", "duty": 40}, peer_uid=os.getuid())
        self.assertEqual(os.getuid() == 0, response["ok"])  # only passes when the test suite itself runs as root

    def test_control_accepted_for_root(self):
        self.start(allow_write=True)
        response = self.daemon.dispatch({"cmd": "fan", "mode": "custom", "duty": 40}, peer_uid=0)
        self.assertTrue(response["ok"], response)
        self.assertTrue(response["data"]["accepted"])
        with self.assertRaises(ClientError):
            DaemonClient(self.sock).request({"cmd": "fan", "mode": "custom", "duty": 500})

    def test_http_endpoints(self):
        self.start()
        port = self.daemon._http.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/metrics", timeout=5) as r:
            metrics = r.read().decode()
        self.assertIn("msi_psu_watts_out 178.0\n", metrics)
        self.assertIn("msi_psu_poll_errors_total 0\n", metrics)
        with urllib.request.urlopen(base + "/status.json", timeout=5) as r:
            status = json.loads(r.read().decode())
        self.assertTrue(status["ok"])
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(base + "/nothing", timeout=5)
        self.assertEqual(cm.exception.code, 404)

    def test_stale_detection(self):
        self.start()
        self.daemon.sampler.last_ok = time.time() - 60
        status = self.daemon.sampler.status()
        self.assertTrue(status["stale"])
        self.assertIsNone(status["sample"])

    def test_stop_removes_socket(self):
        self.start()
        self.daemon.stop()
        self.assertFalse(os.path.exists(self.sock))
        self.daemon = None


class TestPeerUid(unittest.TestCase):
    def test_socketpair(self):
        import socket
        a, b = socket.socketpair()
        try:
            self.assertEqual(peer_uid(b), os.getuid())
        finally:
            a.close()
            b.close()


if __name__ == "__main__":
    unittest.main()
