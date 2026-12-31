# Changelog

All notable changes to this project are documented in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the versioning follows
[SemVer](https://semver.org/).

## [1.1.0] - 2026-12-31

### Added
- Graphics card readings through `nvidia-smi`: `msi-psu gpus`, a card box in the terminal interface,
  `msi_psu_gpu_*` metrics. The list of cards wired to the monitored power supply is a user setting
  (`MSI_PSU_GPUS`, or `--psu-gpus`), giving a subtotal next to the output of the unit.

## [1.0.0] - 2026-12-31

### Added
- Daemon (`msi-psu daemon`) polling the power supply at a fixed period, keeping an hour of
  samples, serving a JSON API over a Unix socket and Prometheus `/metrics` over HTTP.
- Terminal interface (`msi-psu tui`) in the spirit of nvtop: output power gauge, power
  history graph (1 min / 5 min / 15 min), temperature, fan, per-rail voltages and currents,
  protection alerts, uptime.
- Command line: `status`, `info`, `history`, `watch`, `log` (CSV), `prometheus`, `raw`, `version`.
- Control commands (`fan`, `zero-fan`, `multirail`, `save`): dry run by default, root-only
  through the daemon, refused unless the daemon was started with `--allow-write`.
- System installer (`scripts/install-systemd.sh`): isolated virtualenv in `/opt/msi-psu`,
  dedicated system user, udev rule, hardened systemd unit; matching uninstall script.
- Protocol documentation (`docs/PROTOCOL.md`) with frames captured on a real unit.

### Validation
- Read path validated on real hardware: MSI MEG Ai1300P PCIE5, VID 0x0DB0 / PID 0x56D4,
  firmware 1.1. The layouts of the other supported models come from published protocol
  notes and have not been verified by this project on hardware.
- Write commands were not executed on hardware for this release.
