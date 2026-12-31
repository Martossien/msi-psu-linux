#!/usr/bin/env bash
# Removes everything scripts/install-systemd.sh installed. Keeps the power supply settings untouched.
set -euo pipefail

PREFIX="${PREFIX:-/opt/msi-psu}"
SERVICE_USER="msi-psu"

log() { printf '\033[1;34m[msi-psu]\033[0m %s\n' "$*"; }
[[ $EUID -eq 0 ]] || { echo "run as root: sudo $0" >&2; exit 1; }

log "stopping and disabling the service"
systemctl disable --now msi-psu.service 2>/dev/null || true
rm -f /etc/systemd/system/msi-psu.service
systemctl daemon-reload
systemctl reset-failed msi-psu.service 2>/dev/null || true

log "removing the udev rule"
rm -f /etc/udev/rules.d/70-msi-psu.rules
udevadm control --reload
for node in /sys/class/hidraw/hidraw*; do
    [[ -e $node/device/uevent ]] || continue
    if grep -q '00000DB0' "$node/device/uevent" 2>/dev/null; then
        dev="/dev/$(basename "$node")"
        [[ -e $dev ]] && chown root:root "$dev" && chmod 600 "$dev"   # back to the kernel default
    fi
done
udevadm trigger --subsystem-match=hidraw --action=change 2>/dev/null || true

log "removing $PREFIX, the command symlink and the system user"
rm -f /usr/local/bin/msi-psu /usr/share/bash-completion/completions/msi-psu
rm -rf "$PREFIX"
if getent passwd "$SERVICE_USER" >/dev/null; then userdel "$SERVICE_USER" 2>/dev/null || true; fi
if getent group "$SERVICE_USER" >/dev/null; then groupdel "$SERVICE_USER" 2>/dev/null || true; fi
log "done"