"""Hardware / software environment detection for the dashboard."""
import os
import platform
import shutil
import subprocess
import sys
from typing import Dict, List

from .adapters import detect_engines
from .config import config_path, data_dir, logs_dir


def _run(cmd: List[str], timeout: int = 5) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (result.stdout or result.stderr).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _nvidia_gpus() -> List[dict]:
    if not shutil.which("nvidia-smi"):
        return []
    out = _run([
        "nvidia-smi",
        "--query-gpu=name,memory.total,driver_version",
        "--format=csv,noheader,nounits",
    ])
    gpus = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            try:
                memory_mb = int(float(parts[1]))
            except ValueError:
                memory_mb = 0
            gpus.append({"name": parts[0], "memory_mb": memory_mb, "driver": parts[2] if len(parts) > 2 else ""})
    return gpus


def _amd_gpus() -> List[dict]:
    if not shutil.which("rocm-smi"):
        return []
    out = _run(["rocm-smi", "--showproductname"])
    return [{"name": line.strip(), "memory_mb": 0, "driver": ""} for line in out.splitlines() if line.strip() and "GPU" not in line[:6]]


def _apple_gpu() -> List[dict]:
    if platform.system() != "Darwin":
        return []
    out = _run(["system_profiler", "SPHardwareDataType"], timeout=10)
    for line in out.splitlines():
        if "Chip:" in line or "Processor Name:" in line:
            return [{"name": line.split(":", 1)[1].strip(), "memory_mb": 0, "driver": "Metal"}]
    return []


def _memory_info() -> Dict[str, object]:
    try:
        import ctypes

        if platform.system() == "Linux":
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                lines = dict(
                    (parts[0], int(parts[1].split()[0]))
                    for parts in (line.split(":", 1) for line in fh if ":" in line)
                )
            return {"total_bytes": lines.get("MemTotal", 0) * 1024, "available_bytes": lines.get("MemAvailable", 0) * 1024}
        if platform.system() == "Darwin":
            out = _run(["sysctl", "-n", "hw.memsize"])
            total = int(out) if out.isdigit() else 0
            return {"total_bytes": total, "available_bytes": None}
        if os.name == "nt":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return {"total_bytes": stat.ullTotalPhys, "available_bytes": stat.ullAvailPhys}
    except (OSError, ValueError):
        pass
    return {"total_bytes": None, "available_bytes": None}


def _disk_info() -> Dict[str, object]:
    try:
        usage = shutil.disk_usage(str(data_dir()))
        return {"total_bytes": usage.total, "free_bytes": usage.free}
    except OSError:
        return {"total_bytes": None, "free_bytes": None}


def _port_in_use(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def get_environment() -> dict:
    gpus = _nvidia_gpus() or _amd_gpus() or _apple_gpu()
    mem = _memory_info()
    disk = _disk_info()
    return {
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "executable": sys.executable,
        },
        "cpu": {
            "cores": os.cpu_count() or 0,
            "model": _cpu_model(),
        },
        "memory": mem,
        "disk": disk,
        "gpu": {
            "vendor": ("NVIDIA" if _nvidia_gpus() else "AMD" if _amd_gpus() else "Apple" if gpus else "Unknown"),
            "devices": gpus,
        },
        "engines": detect_engines(),
        "ports": {
            "gateway": _port_in_use(8080),
        },
        "paths": {
            "app_dir": str(__import__("pathlib").Path(__file__).resolve().parent.parent),
            "data_dir": str(data_dir()),
            "config": str(config_path()),
            "logs": str(logs_dir()),
        },
    }


def _cpu_model() -> str:
    system = platform.system()
    if system == "Linux":
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    if system == "Darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"])
    if os.name == "nt":
        return os.environ.get("PROCESSOR_IDENTIFIER", platform.processor())
    return platform.processor() or ""
