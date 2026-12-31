#!/usr/bin/env bash
# System-wide installation of msi-psu-linux:
#   1. dedicated system user and group "msi-psu" (the daemon never runs as root)
#   2. isolated virtualenv in /opt/msi-psu, command symlinked in /usr/local/bin
#   3. udev rule granting the power supply to that user
#   4. hardened systemd unit, enabled and started
#
# Idempotent: re-running upgrades the installed copy and leaves the other steps untouched.
# Rollback: scripts/uninstall-systemd.sh
#
# Environment overrides:
#   MSI_PSU_SOURCE   package source (default: this git checkout); e.g. "git+https://github.com/Martossien/msi-psu-linux.git"
#   PREFIX           install prefix (default /opt/msi-psu)
#   PYTHON           Python 3 interpreter used to create the virtualenv (default python3)
# Network access is needed once, while pip installs the package (it downloads the build toolchain).
set -euo pipefail

PREFIX="${PREFIX:-/opt/msi-psu}"
PYTHON="${PYTHON:-python3}"
SERVICE_USER="msi-psu"
SOURCE="${MSI_PSU_SOURCE:-}"
if [[ -z $SOURCE ]]; then
    SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fi

log() { printf '\033[1;34m[msi-psu]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[msi-psu] %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -d $SOURCE ]] || die "source directory not found: $SOURCE"
command -v systemctl >/dev/null || die "systemd is required"
command -v udevadm >/dev/null || die "udev is required"
command -v tar >/dev/null || die "tar is required"
"$PYTHON" -c 'import venv, curses' 2>/dev/null || die "$PYTHON lacks the venv or curses module"

log "1/5 system user and group '$SERVICE_USER'"
getent group "$SERVICE_USER" >/dev/null || groupadd --system "$SERVICE_USER"
if ! getent passwd "$SERVICE_USER" >/dev/null; then
    useradd --system --gid "$SERVICE_USER" --home-dir /nonexistent --shell /sbin/nologin \
            --comment "msi-psu daemon" "$SERVICE_USER"
fi

log "2/5 virtualenv in $PREFIX"
if [[ ! -x $PREFIX/bin/python ]]; then
    "$PYTHON" -m venv "$PREFIX"
fi
# Build from a clean export: pip would otherwise leave build/ and *.egg-info/ inside the checkout.
# A clean git checkout exports its HEAD; otherwise the working tree is copied as is.
build_dir="$(mktemp -d)"
trap 'rm -rf "$build_dir"' EXIT
if git -C "$SOURCE" rev-parse HEAD >/dev/null 2>&1 && [[ -z $(git -C "$SOURCE" status --porcelain) ]]; then
    git -C "$SOURCE" archive HEAD | tar -x -C "$build_dir"
else
    cp -a "$SOURCE/." "$build_dir/"
    rm -rf "$build_dir/.git"
fi
"$PREFIX/bin/pip" install --quiet --no-deps --force-reinstall "$build_dir"
"$PREFIX/bin/msi-psu" version >/dev/null
ln -sfn "$PREFIX/bin/msi-psu" /usr/local/bin/msi-psu
chmod -R a+rX "$PREFIX"

log "3/5 udev rule"
install -D -m 644 "$SOURCE/udev/70-msi-psu.rules" /etc/udev/rules.d/70-msi-psu.rules
udevadm control --reload
udevadm trigger --subsystem-match=hidraw --action=add
if ls /sys/class/hidraw >/dev/null 2>&1; then
    for node in /sys/class/hidraw/hidraw*; do
        if grep -q '00000DB0' "$node/device/uevent" 2>/dev/null; then
            dev="/dev/$(basename "$node")"
            log "    power supply found: $dev (group $(stat -c %G "$dev" 2>/dev/null || echo '?'))"
        fi
    done
fi

log "4/5 systemd unit"
install -D -m 644 "$SOURCE/systemd/msi-psu.service" /etc/systemd/system/msi-psu.service
systemctl daemon-reload
systemctl enable msi-psu.service >/dev/null
systemctl restart msi-psu.service   # also on upgrade: make the daemon run the newly installed code

log "5/5 waiting for the daemon"
for _ in $(seq 1 20); do
    if runuser -u "$SERVICE_USER" -- "$PREFIX/bin/msi-psu" --socket /run/msi-psu/msi-psu.sock status >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done
install -D -m 644 "$SOURCE/contrib/bash-completion" /usr/share/bash-completion/completions/msi-psu 2>/dev/null || true

log "installed. Try:"
log "  msi-psu status"
log "  msi-psu tui"
log "  curl -s http://127.0.0.1:9460/metrics | head"
systemctl --no-pager --lines=0 status msi-psu.service | head -4 || true
