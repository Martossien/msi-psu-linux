"""Rendering tests: every frame line has exactly the requested width, nothing more."""
import unittest

from msi_psu import protocol as P
from msi_psu import tui


def sample():
    s = P.parse_read_all(bytes.fromhex(
        "51 e0 ff d2 13 f0 ff d2 1c f0 ff d2 00 f0 ff d2 04 f0 ff d2 04 f0 ff d2 37 f0 "
        "83 ca 25 e0 ab c9 11 e0 59 08 be ea 15 00 00 08 00 00 00 00 00 00 00 00 00 00 00 00 "
        "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"), "P")
    s.update({"model": "MEG Ai1300P PCIE5", "layout": "P", "nominal_watts": 1300, "fan_mode_name": "silent",
              "fan_duty_percent": 1, "vin_v": 225.5, "uptime_s": 920, "multirail": False, "alerts_active": []})
    return s


def history(n=40, base=170.0):
    return [{"t": i * 1.5, "watts": base + (i % 7) * 4.0, "temperature_c": 21.0} for i in range(n)]


class TestShapes(unittest.TestCase):
    def test_bar_and_area(self):
        self.assertEqual(tui.bar(0.5, 10), "█████░░░░░")
        self.assertEqual(tui.bar(-1, 4), "░░░░")
        self.assertEqual(tui.bar(2, 4, ascii_mode=True), "####")
        rows = tui.area([0.0, 0.5, 1.0, None], 3)
        self.assertEqual(rows[0], "  █ ")
        self.assertEqual(rows[2], "███ ")
        self.assertEqual(tui.area([1.0], 1), ["█"])

    def test_frame_dimensions(self):
        for width, height in ((80, 20), (120, 30), (200, 24)):
            frame = tui.render(sample(), history(), {"revision": "1.1", "serial": "20250907-00104"}, width, height)
            self.assertEqual(len(frame), height)
            self.assertTrue(all(len(line) == width for line in frame))
            self.assertIn("MEG Ai1300P PCIE5", frame[0])

    def test_content(self):
        frame = tui.render(sample(), history(), None, 100, 22)
        text = "\n".join(frame)
        self.assertIn("ALERTS: none active", text)
        self.assertIn("178.0 W / 1300 W", text)
        self.assertIn("11.984 V", text)
        self.assertIn("silent", text)

    def test_ascii_mode_has_no_unicode(self):
        frame = tui.render(sample(), history(), None, 100, 22, ascii_mode=True)
        text = "\n".join(frame)
        text.encode("ascii")
        self.assertIn("OUTPUT POWER", text)

    def test_empty_sample(self):
        frame = tui.render(None, [], None, 80, 20)
        self.assertEqual(len(frame), 20)
        self.assertTrue(all(len(line) == 80 for line in frame))
        self.assertIn("ALERTS: none active (18 monitored)", "\n".join(frame))


if __name__ == "__main__":
    unittest.main()
