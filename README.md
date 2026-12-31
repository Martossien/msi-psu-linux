# msi-psu-linux

[![CI](https://github.com/Martossien/msi-psu-linux/actions/workflows/ci.yml/badge.svg)](https://github.com/Martossien/msi-psu-linux/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.8%2B-blue.svg)](pyproject.toml)
[![GitHub release](https://img.shields.io/github/v/release/Martossien/msi-psu-linux)](https://github.com/Martossien/msi-psu-linux/releases)

Monitor and control **MSI power supplies with a USB monitoring port** (MEG Ai1300P PCIE5 and
siblings) on Linux, without MSI Center. A daemon, a terminal interface in the spirit of
[`nvtop`](https://github.com/Syllo/nvtop), a command line and Prometheus metrics.
Python standard library only: no dependency, no kernel module.

> Français : suivi et contrôle des alimentations MSI à port micro-USB sous Linux, sans MSI Center.
> Démon systemd, interface terminal type `nvtop`, ligne de commande, métriques Prometheus.
> Chemin de lecture validé sur un MEG Ai1300P PCIE5 réel (voir « Supported models »).

```
 MSI MEG Ai1300P  ·  firmware 1.1  ·  S/N 20250907-00104  ·  daemon source  ·  10:56:57                      last 1 min
┌─ OUTPUT POWER ─────────────────────────────────────────┐ ┌─ OUTPUT POWER (1 min) ──────────────────────────────────┐
│  154.0 W / 1300 W                                      │ │    154 W                                                │
│ █████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  11.8%   │ │                                                       █ │
│ input   177.8 W (estimated)                            │ │                                                       █ │
│ efficiency 86.62 %                                     │ │                                                       █ │
│ mains  220.5 V                                         │ │    160 W                                                │
└────────────────────────────────────────────────────────┘ └─────────────────────────────────────────────────────────┘
┌─ TEMPERATURE ──────────────┐ ┌─ FAN ──────────────────┐ ┌─ RAILS ───────────────────────────────────────────────┐
│  23.0 °C                   │ │     0 RPM  silent      │ │ 12V   12.031 V  11.750 A  141.4 W                      │
│                            │ │ duty   1 %             │ │ 5V     5.039 V   2.125 A   10.7 W                      │
│                            │ │                        │ │ 3.3V   3.336 V   1.062 A    3.5 W                      │
│                            │ │                        │ │ 12V1  █░░░░░░░░░░░░░   3.75 A                        │
│                            │ │                        │ │ 12V2  ██░░░░░░░░░░░░   6.50 A                        │
│                            │ │                        │ │ 12V3  ░░░░░░░░░░░░░░   0.00 A                        │
│                            │ │                        │ │ 12V4  ░░░░░░░░░░░░░░   1.00 A                        │
│                            │ │                        │ │ 12V5  ░░░░░░░░░░░░░░   0.50 A                        │
└────────────────────────────┘ └────────────────────────┘ └───────────────────────────────────────────────────────┘
 ALERTS: none active (18 monitored)
 uptime 0d 00:40:33  ·  q quit  +/− zoom graph  r refresh  ? help
```

## Why

The micro-USB port of these power supplies is a plain USB-HID device. Linux enumerates it
without any driver (`hid-generic`), but the official monitoring software only exists for Windows.
This project provides the Linux equivalent: live telemetry, history, alerts, and opt-in control.

Typical uses: check the real power draw of an AI/inference server at the wall, log power and
temperature during a benchmark, alert on protection trips (OVP, UVP, OCP, OPP, OTP), graph
everything in Grafana.

## Features

| Read (validated on hardware) | Control (implemented from published protocol notes, opt-in) |
|---|---|
| Output power, efficiency, estimated input power, mains voltage | Fan mode: `silent` (auto) or `custom` (fixed duty) |
| Temperature, fan speed and duty, fan mode | Fan stop at low load (`zero-fan`) |
| Voltages and currents: 12V (total and per rail), 5V, 3.3V; per-pin 12V-2x6 currents on TS models | Multi-rail OCP on/off |
| 13 to 18 protection alerts depending on the model | Save settings inside the unit |
| Model, firmware, serial number, uptime counters | |

- `msi-psu daemon`: systemd service; polls the unit, keeps one hour of samples, serves a JSON
  API over a Unix socket and `/metrics` over HTTP. **It is the only process touching the device.**
- `msi-psu tui`: full-screen terminal interface, works over SSH, no root needed (queries the daemon).
- `msi-psu status | info | history | watch | log | prometheus | raw`: scripting-friendly (JSON, CSV).
- `msi-psu fan | zero-fan | multirail | save`: dry run by default; a write is only sent with `--yes`,
  to a daemon started with `--allow-write`, from a root client.

## Supported models

| Model | USB VID:PID | Layout | Nominal | Status |
|---|---|---|---|---|
| MEG Ai1300P PCIE5 | `0db0:56d4` | P | 1300 W | **read path validated on hardware** (firmware 1.1) |
| MEG Ai1000P PCIE5 | `0db0:e749` | P | 1000 W | same layout as the Ai1300P, per published notes; untested |
| MEG Ai1600T | `0db0:c9eb` | T | 1600 W | layout from published notes; untested |
| MPG Ai1300TS PCIE5 | `0db0:aa6f` | TS | 1300 W | layout from published notes; untested (adds per-pin 12V-2x6 currents) |
| MPG Ai1600TS PCIE5 | `0db0:808c` | TS | 1600 W | untested |

Other MSI power supplies without a USB port are not concerned. **Not affiliated with MSI.**

## Install

Requirements:

- Linux with systemd and udev (tested on Fedora 42; CI runs the test suite on Ubuntu 24.04).
- Python 3.8 or later with its standard `venv` and `curses` modules. On Debian/Ubuntu, install
  `python3-venv` (and `python3-curses` if the module is missing). The installer checks this and stops
  with a message otherwise.
- `root` for the system install, and network access once while `pip` builds the package (it downloads
  the build toolchain). No network access is needed afterwards.
- A supported power supply connected to a USB port of the machine (directly or through a hub; behind a
  USB sharing switch, the switch must route it to this machine).

What is **not** needed: no kernel module, no kernel headers, no `pip` package from PyPI at run time,
no change to the system Python or to other Python environments.

### From this repository (recommended: daemon + command for every user)

```bash
git clone https://github.com/Martossien/msi-psu-linux.git
cd msi-psu-linux
sudo ./scripts/install-systemd.sh
msi-psu status
msi-psu tui
```

The installer is idempotent: re-running it upgrades the installed copy. It installs the committed
state of the checkout (`git archive HEAD`), or the working tree when it holds uncommitted changes, and
leaves the checkout itself untouched. It creates:

| What | Where |
|---|---|
| isolated virtualenv (no impact on system Python or other projects) | `/opt/msi-psu` |
| command, usable by every user (queries the daemon through its socket) | `/usr/local/bin/msi-psu` |
| dedicated system user `msi-psu` (the daemon never runs as root) | — |
| udev rule granting the power supply to that user | `/etc/udev/rules.d/70-msi-psu.rules` |
| hardened systemd unit, enabled at boot | `/etc/systemd/system/msi-psu.service` |

Rollback: `sudo ./scripts/uninstall-systemd.sh`.

### For a single user (no daemon)

```bash
pipx install git+https://github.com/Martossien/msi-psu-linux.git
sudo msi-psu status          # direct mode needs root, or a udev rule granting your user the device
```

### From sources without installing

```bash
PYTHONPATH=src python3 -m msi_psu status
```

## Usage

```
msi-psu [--socket PATH] [--device NODE] [--direct | --daemon] COMMAND
```

| Command | Description |
|---|---|
| `status [--json] [--info]` | one complete reading (human readable or JSON) |
| `info [--json]` | model, firmware, serial number |
| `history [-n SECONDS] [--json]` | recorded output power and temperature |
| `watch [-i SECONDS]` | one refreshed line until Ctrl-C |
| `tui [--ascii]` | full-screen interface; `q` quit, `+`/`-` zoom the graph (1 min / 5 min / 15 min) |
| `log [-i SECONDS] [-o FILE] [-c COUNT]` | CSV log, e.g. during a benchmark |
| `prometheus [-o FILE]` | Prometheus exposition (textfile collector) |
| `gpus [--json]` | graphics card readings from `nvidia-smi` and the subtotal wired to this unit |
| `raw OPCODE REG` | raw register read in hex (`fa` or `51` only) |
| `daemon [...]` | run the service (started by systemd in the recommended setup) |
| `fan --mode silent\|custom [--duty N] [--save] [--yes]` | change the fan mode |
| `zero-fan on\|off [--yes]`, `multirail on\|off [--yes]`, `save [--yes]` | other settings |
| `version` | — |

Clients use the daemon when it runs, and fall back to direct device access otherwise
(`--daemon` or `--direct` forces one path). Exit codes: `0` ok, `1` error, `2` usage,
`3` control command in dry run, `4` no data (device absent or unreachable).

Examples:

```bash
msi-psu status --json | jq .watts_out
msi-psu log -i 1 -o bench.csv            # then Ctrl-C
msi-psu tui                              # over SSH, as a normal user
curl -s http://127.0.0.1:9460/metrics | grep msi_psu_watts_out
```

### Control commands: read this first

- Control is **off by default**, at two levels. The daemon must be started with `--allow-write`
  (`systemctl edit msi-psu`, then `[Service]` / `Environment=MSI_PSU_ALLOW_WRITE=1`), **and** the
  client must run as root (`sudo msi-psu fan ...`). Without `--yes` the command is a dry run.
- An Ai1300P is reported to accept fan modes `1` (silent) and `3` (custom) and to reject the others
  with `0xFE`. The tool reports the unit's answer and never prints "accepted" on a rejection.
- Without `--save`, a setting is applied but not persisted. To restore the default:
  `sudo msi-psu fan --mode silent --yes`.
- **No write command has been executed on hardware by this project yet.** Test without `--save`,
  with `msi-psu tui` open in a second terminal.

## Graphics cards (optional)

The daemon also reads every NVIDIA card through `nvidia-smi` (power draw and limit, temperature,
utilization, PCIe address). Two things to keep in mind:

- These are **card-side readings**; the power supply only measures its own total output.
- With several power supplies in one machine, only you know which cards are wired to this one.
  Tell the daemon: `sudo systemctl edit msi-psu`, then `[Service]` / `Environment=MSI_PSU_GPUS=0,3`
  (indexes from `msi-psu gpus`, or PCIe addresses such as `01:00.0`; `all`, `none`). The interface
  then shows the subtotal of these cards next to the output of the power supply, and the remainder
  drawn by everything else. Without this setting every card is listed, without attribution.

```bash
msi-psu gpus            # one line per card, plus the subtotal wired to this unit
```

Prometheus: `msi_psu_gpu_power_watts{index,bus}`, `msi_psu_gpu_temperature_celsius`,
`msi_psu_gpu_utilization_percent`, `msi_psu_gpu_power_total_watts`, `msi_psu_gpu_power_on_psu_watts`.
Without `nvidia-smi` (or without permission on the NVIDIA devices) the feature simply stays empty.

## Daemon API

The daemon listens on `/run/msi-psu/msi-psu.sock` (Unix socket, mode 0666: every local user may
read telemetry). Requests and replies are single lines of JSON; the reply carries `"api": 1`.

```bash
printf '{"cmd":"status"}\n' | socat - UNIX-CONNECT:/run/msi-psu/msi-psu.sock
```

| Request | Reply `data` |
|---|---|
| `{"cmd":"ping"}` | api version, daemon version and uptime, polling interval, `allow_write` |
| `{"cmd":"status"}` | latest sample (or `null` when stale), its age, error counters |
| `{"cmd":"history","seconds":60}` | points `{t, watts, temperature_c}` |
| `{"cmd":"stats"}` | 1 min / 5 min / 15 min averages and maxima |
| `{"cmd":"info"}` | model, firmware, serial, layout |
| `{"cmd":"read","reg":"e0"}` | raw payload of a read-only register |
| `{"cmd":"fan","mode":"custom","duty":40,"save":false}` | `accepted` (root + `--allow-write` only) |
| `{"cmd":"zero_fan","enable":true}`, `{"cmd":"multirail","enable":true}`, `{"cmd":"save"}` | `accepted` |

HTTP (bound to `127.0.0.1:9460` by default): `/metrics`, `/status.json`, `/healthz`.
Details and the sample schema: [docs/DAEMON_API.md](docs/DAEMON_API.md).

## Prometheus and Grafana

```yaml
scrape_configs:
  - job_name: msi-psu
    static_configs: [{ targets: ["127.0.0.1:9460"] }]
```

Metrics: `msi_psu_watts_out`, `msi_psu_watts_in_est`, `msi_psu_efficiency_percent`,
`msi_psu_temperature_celsius`, `msi_psu_fan_rpm`, `msi_psu_input_voltage_volts`,
`msi_psu_rail_voltage_volts{rail}`, `msi_psu_rail_current_amps{rail}`,
`msi_psu_watts_out_avg{window}` / `_max{window}`, `msi_psu_alert_active{alert}`,
`msi_psu_up`, `msi_psu_poll_errors_total`… See [examples/](examples) for a scrape config and a
Grafana dashboard.

## Security model

- The daemon runs as the unprivileged user `msi-psu` and is the only process with access to
  `/dev/hidrawN`. The unit is sandboxed (`ProtectSystem=strict`, `PrivateDevices`, no capabilities…).
- Reading the socket needs no privilege. A control request must come from UID 0 **and** the daemon
  must have been started with `--allow-write`; otherwise it is refused with `"code":"forbidden"`.
- HTTP binds to the loopback interface only.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `no supported MSI power supply found` | The unit is not visible: check `lsusb` for `0db0:56d4`. If it sits behind a USB sharing switch, make sure the switch routes it to this machine. |
| `permission denied on /dev/hidrawN` | Direct mode without the udev rule: run the installer, or use `sudo`. |
| `daemon unavailable and direct access failed` | The daemon is not running (`systemctl status msi-psu`) and direct access is not permitted. |
| Reads fail with `no reply` | Another tool is polling at the same time, or `usbhid-dump` is running: it detaches the kernel driver while it works. Stop it and retry. |
| Control answers `forbidden` | Daemon started without `--allow-write` (see above) or client not root. |
| `no supported MSI power supply` after a system upgrade of Python | The virtualenv in `/opt/msi-psu` was built with the previous Python. Re-run `sudo ./scripts/install-systemd.sh` (or first the uninstall script). |

## Development

```bash
pip install -e .[dev]
ruff check src tests
python -m unittest discover -s tests -t .
```

The test suite replays frames captured on a real unit and simulates the device, the daemon, the socket
and the HTTP endpoints. Contributions are welcome: open an issue first for new models, with the output
of `sudo msi-psu raw fa 51`, `sudo msi-psu raw 51 e0` and `lsusb`.

## Protocol and credits

The protocol was reverse-engineered by the community and independently re-verified on hardware for
this project. Full description with captured frames: [docs/PROTOCOL.md](docs/PROTOCOL.md). This
project is an independent implementation and contains no code from the projects below, which
documented the protocol:

- [JackDoan/msi-psu](https://github.com/JackDoan/msi-psu): Linux kernel module derived from the in-tree Corsair drivers.
- [onlyjco/msi-psu-tool](https://github.com/onlyjco/msi-psu-tool): static analysis of MSI's `API_Power Supply Unit.dll`, verified on an Ai1300P.
- [T910317/msi-psu-reader](https://github.com/T910317/msi-psu-reader) and [LexYoung2005/msi-psu-monitor](https://github.com/LexYoung2005/msi-psu-monitor) (Ai1300TS layout notes).

## License

[MIT](LICENSE)
