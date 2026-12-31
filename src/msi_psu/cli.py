"""Command line entry point: `msi-psu`."""
from __future__ import annotations

import argparse
import csv
import json
import os
import signal
import sys
import time
from typing import List, Optional

from . import __version__
from . import protocol as P
from .client import ClientError, DaemonClient, daemon_available, open_source
from .device import DeviceError, MsiPsu
from .service import DEFAULT_HTTP_BIND, DEFAULT_HTTP_PORT, DEFAULT_SOCKET, Daemon

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NOT_CONFIRMED, EXIT_NO_DATA = 0, 1, 2, 3, 4


def _fail(msg: str, code: int = EXIT_ERROR) -> int:
    print(f"msi-psu: {msg}", file=sys.stderr)
    return code


def _round(obj):
    if isinstance(obj, float):
        return round(obj, 4)
    if isinstance(obj, dict):
        return {k: _round(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round(v) for v in obj]
    return obj


def _emit(obj, as_json: bool) -> None:
    print(json.dumps(_round(obj)) if as_json else obj)


# --------------------------------------------------------------------------- formatting

def format_status(s: dict, info: Optional[dict] = None) -> str:
    r = s.get("rails", {})
    lines = [f"Model          : {s.get('model', '?')}  (PID {s.get('pid', '?')}, layout {s.get('layout', '?')}, "
             f"{s.get('nominal_watts', '?')} W nominal)"]
    lines.append(f"Output power   : {s.get('watts_out', 0):7.1f} W    Input (est.): {s.get('watts_in_est') or 'n/a'} W"
                 f"    Efficiency: {s.get('efficiency_percent', 0):6.2f} %    Mains: {s.get('vin_v') or 0:.1f} V")
    lines.append(f"Temperature    : {s.get('temperature_c', 0):6.1f} °C    Fan: {s.get('fan_rpm', 0):5d} RPM  "
                 f"mode {s.get('fan_mode_name', '?')}  duty {s.get('fan_duty_percent', 'n/a')} %")
    for name in ("12v", "5v", "3v3"):
        if name in r:
            rail = r[name]
            volts = f"{rail['volts']:.3f} V" if rail.get("volts") is not None else "n/a"
            lines.append(f"{name.upper() + ' rail':15s}: {volts:>10}  {rail['amps']:7.3f} A"
                         + (f"  ({rail['volts'] * rail['amps']:6.1f} W)" if rail.get("volts") is not None else ""))
    rails12 = [f"12V{i} {r[f'12v{i}']['amps']:.2f} A" for i in range(1, 6) if f"12v{i}" in r]
    if rails12:
        lines.append("12V rails      : " + " | ".join(rails12))
    if s.get("pins_12v2x6"):
        lines.append("12V-2x6 pins   : " + " ".join(f"{a:.2f}" for a in s["pins_12v2x6"]))
    alerts = s.get("alerts_active") or []
    lines.append("Alerts         : " + ("none active" if not alerts else "ACTIVE -> " + ", ".join(alerts))
                 + f" ({len(P.alert_names(s.get('layout', 'P')))} monitored)")
    mr = s.get("multirail")
    lines.append(f"Multi-rail OCP : {'unknown' if mr is None else ('enabled' if mr else 'disabled')}"
                 f"    Uptime: {P.format_duration(s.get('uptime_s'))}"
                 f"    Total (firmware): {P.format_duration(s.get('uptime_total_s'))}")
    if info:
        lines.append(f"Serial         : {info.get('serial', '?')}    Firmware: {info.get('revision', '?')}")
    return "\n".join(lines)


def csv_row(s: dict) -> list:
    r = s.get("rails", {})
    row = [time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(s.get("time", time.time()))),
           s.get("watts_out"), s.get("watts_in_est"), s.get("efficiency_percent"), s.get("temperature_c"),
           s.get("fan_rpm"), s.get("fan_duty_percent"), s.get("vin_v")]
    for name in ("12v", "5v", "3v3"):
        rail = r.get(name, {})
        row += [rail.get("volts"), rail.get("amps")]
    row += [r.get(f"12v{i}", {}).get("amps") for i in range(1, 6)]
    row.append("" if s.get("multirail") is None else int(s["multirail"]))
    row.append("|".join(s.get("alerts_active") or []))
    return row


CSV_COLUMNS = ["timestamp", "watts_out", "watts_in_est", "efficiency_percent", "temperature_c", "fan_rpm",
               "fan_duty_percent", "vin_v", "v12", "i12", "v5", "i5", "v33", "i33",
               "i12v1", "i12v2", "i12v3", "i12v4", "i12v5", "multirail", "alerts_active"]


def format_history(points: List[dict], as_json: bool) -> None:
    if as_json:
        _emit(points, True)
        return
    for p in points:
        print(f"{p['t']:8.1f}s  {p.get('watts') or 0:7.1f} W  {p.get('temperature_c') or 0:5.1f} °C")


# --------------------------------------------------------------------------- commands

def gpu_summary_line(summary: dict) -> str:
    line = f"GPUs           : {summary['count']} cards, {summary['total_w']} W (card-side readings)"
    if summary.get("on_psu") is not None:
        names = ", ".join(map(str, summary["on_psu"])) or "none"
        line += f"; wired to this power supply (GPU {names}): {summary['on_psu_w']} W"
    return line


def cmd_gpus(args) -> int:
    src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
    try:
        snap = src.gpus()
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)
    if args.json:
        _emit(snap, True)
        return EXIT_OK
    if not snap.get("gpus"):
        return _fail(f"no graphics card reading: {snap.get('error') or 'nvidia-smi unavailable'}", EXIT_NO_DATA)
    for g in snap["gpus"]:
        print(f"GPU{g['index']:<2} {g['bus']:<12} {g['name']:<16} {g['power_w']:7.1f} W / {g['power_limit_w']:6.1f} W"
              f"  {g['temperature_c']:3.0f} °C  {g['utilization_percent']:3.0f} %")
    print(gpu_summary_line(snap["summary"]))
    return EXIT_OK


def cmd_status(args) -> int:
    src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
    try:
        s = src.status()
        info = src.info() if args.info else None
        if args.json:
            out = dict(s)
            out["gpus"] = src.gpus()
            if info:
                out["identity"] = info
            _emit(out, True)
        else:
            print(format_status(s, info))
            snap = src.gpus()
            if snap.get("gpus"):
                print(gpu_summary_line(snap["summary"]))
        return EXIT_OK
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)


def cmd_info(args) -> int:
    src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
    try:
        _emit(src.info() or {}, args.json)
        return EXIT_OK
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)


def cmd_history(args) -> int:
    src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
    try:
        format_history(src.history(args.seconds), args.json)
        return EXIT_OK
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)


def cmd_watch(args) -> int:
    src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
    try:
        while True:
            t0 = time.monotonic()
            s = src.status()
            r = s.get("rails", {})
            alerts = "" if not s.get("alerts_active") else "  !! " + ",".join(s["alerts_active"])
            line = (f"{time.strftime('%H:%M:%S')}  {s.get('watts_out', 0):6.1f} W  "
                    f"in {s.get('watts_in_est') or 0:6.1f} W  "
                    f"{s.get('efficiency_percent', 0):5.2f} %  {s.get('temperature_c', 0):5.1f} °C  "
                    f"fan {s.get('fan_rpm', 0):4d} rpm  12V {r.get('12v', {}).get('volts') or 0:.2f} V "
                    f"{r.get('12v', {}).get('amps') or 0:6.2f} A  5V {r.get('5v', {}).get('amps') or 0:5.2f} A  "
                    f"3.3V {r.get('3v3', {}).get('amps') or 0:4.2f} A  Vin {s.get('vin_v') or 0:3.0f} V{alerts}")
            print(f"\r\033[K{line}", end="", flush=True)
            time.sleep(max(0.0, args.interval - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        print("\n", file=sys.stderr)
        return EXIT_OK
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)


def cmd_log(args) -> int:
    stop = {"flag": False}

    def _stop(signum, frame):
        stop["flag"] = True
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _stop)
    src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
    out = sys.stdout if args.output == "-" else open(args.output, "a", newline="", buffering=1)
    writer = csv.writer(out)
    if args.output != "-" and out.tell() == 0:
        writer.writerow(CSV_COLUMNS)
    n = 0
    try:
        while not stop["flag"] and (args.count is None or n < args.count):
            t0 = time.monotonic()
            writer.writerow(csv_row(src.status()))
            n += 1
            time.sleep(max(0.0, args.interval - (time.monotonic() - t0)))
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)
    finally:
        src.close()
        if out is not sys.stdout:
            out.close()
    print(f"{n} rows written to {args.output}", file=sys.stderr)
    return EXIT_OK


def cmd_prometheus(args) -> int:
    if args.mode != "direct" and daemon_available(args.socket):
        text = _http_get_metrics(args) or ""
    else:
        src = open_source("direct", args.socket, args.device)
        try:
            text = P.to_prometheus(src.status())
        finally:
            src.close()
    if not text:
        return _fail("no metrics", EXIT_NO_DATA)
    if args.output == "-":
        sys.stdout.write(text)
    else:
        tmp = args.output + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, args.output)
    return EXIT_OK


def _http_get_metrics(args) -> Optional[str]:
    import urllib.request
    url = f"http://{args.http_bind}:{args.http_port}/metrics"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.read().decode("utf-8")
    except OSError:
        return None


def cmd_tui(args) -> int:
    from .tui import run
    ascii_mode = args.ascii or not _utf8_terminal()
    try:
        src = open_source(args.mode, args.socket, args.device, psu_gpus=args.psu_gpus)
        return run(src, refresh=0.5, ascii_mode=ascii_mode)
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)


def _utf8_terminal() -> bool:
    enc = (sys.stdout.encoding or "").lower().replace("-", "")
    return enc in ("utf8", "utf16", "utf32")


def cmd_daemon(args) -> int:
    import logging
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    allow_write = args.allow_write or os.environ.get("MSI_PSU_ALLOW_WRITE") == "1"
    d = Daemon(device=args.device, interval=args.interval, socket_path=args.socket,
               http_bind=None if args.no_http else args.http_bind, http_port=args.http_port,
               allow_write=allow_write, history_seconds=args.history, psu_gpus=args.psu_gpus)
    if allow_write:
        import logging as _l
        _l.getLogger("msi_psu.daemon").warning("write commands are ENABLED for root clients")
    signal.signal(signal.SIGTERM, lambda *_: d.stop())
    d.run()
    return EXIT_OK


def cmd_raw(args) -> int:
    op = int(args.opcode, 16)
    if op not in (P.OP_HANDSHAKE, P.OP_READ):
        return _fail("raw accepts read opcodes only (fa, 51)", EXIT_USAGE)
    try:
        reg = int(args.reg, 16)
    except ValueError:
        return _fail("register must be hexadecimal", EXIT_USAGE)
    if args.mode != "direct" and daemon_available(args.socket):
        try:
            print(DaemonClient(args.socket).read(reg))
            return EXIT_OK
        except ClientError:
            pass
    try:
        with MsiPsu(device=args.device) as psu:
            frame = psu.transact(op, reg)
            print(frame.hex(" "))
            return EXIT_OK
    except (DeviceError, P.ProtocolError, OSError) as e:
        return _fail(str(e))


def _control(args, name: str, describe: str, **kwargs) -> int:
    if not args.yes:
        print(f"msi-psu: dry run, nothing sent ({describe}). Add --yes to execute.", file=sys.stderr)
        return EXIT_NOT_CONFIRMED
    if args.mode != "direct" and daemon_available(args.socket):
        try:
            accepted = DaemonClient(args.socket).control(name, **kwargs)
            print("accepted" if accepted else "rejected by the power supply (0xFE), setting unchanged")
            return EXIT_OK if accepted else EXIT_ERROR
        except ClientError as e:
            return _fail(str(e) + "  (hint: start the daemon with --allow-write, or run with sudo / --direct)")
    if os.geteuid() != 0 and not args.force:
        return _fail("control needs root (or write permission on /dev/hidrawN): use sudo or --direct with --force")
    try:
        with MsiPsu(device=args.device, allow_write=True) as psu:
            fn = {"fan": lambda: psu.set_fan(P.FAN_SILENT if kwargs.get("mode") == "silent" else P.FAN_CUSTOM,
                                             kwargs.get("duty", 0), kwargs.get("save", False)),
                  "zero_fan": lambda: psu.set_zero_fan(kwargs["enable"]),
                  "multirail": lambda: psu.set_multirail(kwargs["enable"]),
                  "save": lambda: psu.save_settings()}[name]
            accepted = fn()
            print("accepted" if accepted else "rejected by the power supply (0xFE), setting unchanged")
            return EXIT_OK if accepted else EXIT_ERROR
    except (DeviceError, P.ProtocolError, OSError) as e:
        return _fail(str(e))


def cmd_fan(args) -> int:
    return _control(args, "fan", f"fan mode {args.mode}, duty {args.duty}, save={args.save}",
                    mode=args.mode, duty=args.duty, save=args.save)


def cmd_zero_fan(args) -> int:
    enable = args.state == "on"
    return _control(args, "zero_fan", f"zero fan {args.state}", enable=enable)


def cmd_multirail(args) -> int:
    enable = args.state == "on"
    return _control(args, "multirail", f"multi-rail OCP {args.state}", enable=enable)


def cmd_save(args) -> int:
    return _control(args, "save", "save settings (50 F1)")


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    def common(suppress: bool) -> argparse.ArgumentParser:
        """Options shared by the main parser and every sub-command (usable before or after the command)."""
        d = argparse.SUPPRESS if suppress else None
        c = argparse.ArgumentParser(add_help=False)
        c.add_argument("--socket", default=argparse.SUPPRESS if suppress else DEFAULT_SOCKET,
                       help="daemon socket path (default /run/msi-psu/msi-psu.sock)")
        c.add_argument("--device", default=d,
                       help="hidraw node to use in direct mode (default: auto-detect by VID/PID)")
        c.add_argument("--psu-gpus", default=argparse.SUPPRESS if suppress else None, metavar="LIST",
                       help="graphics cards wired to this power supply: indexes or PCIe addresses, e.g. 0,3 "
                            "('all' or 'none'); default: the MSI_PSU_GPUS environment variable")
        mode_default = argparse.SUPPRESS if suppress else "auto"
        mode = c.add_mutually_exclusive_group()
        mode.add_argument("--direct", dest="mode", action="store_const", const="direct", default=mode_default,
                          help="bypass the daemon and talk to the device directly")
        mode.add_argument("--daemon", dest="mode", action="store_const", const="daemon", default=mode_default,
                          help="fail instead of falling back to direct mode when the daemon is not running")
        c.add_argument("-v", "--verbose", action="count", default=argparse.SUPPRESS if suppress else 0,
                       help="debug logging")
        return c

    p = argparse.ArgumentParser(prog="msi-psu", parents=[common(False)],
                                description="Monitor and control MSI power supplies with a USB-HID interface "
                                            "(MEG Ai1300P PCIE5 and siblings) on Linux.")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(name, help_, func, **kw):
        s = sub.add_parser(name, help=help_, description=help_, parents=[common(True)], **kw)
        s.set_defaults(func=func)
        return s

    s = add("status", "one complete reading (default command)", cmd_status)
    s.add_argument("--json", action="store_true", help="JSON output")
    s.add_argument("--info", action="store_true", help="include identity (serial, firmware)")

    s = add("gpus", "graphics card readings from nvidia-smi (power, temperature, utilization)", cmd_gpus)
    s.add_argument("--json", action="store_true", help="JSON output")

    s = add("info", "identity of the power supply (model, firmware, serial)", cmd_info)
    s.add_argument("--json", action="store_true", help="JSON output")

    s = add("history", "recorded output power and temperature (daemon buffer, or this session in direct mode)",
            cmd_history)
    s.add_argument("-n", "--seconds", type=float, default=60, help="time span (default 60 s)")
    s.add_argument("--json", action="store_true", help="JSON output")

    s = add("watch", "one refreshed line until Ctrl-C", cmd_watch)
    s.add_argument("-i", "--interval", type=float, default=1.0, help="period in seconds (default 1)")

    s = add("tui", "full-screen terminal interface (nvtop-like)", cmd_tui)
    s.add_argument("--ascii", action="store_true", help="ASCII drawing instead of Unicode blocks")

    s = add("log", "CSV log (power, temperatures, currents) - useful during benchmarks", cmd_log)
    s.add_argument("-i", "--interval", type=float, default=1.0, help="period in seconds (default 1)")
    s.add_argument("-o", "--output", default="msi-psu.csv", help="output file (appended) or - for stdout")
    s.add_argument("-c", "--count", type=int, default=None, help="number of rows (default: until Ctrl-C)")

    s = add("prometheus", "Prometheus exposition (from the daemon when running, else direct)", cmd_prometheus)
    s.add_argument("-o", "--output", default="-", help="file (atomic write) or - for stdout")
    s.add_argument("--http-bind", default=DEFAULT_HTTP_BIND, help="daemon HTTP address")
    s.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help="daemon HTTP port")

    s = add("daemon", "run the service (poll the device, serve the socket and /metrics)", cmd_daemon)
    s.add_argument("-i", "--interval", type=float, default=1.0, help="polling period in seconds (default 1)")
    s.add_argument("--http-bind", default=DEFAULT_HTTP_BIND, help="HTTP bind address (default 127.0.0.1)")
    s.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP port (default 9460)")
    s.add_argument("--no-http", action="store_true", help="disable the HTTP endpoint")
    s.add_argument("--allow-write", action="store_true",
                   help="accept control commands from root clients (off by default)")
    s.add_argument("--history", type=int, default=3600, help="seconds of samples kept for graphs (default 3600)")

    s = add("raw", "raw register read (hex), read opcodes only", cmd_raw)
    s.add_argument("opcode", help="fa or 51")
    s.add_argument("reg", help="register, e.g. e0")

    s = add("fan", "CHANGE the fan mode (write 50 41): silent or custom duty", cmd_fan)
    s.add_argument("--mode", choices=["silent", "custom"], required=True)
    s.add_argument("--duty", type=int, default=0, help="custom duty in %% (0-100)")
    s.add_argument("--save", action="store_true", help="persist the setting inside the unit (50 F1)")
    s.add_argument("--yes", action="store_true", help="really send the command (dry run otherwise)")

    s = add("zero-fan", "enable/disable the fan stop at low load (write 50 43)", cmd_zero_fan)
    s.add_argument("state", choices=["on", "off"])
    s.add_argument("--yes", action="store_true", help="really send the command (dry run otherwise)")

    s = add("multirail", "enable/disable the multi-rail OCP (write 50 C0)", cmd_multirail)
    s.add_argument("state", choices=["on", "off"])
    s.add_argument("--yes", action="store_true", help="really send the command (dry run otherwise)")

    s = add("save", "persist the current settings inside the unit (write 50 F1)", cmd_save)
    s.add_argument("--yes", action="store_true", help="really send the command (dry run otherwise)")

    s = add("version", "print the version", lambda a: (print(__version__), EXIT_OK)[1])
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv or ["status"])
    args.force = False
    try:
        return args.func(args)
    except ClientError as e:
        return _fail(str(e), EXIT_NO_DATA)
    except DeviceError as e:
        return _fail(str(e), EXIT_NO_DATA)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
