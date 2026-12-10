"""Runtime process and GPU-memory detection for the management console.

Lists every inference-engine process on the machine (not just those launched
by LMR), so the user can see what is holding VRAM and stop it. GPU memory is
read from ``nvidia-smi`` when available; process enumeration uses ``ps`` on
Unix and PowerShell CIM on Windows. No third-party dependencies.
"""
import json
import os
import platform
import shutil
import subprocess
import time
from typing import Dict, List, Optional

# Ordered: the first match wins. "lmr" is explicitly excluded so the gateway
# itself can never be mistaken for a stoppable engine process.
ENGINE_PATTERNS = [
    ("seppia", "seppia"),
    ("strata", "strata.py"),
    ("llama.cpp", "llama-server"),
    ("ollama", "ollama"),
    ("vllm", "vllm"),
    ("sglang", "sglang"),
]
SELF_MARKERS = ("lmr.cli", "lmr.gateway", "python3 -m lmr", "python -m lmr", "py -m lmr")


def _run(cmd: List[str], timeout: int = 5) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (result.stdout or "") + (result.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


def classify(cmd: str) -> Optional[str]:
    """Return the engine key for a command line, or None for unrelated processes."""
    low = (cmd or "").lower()
    if not low or any(marker in low for marker in SELF_MARKERS):
        return None
    # Two-layer llama router: the router process carries --models-preset and
    # listens on the gateway port; child backends carry --alias. Distinguish
    # them so the runtime table shows the role instead of two identical rows.
    if "--models-preset" in low or "--models-dir" in low:
        return "llama.cpp-router"
    for key, pattern in ENGINE_PATTERNS:
        if pattern in low:
            return key
    return None


def list_processes() -> List[dict]:
    """Enumerate running engine processes: {pid, ppid, rss_bytes, etime, cmd}."""
    processes: List[dict] = []
    if os.name == "nt":
        # WMIC is removed from modern Windows 11 / Server 2025. Use PowerShell
        # CIM, which ships with every supported Windows version. Serialize to
        # compact JSON so command lines containing commas/newlines/quotes are
        # parsed safely (CSV splitting breaks on those).
        ps = ("Get-CimInstance Win32_Process | Select-Object "
              "ProcessId,ParentProcessId,WorkingSetSize,CommandLine | "
              "ConvertTo-Json -Compress")
        out = _run([
            "powershell", "-NoProfile", "-NonInteractive", "-Command", ps
        ], timeout=15).lstrip("\ufeff")
        try:
            data = json.loads(out) if out.strip() else []
        except (ValueError, TypeError):
            data = []
        if isinstance(data, dict):
            data = [data]
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("ProcessId", 0))
                ppid = int(item.get("ParentProcessId", 0))
                rss = int(item.get("WorkingSetSize", 0) or 0)
            except (ValueError, TypeError):
                continue
            processes.append({"pid": pid, "ppid": ppid, "rss_bytes": rss,
                              "etime": "", "cmd": item.get("CommandLine") or ""})
    else:
        out = _run(["ps", "-eo", "pid=,ppid=,stat=,etime=,rss=,args="], timeout=8)
        for line in out.splitlines():
            parts = line.strip().split(None, 5)
            if len(parts) < 6:
                continue
            # Skip zombies/defunct and other dead states: they hold no VRAM and
            # must not be reported as "running" engines in the console.
            state = parts[2]
            if state.startswith("Z") or state.startswith("X") or state.startswith("x"):
                continue
            try:
                pid = int(parts[0]); ppid = int(parts[1]); rss = int(parts[4]) * 1024
            except ValueError:
                continue
            parts = [parts[0], parts[1], parts[3], parts[4], parts[5]]
            processes.append({"pid": pid, "ppid": ppid, "rss_bytes": rss, "etime": parts[2], "cmd": parts[4]})
    return processes


def nvidia_info() -> Optional[dict]:
    """Return GPU totals and per-PID VRAM usage, or None without nvidia-smi."""
    if not shutil.which("nvidia-smi"):
        return None
    devices: List[dict] = []
    out = _run([
        "nvidia-smi",
        "--query-gpu=index,name,memory.total,memory.used,memory.free",
        "--format=csv,noheader,nounits",
    ])
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            continue
        try:
            devices.append({
                "index": int(parts[0]), "name": parts[1],
                "memory_total_mb": int(float(parts[2])),
                "memory_used_mb": int(float(parts[3])),
                "memory_free_mb": int(float(parts[4])),
                "processes": [],
            })
        except ValueError:
            continue
    # Per-process VRAM from all GPUs (pid may repeat across GPUs; accumulate).
    out = _run([
        "nvidia-smi",
        "--query-compute-apps=gpu_uuid,pid,used_memory",
        "--format=csv,noheader,nounits",
    ])
    per_pid: Dict[int, int] = {}
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[1]); mb = int(float(parts[2]))
        except ValueError:
            continue
        per_pid[pid] = per_pid.get(pid, 0) + mb
    if not devices:
        return None
    return {"vendor": "NVIDIA", "devices": devices, "per_pid_mb": per_pid}


def snapshot(managed: List[dict], active: Optional[str], routes: List[dict]) -> dict:
    """Build the runtime snapshot shown on the dashboard."""
    managed_by_pid = {m["pid"]: m for m in managed if m.get("pid")}
    route_by_id = {r.get("id"): r for r in routes}
    gpu = nvidia_info()
    per_pid = gpu.get("per_pid_mb", {}) if gpu else {}
    if gpu:
        for d in gpu["devices"]:
            d["processes"] = [
                {"pid": pid, "used_mb": mb}
                for pid, mb in sorted(per_pid.items(), key=lambda kv: -kv[1])
            ]

    procs: List[dict] = []
    seen_pids = set()
    for p in list_processes():
        pid = p["pid"]
        m = managed_by_pid.get(pid)
        engine = classify(p["cmd"])
        if not engine and not m:
            continue
        seen_pids.add(pid)
        route = route_by_id.get(m["name"]) if m else None
        procs.append({
            "pid": pid,
            "ppid": p["ppid"],
            "engine": engine or (route or {}).get("engine") or "未知",
            "managed": bool(m),
            "route": (route or {}).get("id") or (m or {}).get("name") or None,
            "route_name": (route or {}).get("name") or None,
            "port": (route or {}).get("port") or None,
            "model_path": (route or {}).get("model_path") or None,
            "running": True,
            "etime": p["etime"],
            "rss_bytes": p["rss_bytes"],
            "gpu_mb": per_pid.get(pid, 0),
            "cmd": p["cmd"][:400],
            "log_path": (m or {}).get("log_path"),
            "active": bool(m) and m["name"] == active,
        })
    # Include managed processes the OS scan might have missed.
    for pid, m in managed_by_pid.items():
        if pid in seen_pids:
            continue
        route = route_by_id.get(m["name"])
        procs.append({
            "pid": pid, "ppid": 0,
            "engine": (route or {}).get("engine") or "未知",
            "managed": True, "route": m["name"],
            "route_name": (route or {}).get("name"), "port": (route or {}).get("port"),
            "model_path": (route or {}).get("model_path"), "running": m.get("running", True),
            "etime": "", "rss_bytes": 0, "gpu_mb": per_pid.get(pid, 0),
            "cmd": "", "log_path": m.get("log_path"), "active": m["name"] == active,
        })
    procs.sort(key=lambda x: (not x["managed"], -(x["gpu_mb"] or 0), x["pid"]))

    route_rows = []
    for r in routes:
        pid = next((m["pid"] for m in managed if m.get("name") == r.get("id")), None)
        route_rows.append({
            "id": r.get("id"), "name": r.get("name"), "engine": r.get("engine"),
            "port": r.get("port"), "model_path": r.get("model_path"),
            "running": bool(pid) and any(p["pid"] == pid and p["running"] for p in procs),
            "pid": pid, "gpu_mb": per_pid.get(pid, 0) if pid else 0,
            "active": r.get("id") == active,
        })
    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "gpu": gpu,
        "processes": procs,
        "routes": route_rows,
        "active": active,
    }
