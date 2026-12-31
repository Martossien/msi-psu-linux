"""Device layer tests on a simulated power supply fed with frames captured on a real MEG Ai1300P."""
import unittest
import unittest.mock

from msi_psu import device as D
from msi_psu import protocol as P


def hx(s: str, total: int = 64) -> bytes:
    b = bytes.fromhex(s.replace(" ", ""))
    return b + bytes(total - len(b))


class FakePsu(D.MsiPsu):
    """Replaces the hidraw I/O with a table of canned replies and records every frame sent."""

    def __init__(self, replies=None, missing=(), **kw):
        super().__init__(**kw)
        self.sent = []
        self.pending = []
        self.replies = {
            (0xFA, 0x51): hx("fa 51 4d 45 47 20 41 69 31 33 30 30 50"),
            (0x51, 0xE0): hx("51 e0 ff d2 13 f0 ff d2 1c f0 ff d2 00 f0 ff d2 04 f0 ff d2 04 f0 ff d2 37 f0 "
                             "83 ca 25 e0 ab c9 11 e0 59 08 be ea 15 00 00 08"),
            (0x51, 0x20): hx("51 20 c3 f9"),
            (0x51, 0xE1): hx("51 e1"),
            (0x51, 0xD0): hx("51 d0 98 03 00 00"),
            (0x51, 0xD1): hx("51 d1 f8 0c 00 00"),
            (0x51, 0x10): hx("51 10 4d 53 49"),
            (0x51, 0x11): hx("51 11 4d 45 47 20 41 69 31 33 30 30 50"),
            (0x51, 0x12): hx("51 12 31 31"),
            (0x51, 0x13): hx("51 13 32 30 32 35 30 39 30 37 2d 30 30 31 30 34 20 20"),
            (0x51, 0x41): hx("51 41 01 00 00"),
            (0x51, 0x42): hx("51 42 01 00"),
            (0x51, 0xC0): hx("51 c0 01"),
        }
        if replies:
            self.replies.update(replies)
        for key in missing:  # a rejected read echoes the opcode followed by 0xFE instead of the register
            self.replies[key] = hx(f"{key[0]:02x} fe")

    def open(self):
        self.pid = 0x56D4
        self.device_path = "/dev/fake"
        self.fd = 123
        self.model = self._handshake()
        return self

    def close(self):
        self.fd = None

    def _write(self, buf):
        self.sent.append(bytes(buf))
        reply = self.replies.get((buf[1], buf[2]))
        if reply is not None:
            self.pending.append(reply)
        return len(buf)

    def _read(self, timeout):
        return self.pending.pop(0) if self.pending else None

    def _transact(self, opcode, reg, payload=b"", timeout=None, retries=None):
        return super()._transact(opcode, reg, payload, timeout=0.01, retries=1)


class TestTransport(unittest.TestCase):
    def test_linux_framing(self):
        psu = FakePsu().open()
        psu.read(P.REG["READ_ALL"])
        first, last = psu.sent[0], psu.sent[-1]
        self.assertEqual(len(last), 65)  # report-id 0 + 64 bytes
        self.assertEqual(last[:3], bytes([0x00, 0x51, 0xE0]))
        self.assertEqual(first[:3], bytes([0x00, 0xFA, 0x51]))  # handshake first

    def test_nak_raises_and_optional_returns_none(self):
        psu = FakePsu(replies={(0x51, 0x69): hx("51 fe")}).open()
        with self.assertRaises(P.NakError):
            psu.query(0x69)
        self.assertIsNone(psu.query(0x69, optional=True))

    def test_no_reply_raises(self):
        psu = FakePsu(missing=((0x51, 0x2A),)).open()
        psu.replies[(0x51, 0x2A)] = None
        with self.assertRaises(P.NoReplyError):
            psu.query(0x2A)

    def test_unsolicited_frame_is_discarded(self):
        psu = FakePsu().open()
        psu.pending.append(hx("00 fe"))
        self.assertEqual(psu.read(P.REG["READ_ALL"])[:4], bytes([0x51, 0xE0, 0xFF, 0xD2]))

    def test_write_requires_authorisation(self):
        psu = FakePsu().open()
        with self.assertRaises(PermissionError):
            psu.write(P.REG["FAN_MODE"], bytes([3, 0, 40]))
        self.assertFalse(any(f[1] == 0x50 for f in psu.sent))

    def test_write_frame_and_status(self):
        accepted = FakePsu(allow_write=True, replies={(0x50, 0x41): hx("50 41 03")}).open()
        self.assertTrue(accepted.set_fan(3, 40))
        self.assertEqual(accepted.sent[-1][:6], bytes([0x00, 0x50, 0x41, 0x03, 0x00, 0x28]))
        rejected = FakePsu(allow_write=True, replies={(0x50, 0x41): hx("50 41 fe")}).open()
        self.assertFalse(rejected.set_fan(3, 40))
        with self.assertRaises(ValueError):
            rejected.set_fan(2, 0)

    def test_multirail_noop_when_already_set(self):
        psu = FakePsu(allow_write=True).open()  # replies 01 = multi-rail disabled
        self.assertTrue(psu.set_multirail(False))
        self.assertFalse(any(f[1] == 0x50 for f in psu.sent))  # nothing written


class TestSample(unittest.TestCase):
    def setUp(self):
        self.sample = FakePsu().open().sample()

    def test_values(self):
        s = self.sample
        self.assertEqual(s["model"], "MEG Ai1300P")
        self.assertAlmostEqual(s["vin_v"], 225.5)
        self.assertAlmostEqual(s["watts_out"], 178.0)
        self.assertAlmostEqual(s["watts_in_est"], 202.8, places=1)
        self.assertEqual(s["fan_rpm"], 0)
        self.assertEqual(s["fan_mode"], 1)
        self.assertEqual(s["fan_mode_name"], "silent")
        self.assertEqual(s["fan_duty_percent"], 1)
        self.assertFalse(s["multirail"])
        self.assertEqual(s["uptime_s"], 920)
        self.assertEqual(s["uptime_total_s"], 3320)
        self.assertEqual(s["alerts_active"], [])
        self.assertEqual(s["layout"], "P")
        self.assertEqual(s["nominal_watts"], 1300)
        self.assertAlmostEqual(s["rails"]["12v"]["amps"], 13.75)

    def test_missing_optional_registers(self):
        psu = FakePsu(missing=((0x51, 0x20), (0x51, 0xC0))).open()
        s = psu.sample()
        self.assertIsNone(s["vin_v"])
        self.assertIsNone(s["multirail"])
        self.assertAlmostEqual(s["watts_in_est"], 202.8, places=1)  # efficiency comes from the E0 frame

    def test_info(self):
        info = FakePsu().open().info()
        self.assertEqual(info["vendor"], "MSI")
        self.assertEqual(info["revision"], "1.1")
        self.assertEqual(info["serial"], "20250907-00104")
        self.assertEqual(info["pid"], "56d4")
        self.assertTrue(info["layout_validated"])

    def test_unsupported_pid(self):
        psu = FakePsu()
        psu.device_path = "/dev/hidraw0"
        with unittest.mock.patch.object(D, "pid_of", return_value=0x1234), \
                unittest.mock.patch("os.path.exists", return_value=True):
            with self.assertRaises(D.DeviceNotFound):
                D.MsiPsu.open(psu)  # bypass the simulated open()


if __name__ == "__main__":
    unittest.main()
