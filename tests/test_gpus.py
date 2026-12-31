"""Graphics card side (nvidia-smi parsing, selection wired to the power supply, rendering)."""
import unittest

from msi_psu import gpus as G
from msi_psu import tui

CSV = """0, 00000000:01:00.0, NVIDIA GeForce RTX 3090, 18.35, 350.00, 22, 0
1, 00000000:C1:00.0, NVIDIA GeForce RTX 3090, [N/A], 370.00, 21, 12
"""


class TestParsing(unittest.TestCase):
    def test_real_csv(self):
        cards = G.parse_nvidia_smi(CSV)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["bus"], "01:00.0")
        self.assertEqual(cards[1]["bus"], "c1:00.0")
        self.assertEqual(cards[0]["name"], "RTX 3090")
        self.assertAlmostEqual(cards[0]["power_w"], 18.35)
        self.assertIsNone(cards[1]["power_w"])  # [N/A]
        self.assertEqual(cards[1]["utilization_percent"], 12.0)

    def test_normalize_bus(self):
        self.assertEqual(G.normalize_bus("00000000:01:00.0"), "01:00.0")
        self.assertEqual(G.normalize_bus("0000:01:00.0"), "01:00.0")
        self.assertEqual(G.normalize_bus("01:00.0"), "01:00.0")
        self.assertEqual(G.normalize_bus("0001:01:00.0"), "1:01:00.0")


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.cards = G.parse_nvidia_smi(CSV)

    def test_by_index_and_bus(self):
        self.assertEqual(G.parse_selection("0, 1", self.cards), [0, 1])
        self.assertEqual(G.parse_selection("c1:00.0", self.cards), [1])
        self.assertEqual(G.parse_selection("0000:01:00.0", self.cards), [0])

    def test_all_none_unset(self):
        self.assertEqual(G.parse_selection("all", self.cards), [0, 1])
        self.assertEqual(G.parse_selection("none", self.cards), [])
        self.assertEqual(G.parse_selection("", self.cards), [])
        self.assertIsNone(G.parse_selection(None, self.cards))

    def test_unknown(self):
        with self.assertRaises(ValueError):
            G.parse_selection("5", self.cards)

    def test_summary(self):
        s = G.summarize(self.cards, [0])
        self.assertEqual(s["total_w"], 18.4)
        self.assertEqual(s["on_psu_w"], 18.4)
        self.assertIsNone(G.summarize(self.cards, None)["on_psu_w"])


class TestMonitor(unittest.TestCase):
    def test_refresh_and_failure(self):
        monitor = G.GpuMonitor(selection="1", query=lambda: G.parse_nvidia_smi(CSV))
        self.assertTrue(monitor.refresh())
        snap = monitor.snapshot()
        self.assertTrue(snap["available"])
        self.assertEqual(snap["summary"]["on_psu"], [1])
        self.assertEqual(snap["summary"]["on_psu_w"], 0.0)
        bad = G.GpuMonitor(query=lambda: None)
        for _ in range(3):
            bad.refresh()
        self.assertFalse(bad.snapshot()["available"])

    def test_bad_selection_reported(self):
        monitor = G.GpuMonitor(selection="9", query=lambda: G.parse_nvidia_smi(CSV))
        monitor.refresh()
        snap = monitor.snapshot()
        self.assertIn("unknown GPU", snap["error"])
        self.assertIsNone(snap["summary"]["on_psu"])

    def test_prometheus(self):
        monitor = G.GpuMonitor(selection="0", query=lambda: G.parse_nvidia_smi(CSV))
        monitor.refresh()
        text = G.gpus_to_prometheus(monitor.snapshot())
        self.assertIn('msi_psu_gpu_power_watts{index="0",bus="01:00.0"} 18.35\n', text)
        self.assertIn("msi_psu_gpu_power_total_watts 18.4\n", text)
        self.assertIn("msi_psu_gpu_power_on_psu_watts 18.4\n", text)
        self.assertEqual(G.gpus_to_prometheus({"gpus": []}), "")


class TestRendering(unittest.TestCase):
    def snapshot(self, selection="0"):
        monitor = G.GpuMonitor(selection=selection, query=lambda: G.parse_nvidia_smi(CSV))
        monitor.refresh()
        return monitor.snapshot()

    def test_summary_line_and_box(self):
        sample = {"model": "MEG Ai1300P", "watts_out": 148.0, "nominal_watts": 1300, "layout": "P"}
        snap = self.snapshot()
        short = tui.render(sample, [], None, 120, 24, gpus=snap)
        self.assertEqual(len(short), 24)
        self.assertTrue(all(len(line) == 120 for line in short))
        text = "\n".join(short)
        self.assertIn("on this PSU (GPU 0)", text)
        self.assertIn("other loads", text)
        tall = tui.render(sample, [], None, 120, 40, gpus=snap)
        tall_text = "\n".join(tall)
        self.assertIn("GPUS (card-side readings", tall_text)
        self.assertIn("GPU0  01:00.0", tall_text)

    def test_ascii_and_unconfigured(self):
        sample = {"model": "MEG Ai1300P", "watts_out": 148.0, "layout": "P"}
        snap = self.snapshot()
        "\n".join(tui.render(sample, [], None, 100, 24, ascii_mode=True, gpus=snap)).encode("ascii")
        unset = G.GpuMonitor(query=lambda: G.parse_nvidia_smi(CSV))
        unset.refresh()
        text = "\n".join(tui.render(sample, [], None, 120, 24, gpus=unset.snapshot()))
        self.assertIn("not configured", text)
        self.assertNotIn("other loads", text)


if __name__ == "__main__":
    unittest.main()
