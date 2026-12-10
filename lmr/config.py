"""Configuration storage for LMR.

Portable mode: all data (config, logs, state) lives inside the application
directory, so the whole folder can be copied to another machine or OS.
"""
import copy
import json
import os
import sys
import tempfile
from pathlib import Path


def app_dir() -> Path:
    """Directory containing the application (where lmr/ lives)."""
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Persistent data directory (portable mode)."""
    override = os.environ.get("LMR_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return app_dir() / "data"


def config_path() -> Path:
    return data_dir() / "config.json"


def state_path() -> Path:
    return data_dir() / "state.json"


def stats_path() -> Path:
    return data_dir() / "stats.json"


def logs_dir() -> Path:
    return data_dir() / "logs"


DEFAULT_CONFIG = {
    "gateway": {
        "host": "127.0.0.1",
        "port": 8080,
        "request_timeout": 600,
        "max_log_lines": 2000,
    },
    "security": {
        "token": "",
        "allow_lan": False,
    },
    "engines": [],
    "models": [],
    "routes": [],
    # --- llama.cpp router: parallel gateway alongside 8080 (8080 总入口 / 8005 llama 原生入口) ---
    "llama_router": {
        "enabled": False,
        "port": 8005,                # llama router entry port (parallel to 8080)
        "host": "127.0.0.1",
        "models_max": 1,             # max simultaneously loaded models (1 = only one, evict on switch)
        "models_roots": [],          # model dirs scanned into preset; empty => settings.model_roots
        "preset_overrides": {},      # model-id -> {ctx-size, n-gpu-layers, cpu-moe, moe-cache-mib, ...}
        "extra_args": {},            # extra router-level llama-server args (e.g. {"models-memory-margin": "2048"})
    },
    "settings": {
        "auto_start": False,
        "default_model": "",
        "log_level": "info",
        "browser_open": True,
        # --- portability helpers (transplanted from legacy seppia-router) ---
        "auto_discover": False,          # scan model_roots on startup and add new models as routes
        "model_roots": [],               # candidate mount roots; empty => portability.DEFAULT_MODEL_ROOTS
        "gpu_wait_enabled": True,        # wait for VRAM to free before switching engines
        "gpu_wait_threshold_mib": 2500,  # considered "free" when used VRAM <= this
        "llama_cuda_lib": "",            # Unix-only LD_LIBRARY_PATH hint; "" => default ~/app/llama/cuda/lib
    },
}


def _deep_merge(base: dict, incoming: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def ensure_data_dirs() -> None:
    data_dir().mkdir(parents=True, exist_ok=True)
    logs_dir().mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    ensure_data_dirs()
    path = config_path()
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("config root must be an object")
        return _deep_merge(DEFAULT_CONFIG, data)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[config] failed to load {path}: {exc}; using defaults", file=sys.stderr)
        return copy.deepcopy(DEFAULT_CONFIG)


def save_config(config: dict) -> None:
    ensure_data_dirs()
    path = config_path()
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(config, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def export_config(destination: "str | os.PathLike") -> None:
    """Export current config to a user-chosen file."""
    with open(destination, "w", encoding="utf-8") as fh:
        json.dump(load_config(), fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def import_config(source: "str | os.PathLike") -> dict:
    """Import config from a file, validate minimally, and persist it."""
    with open(source, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("config root must be an object")
    merged = _deep_merge(DEFAULT_CONFIG, data)
    save_config(merged)
    return merged


def reset_config() -> dict:
    fresh = copy.deepcopy(DEFAULT_CONFIG)
    save_config(fresh)
    return fresh


def load_state() -> dict:
    path = state_path()
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    ensure_data_dirs()
    path = state_path()
    fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
