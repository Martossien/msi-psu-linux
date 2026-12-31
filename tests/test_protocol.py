"""Protocol layer tests. Frames marked "real" were captured on a MEG Ai1300P PCIE5 (PID 0x56D4, firmware 1.1)."""
import unittest

from msi_psu import protocol as P

E0_REAL = bytes.fromhex(
    "51 e0 ff d2 13 f0 ff d2 1c f0 ff d2 00 f0 ff d2 04 f0 ff d2 04 f0 ff d2 37 f0 "
    "83 ca 25 e0 ab c9 11 e0 59 08 be ea 15 00 00 08 00 00 00 00 00 00 00 00 00 00 00 00 "
    "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"
)
ALERTS_OK_REAL = bytes.fromhex("51 e1 " + "00 " * 62)
UPTIME_REAL = bytes.fromhex("51 d0 98 03 00 00 " + "00 " * 58)
HANDSHAKE_REAL = bytes.fromhex("fa 51 4d 45 47 20 41 69 31 33 30 30 50 00 " + "00 " * 50)


def lin(value: float) -> bytes:
    """Encode an integer as LINEAR11 with exponent 0 (little endian)."""
    return bytes([value & 0xFF, (value >> 8) & 0xFF])


class TestLinear11(unittest.TestCase):
    def test_real_capture_values(self):
        f = P.linear11
        self.assertAlmostEqual(f(0xD2FF), 11.984375)
        self.assertAlmostEqual(f(0xF037), 13.75)
        self.assertAlmostEqual(f(0xF9C3), 225.5)
        self.assertAlmostEqual(f(0xEABE), 87.75)
        self.assertAlmostEqual(f(0x0015), 21.0)
        self.assertAlmostEqual(f(0x0800), 0.0)  # stopped fan: 0 RPM, not 2048
        self.assertAlmostEqual(f(0x0859), 178.0)

    def test_signed_values(self):
        self.assertAlmostEqual(P.linear11(0x03FF), 1023.0)
        self.assertAlmostEqual(P.linear11(0x0400), -1024.0)
        self.assertAlmostEqual(P.linear11(0x07FF), -1.0)
        self.assertAlmostEqual(P.linear11(0xFC00), -512.0)
        self.assertAlmostEqual(P.linear11(0x186A), 848.0)


class TestReadAll(unittest.TestCase):
    def test_p_layout_real_frame(self):
        s = P.parse_read_all(E0_REAL, "P")
        r = s["rails"]
        self.assertAlmostEqual(r["12v"]["volts"], 11.984375)
        self.assertAlmostEqual(r["12v"]["amps"], 13.75)
        self.assertEqual([round(r[f"12v{i}"]["amps"], 4) for i in range(1, 6)], [4.75, 7.0, 0.0, 1.0, 1.0])
        self.assertAlmostEqual(r["5v"]["amps"], 2.3125)
        self.assertAlmostEqual(r["3v3"]["volts"], 3.3359375)
        self.assertAlmostEqual(s["watts_out"], 178.0)
        self.assertAlmostEqual(s["efficiency_percent"], 87.75)
        self.assertAlmostEqual(s["temperature_c"], 21.0)
        self.assertEqual(s["fan_rpm"], 0)
        self.assertEqual(s["pins_12v2x6"], [])

    def test_p_layout_power_coherence(self):
        s = P.parse_read_all(E0_REAL, "P")
        r = s["rails"]
        rail_sum = sum(r[k]["volts"] * r[k]["amps"] for k in ("12v", "5v", "3v3"))
        self.assertLess(abs(rail_sum - s["watts_out"]) / s["watts_out"], 0.03)
        self.assertAlmostEqual(sum(r[f"12v{i}"]["amps"] for i in range(1, 6)), r["12v"]["amps"])

    def test_t_layout_synthetic(self):
        data = b"".join([lin(12), lin(40), lin(5), lin(3), lin(3300), lin(1), lin(900), lin(90), lin(40), lin(1200)])
        frame = bytes([0x51, 0xE0]) + data + bytes(62 - len(data))
        s = P.parse_read_all(frame, "T")
        self.assertEqual(set(s["rails"]), {"12v", "5v", "3v3"})
        self.assertAlmostEqual(s["rails"]["12v"]["amps"], 40.0)
        self.assertAlmostEqual(s["watts_out"], 900.0)
        self.assertEqual(s["fan_rpm"], 1200)

    def test_ts_layout_synthetic(self):
        data = b"".join([lin(v) for v in (10, 2, 1)] + [lin(5)] * 12 + [lin(150), lin(88)]) + bytes([40, 0, 0, 8])
        frame = bytes([0x51, 0xE0]) + data + bytes(62 - len(data))
        s = P.parse_read_all(frame, "TS")
        self.assertAlmostEqual(s["rails"]["12v"]["amps"], 10.0)
        self.assertEqual(len(s["pins_12v2x6"]), 12)
        self.assertAlmostEqual(s["pins_12v2x6"][7], 5.0)
        self.assertAlmostEqual(s["watts_out"], 150.0)
        self.assertEqual(s["temperature_c"], 40.0)
        self.assertEqual(s["fan_rpm"], 0)

    def test_rejected_or_short(self):
        with self.assertRaises(P.NakError):
            P.parse_read_all(bytes.fromhex("51 fe " + "00 " * 61), "P")
        with self.assertRaises(P.ProtocolError):
            P.parse_read_all(bytes(64), "P")
        with self.assertRaises(P.ProtocolError):
            P.parse_read_all(bytes([0x51, 0xE0]) + bytes(10), "P")


class TestAlerts(unittest.TestCase):
    def test_names_per_layout(self):
        self.assertEqual(len(P.alert_names("P")), 18)
        self.assertEqual(P.alert_names("T")[-3:], ["OTP", "Fan", "AC"])
        ts = P.alert_names("TS")
        self.assertEqual(len(ts), 18)
        self.assertEqual(ts[3], "OCP_12V2x6_1_1")
        self.assertEqual(ts[-1], "Fan")
        ts = P.alert_names("TS")
        self.assertEqual(len(ts), 18)
        self.assertEqual(ts[3], "OCP_12V2x6_1_1")
        self.assertEqual(ts[-1], "Fan")

    def test_real_frame_no_alert(self):
        self.assertEqual(P.parse_alerts(ALERTS_OK_REAL, "P"), [])

    def test_active_alerts(self):
        frame = bytearray(ALERTS_OK_REAL)
        frame[2 + 15] = 1  # OTP
        frame[2 + 16] = 1  # Fan
        self.assertEqual(P.parse_alerts(bytes(frame), "P"), ["OTP", "Fan"])

    def test_ts_alerts(self):
        frame = bytearray(bytes([0x51, 0xE1]) + bytes(62))
        frame[2 + 3] = 1  # first 12V-2x6 pin alert
        self.assertEqual(P.parse_alerts(bytes(frame), "TS"), ["OCP_12V2x6_1_1"])


class TestMisc(unittest.TestCase):
    def test_ascii_and_u32(self):
        self.assertEqual(P.parse_ascii(HANDSHAKE_REAL), "MEG Ai1300P")
        self.assertEqual(P.parse_ascii(bytes.fromhex("51 13 32 30 32 35 30 39 30 37 2d 30 30 31 30 34 20 20")),
                         "20250907-00104")
        self.assertEqual(P.parse_u32(UPTIME_REAL), 920)

    def test_duration_and_estimate(self):
        self.assertEqual(P.format_duration(920), "0d 00:15:20")
        self.assertEqual(P.format_duration(90061), "1d 01:01:01")
        self.assertEqual(P.format_duration(None), "n/a")
        self.assertAlmostEqual(P.estimate_input_watts(178.0, 87.75), 202.8, places=1)
        self.assertIsNone(P.estimate_input_watts(178.0, 0))

    def test_prometheus(self):
        s = P.parse_read_all(E0_REAL, "P")
        s.update({"layout": "P", "fan_mode": 1, "fan_duty_percent": 1, "vin_v": 225.5, "uptime_s": 920,
                  "uptime_total_s": 3320, "nominal_watts": 1300, "multirail": False, "alerts_active": []})
        text = P.to_prometheus(s, {"1m": {"avg": 170.0, "max": 190.0, "tmax": 22.0}}, {"msi_psu_extra": 1})
        self.assertIn("msi_psu_up 1\n", text)
        self.assertIn("msi_psu_watts_out 178.0\n", text)
        self.assertIn('msi_psu_rail_current_amps{rail="12v2"} 7.0000\n', text)
        self.assertIn('msi_psu_alert_active{alert="OTP"} 0\n', text)
        self.assertIn('msi_psu_watts_out_max{window="1m"} 190.0\n', text)
        self.assertIn("msi_psu_extra 1\n", text)
        pattern = r'^msi_psu_[a-z0-9_]+(\{[a-z0-9_]+="[A-Za-z0-9_]+"\})? (-?[0-9]+(\.[0-9]+)?|NaN)$'
        for line in text.splitlines():
            if not line.startswith("#"):
                self.assertRegex(line, pattern)

    def test_prometheus_without_sample(self):
        self.assertIn("msi_psu_up 0\n", P.to_prometheus(None))

    def test_models(self):
        self.assertTrue(P.MODELS[0x56D4].validated)
        self.assertFalse(P.MODELS[0xE749].validated)
        self.assertEqual(P.MODELS[0xAA6F].layout, "TS")


if __name__ == "__main__":
    unittest.main()
