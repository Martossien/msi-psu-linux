"""End-to-end command line tests against a simulated source."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

from msi_psu import cli
from tests.test_device import FakePsu


class FakeSource:
    kind = "fake"

    def __init__(self):
        self.psu = FakePsu().open()

    def status(self):
        return self.psu.sample()

    def history(self, seconds):
        return [{"t": 1.0, "watts": 178.0, "temperature_c": 21.0}]

    def info(self):
        return self.psu.info()

    def gpus(self):
        return {"gpus": [], "summary": {"count": 0, "total_w": 0, "on_psu": None, "on_psu_w": None},
                "available": False, "error": None}

    def close(self):
        pass


class TestCli(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch.object(cli, "open_source", return_value=FakeSource()), redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_status_json(self):
        code, out = self.run_cli("status", "--json", "--info")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertAlmostEqual(data["watts_out"], 178.0)
        self.assertEqual(data["identity"]["serial"], "20250907-00104")

    def test_status_text(self):
        code, out = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("Output power   :   178.0 W", out)
        self.assertIn("12V1 4.75 A", out)

    def test_info_and_history(self):
        code, out = self.run_cli("info")
        self.assertEqual(code, 0)
        self.assertIn("serial", out)
        code, out = self.run_cli("history", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["watts"], 178.0)

    def test_log_csv(self):
        with mock.patch.object(cli, "open_source", return_value=FakeSource()):
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["log", "-c", "2", "-o", "-"])
        self.assertEqual(code, 0)
        rows = out.getvalue().strip().splitlines()
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0].split(",")), len(cli.CSV_COLUMNS))

    def test_prometheus_direct(self):
        with mock.patch.object(cli, "daemon_available", return_value=False):
            code, out = self.run_cli("prometheus")
        self.assertEqual(code, 0)
        self.assertIn("msi_psu_watts_out 178.0", out)

    def test_control_dry_run_never_writes(self):
        for argv in (["fan", "--mode", "custom", "--duty", "40"], ["zero-fan", "off"], ["multirail", "on"], ["save"]):
            code, out = self.run_cli(*argv)
            self.assertEqual(code, cli.EXIT_NOT_CONFIRMED, argv)

    def test_raw_write_opcode_refused(self):
        code, out = self.run_cli("raw", "50", "41")
        self.assertEqual(code, cli.EXIT_USAGE)

    def test_cli_parser_accepts_common_options_after_command(self):
        parser = cli.build_parser()
        args = parser.parse_args(["status", "--socket", "/tmp/x.sock"])
        self.assertEqual(args.socket, "/tmp/x.sock")
        self.assertEqual(args.mode, "auto")
        args = parser.parse_args(["--socket", "/tmp/y.sock", "status"])
        self.assertEqual(args.socket, "/tmp/y.sock")
        self.assertEqual(parser.parse_args(["status"]).mode, "auto")
        self.assertEqual(parser.parse_args(["status", "--direct"]).mode, "direct")

    def test_tui_wiring(self):
        import inspect

        from msi_psu import tui
        signature = inspect.signature(tui.run).parameters
        self.assertIn("refresh", signature)
        fake_source = mock.patch.object(cli, "open_source", return_value=FakeSource())
        fake_run = mock.patch("msi_psu.tui.run", return_value=0)
        with fake_source, fake_run as run:
            code = cli.main(["tui"])
        self.assertEqual(code, 0)
        self.assertIn("refresh", run.call_args.kwargs)
        self.assertIn("ascii_mode", run.call_args.kwargs)

    def test_version(self):
        code, out = self.run_cli("version")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), cli.__version__)


if __name__ == "__main__":
    unittest.main()
