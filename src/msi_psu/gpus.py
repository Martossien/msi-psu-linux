"""GPU power readings from nvidia-smi (optional feature, no dependency).

The power supply cannot tell which graphics card draws from it. Card-side readings come from
NVIDIA's own sensors through ``nvidia-smi``; which cards are wired to *this* power supply is a
physical fact only the user knows, given as a list of indexes or PCIe addresses.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Callable, List, Optional, Sequence

QUERY = [
    "nvidia-smi",
    "--query-gpu=index,pci.bus_id,name,power.draw,power.limit,temperature.gpu,utilization.gpu",
    "--format=csv,noheader,nounits",
]
STALE_AFTER = 10.0


def normalize_bus(bus: str) -> str:
    """PCIe addresses in the short form: '00000000:01:00.0' and '0000:01:00.0' -> '01:00.0'.

    A zero domain is dropped, a non-zero one is kept without leading zeros ('0001:01:00.0' -> '1:01:00.0').
    """
    parts = bus.strip().lower().split(":")
    if len(parts) == 3:
        domain, busno, rest = parts
        domain = domain.lstrip("0")
        return f"{busno}:{rest}" if not domain else f"{domain}:{busno}:{rest}"
    if len(parts) == 2:
        return f"{parts[0].zfill(2)}:{parts[1]}"
    return bus


def parse_nvidia_smi(text: str) -> List[dict]:
    """Parse the CSV of QUERY (one line per card). Unknown values ('[N/A]') become None."""
    gpus = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            continue

        def num(value: str) -> Optional[float]:
            try:
                return float(value)
            except ValueError:
                return None

        gpus.append({
            "index": int(parts[0]) if parts[0].isdigit() else None,
            "bus": normalize_bus(parts[1]),
            "name": re.sub(r"^(NVIDIA\s+GeForce|NVIDIA|AMD|Intel)\s+", "", parts[2]),
            "power_w": num(parts[3]),
            "power_limit_w": num(parts[4]),
            "temperature_c": num(parts[5]),
            "utilization_percent": num(parts[6]),
        })
    return gpus


def query_nvidia_smi(timeout: float = 4.0) -> Optional[List[dict]]:
    """Current readings, or None when nvidia-smi is absent or fails."""
    try:
        proc = subprocess.run(QUERY, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_nvidia_smi(proc.stdout) or None


def parse_selection(spec: Optional[str], gpus: Sequence[dict]) -> Optional[List[int]]:
    """Indexes of the cards wired to this power supply, from '0,3' or '01:00.0,c1:00.0'.

    'all' selects every card, 'none' (or an empty list) none. None when `spec` is None or empty:
    the user has not said, and nothing is attributed to this power supply.
    """
    if spec is None:
        return None
    tokens = [t.strip().lower() for t in spec.split(",") if t.strip()]
    if not tokens:
        return []
    if tokens == ["all"]:
        return [g["index"] for g in gpus if g["index"] is not None]
    if tokens == ["none"]:
        return []
    by_index = {str(g["index"]) for g in gpus}
    by_bus = {normalize_bus(g["bus"]) for g in gpus}
    unknown = [t for t in tokens if t not in by_index and normalize_bus(t) not in by_bus]
    if unknown:
        raise ValueError(f"unknown GPU(s) in selection: {', '.join(unknown)}")
    return [g["index"] for g in gpus if str(g["index"]) in tokens or normalize_bus(g["bus"]) in
            {normalize_bus(t) for t in tokens}]


def summarize(gpus: Sequence[dict], selected: Optional[Sequence[int]]) -> dict:
    """Totals used by the UI and Prometheus."""
    total = sum(g["power_w"] for g in gpus if g.get("power_w") is not None)
    on_psu = None if selected is None else sum(
        g["power_w"] for g in gpus if g["index"] in selected and g.get("power_w") is not None)
    return {"count": len(gpus), "total_w": round(total, 1),
            "on_psu": list(selected) if selected is not None else None,
            "on_psu_w": None if on_psu is None else round(on_psu, 1)}


class GpuMonitor(threading.Thread):
    """Refreshes the card readings in the background; keeps the last values for STALE_AFTER seconds."""

    def __init__(self, selection: Optional[str] = None, interval: float = 2.0,
                 query: Callable[[], Optional[List[dict]]] = query_nvidia_smi):
        super().__init__(name="gpu-monitor", daemon=True)
        self.interval = interval
        self.query = query
        self.selection_spec = selection
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.gpus: List[dict] = []
        self.refreshed_at = 0.0
        self.error: Optional[str] = None
        self.available = True
        self.failures = 0

    def run(self) -> None:
        while not self.stop_event.wait(self.interval):
            self.refresh()

    def refresh(self) -> bool:
        try:
            gpus = self.query()
        except Exception as e:  # noqa: BLE001 - the GPU side must never break the daemon
            gpus, self.error = None, f"{type(e).__name__}: {e}"
        with self.lock:
            if gpus:
                self.gpus = gpus
                self.refreshed_at = time.time()
                self.error = None
                self.failures = 0
                self.available = True
                return True
            self.failures += 1
            if self.failures >= 3:
                self.available = False   # nvidia-smi missing or driver not usable by this user
                self.error = self.error or "nvidia-smi returned no data"
            return False

    def snapshot(self) -> dict:
        with self.lock:
            age = None if not self.refreshed_at else round(time.time() - self.refreshed_at, 1)
            stale = age is None or age > STALE_AFTER
            try:
                selected = parse_selection(self.selection_spec, self.gpus)
                selection_error = None
            except ValueError as e:
                selected, selection_error = None, str(e)
            summary = summarize(self.gpus, selected)
            return {"gpus": [] if stale else [dict(g) for g in self.gpus], "summary": summary,
                    "available": self.available and not stale, "age_s": age, "stale": stale,
                    "error": self.error or selection_error}


def gpus_to_prometheus(snapshot: dict) -> str:
    """Prometheus lines for the card readings (empty string when no card is reported)."""
    if not snapshot.get("gpus"):
        return ""
    lines = ["# HELP msi_psu_gpu_power_watts Board power reported by each graphics card (nvidia-smi).",
             "# TYPE msi_psu_gpu_power_watts gauge"]

    def g(name, value, labels=None):
        tag = "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}" if labels else ""
        lines.append(f"{name}{tag} {value}")

    for gpu in snapshot["gpus"]:
        labels = {"index": gpu["index"], "bus": gpu["bus"]}
        g("msi_psu_gpu_power_watts", gpu["power_w"], labels)
        g("msi_psu_gpu_power_limit_watts", gpu["power_limit_w"], labels)
        g("msi_psu_gpu_temperature_celsius", gpu["temperature_c"], labels)
        g("msi_psu_gpu_utilization_percent", gpu["utilization_percent"], labels)
    summary = snapshot["summary"]
    g("msi_psu_gpu_power_total_watts", summary["total_w"])
    if summary["on_psu_w"] is not None:
        g("msi_psu_gpu_power_on_psu_watts", summary["on_psu_w"])
    return "\n".join(lines) + "\n"


def selection_from_env() -> Optional[str]:
    spec = os.environ.get("MSI_PSU_GPUS", "").strip()
    return spec or None
