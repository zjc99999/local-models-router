"""Ready-made route templates for the Web UI's “添加路由” dialog.

Two families are provided:

  * Strata templates — produce a run-config profile JSON (and, for the symlink
    variants, managed symlinks via :mod:`lmr.symlinks`);
  * SePPia template — a plain route pointing straight at the GGUF, using the
    built-in seppia adapter's ``extra_vars.drafter`` (no profile, no symlinks).

Importing a template never touches an existing route or profile: it writes
fresh files and returns a route with an unused port and a unique id, which the
UI opens in the edit modal for review before saving.

NOTE: all templates are Linux-only — their model paths (``/run/media/zhan/d/...``)
and, for Strata, the symlink mechanism assume a Linux host with the D-drive
mounted there. On Windows/macOS the paths (and symlink approach) must be adapted.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from . import config as cfg
from . import symlinks as symlinks_mod

# --------------------------------------------------------------------------- #
# profile payloads (path placeholders are replaced at import time)
# --------------------------------------------------------------------------- #

_TUNED_ARGS = [
    "--pack", "{MIRROR}/data/packs/qwen4-35b-a3b-ud-iq4_xs",
    "--native", "{MIRROR}/model/trunk40-UD-IQ4_XS.gguf",
    "--native-dense-gguf", "{MIRROR}/model/trunk40-UD-IQ4_XS.gguf",
    "--ple-gguf", "{MIRROR}/model/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf",
    "--expert-profile", "{MIRROR}/model/expert-profile-40x256.bin",
    "--expert-cache", "auto", "--prefill", "4096",
    "--vram-reserve-mib", "576", "--kv", "int8", "--spec", "2",
    "--max-context", "131072", "--ple-io", "mmap",
]

_UNCENSORED_ARGS = [
    "--pack", "{PATHS}/pack",
    "--native", "{PATHS}/trunk40",
    "--native-dense-gguf", "{PATHS}/trunk40",
    "--ple-gguf", "{PATHS}/ple",
    "--expert-profile", "{PATHS}/expert-profile",
    "--expert-cache", "auto", "--prefill", "auto",
    "--max-context", "163840", "--kv", "int8", "--kv-resident", "16384",
    "--vram-reserve-mib", "512", "--mtp", "{PATHS}/mtp",
    "--spec", "4", "--spec-min-p", "0.5", "--prompt-cache", "0",
    "--conversation-cache-mib", "0", "--gpu", "0", "--ple-io", "mmap",
]


def _tuned_profile(mirror: str, cwd: str) -> dict:
    return {
        "_comment": "Qwen4-35B tuned dflash2 (symlink mirror). If the D-drive folder moves, repair links via WebUI 软链接管理.",
        "exe": "component:strata-q4-lite",
        "args": [a.replace("{MIRROR}", mirror) for a in _TUNED_ARGS],
        "cwd": cwd,
        "tokenizer": f"{mirror}/data/packs/qwen4-35b-a3b-ud-iq4_xs/tokenizer",
        "model_name": "qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2",
        "arch": "qwen4exp_q4_lite",
        "log": f"{mirror}/install/strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.log",
        "lib_dirs": [],
        "port": 8080,
        "drafting": "dflash2",
        "effort": "high",
        "thinking": "on",
        "ui_thinking_written": "on",
        "backend": "cuda",
        "dflash2": {"pack": f"{mirror}/data/dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack", "tap": "block-input"},
        "user_args": ["--spec", "6", "--draft-conf", "0.5"],
    }


def _uncensored_profile(paths: dict, cwd: str, install: str, absolute: bool = False) -> dict:
    p = {
        "_comment": (
            "Qwen4-35B-A3B-Uncensored-AD-Q4_K_M (Win-port 128k params). "
            + ("Absolute-path template: paths point directly at the model files."
               if absolute else "Symlink template: paths point into .strata-mirror (repair via 软链接管理 if the D-drive folder moves).")
        ),
        "exe": "component:strata-q4-lite",
        "args": [],  # filled from _UNCENSORED_ARGS below
        "cwd": cwd,
        "tokenizer": f"{paths['pack']}/tokenizer",
        "model_name": "qwen4-35b-a3b-uncensored-dflash2",
        "arch": "qwen4exp_q4_lite",
        "log": f"{install}/strata-qwen4-35b-uncensored-dflash2.log",
        "lib_dirs": [],
        "port": 8099,
        "drafting": "dflash2",
        "effort": "high",
        "thinking": "on",
        "ui_thinking_written": "on",
        "backend": "cuda",
        "env": {
            "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
            "STRATA_MTP_STAGE0": "1",
            "STRATA_NO_ARENA_THP": "1",
        },
        "dflash2": {"pack": f"{paths['dflash2']}", "tap": "block-input"},
        "user_args": ["--spec", "6", "--draft-conf", "0.5"],
    }
    # Expand the {PATHS}/<key> placeholders against the chosen path map.
    args = []
    for a in _UNCENSORED_ARGS:
        if a.startswith("{PATHS}/"):
            args.append(paths[a[len("{PATHS}/"):]])
        else:
            args.append(a)
    p["args"] = args
    return p


# --------------------------------------------------------------------------- #
# template catalogue
# --------------------------------------------------------------------------- #

TUNED_SYMLINKS = {
    "model/trunk40-UD-IQ4_XS.gguf": "/run/media/zhan/d/AIStore/Qwen4-35B-Models/qwen4-35b-a3b-trunk40.gguf",
    "model/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf": "/run/media/zhan/d/AIStore/Qwen4-35B-Models/ple/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf",
    "model/expert-profile-40x256.bin": "/run/media/zhan/d/AIStore/Qwen4-35B-Models/expert-profile.bin",
    "model/mtp-rt": "/run/media/zhan/d/AIStore/Qwen4-35B-Models/mtp",
}
for _f in ("compat-bf16.json", "conversions.json", "dense.bin", "index.txt", "native_experts.txt", "tokenizer"):
    TUNED_SYMLINKS[f"data/packs/qwen4-35b-a3b-ud-iq4_xs/{_f}"] = (
        "/run/media/zhan/d/AIStore/Qwen4-35B-Models/pack-trunk40/" + _f
    )

UNCENSORED_SYMLINKS = {
    "model-uncensored/trunk40-uncensored.gguf": "/run/media/zhan/d/AIStore/Qwen4-35B-Models-Uncensored/qwen4-35b-a3b-uncensored-trunk40.gguf",
    "model-uncensored/ple-00002-of-00002.gguf": "/run/media/zhan/d/AIStore/Qwen4-35B-Models-Uncensored/ple/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00002-of-00002.gguf",
    "model-uncensored/expert-profile.bin": "/run/media/zhan/d/AIStore/Qwen4-35B-Models-Uncensored/expert-profile.bin",
    "model-uncensored/mtp-rt": "/run/media/zhan/d/AIStore/Qwen4-35B-Models-Uncensored/mtp/rt",
}
for _f in ("compat-bf16.json", "conversions.json", "dense.bin", "index.txt", "native_experts.txt", "tokenizer"):
    UNCENSORED_SYMLINKS[f"data/packs/qwen4-35b-a3b-uncensored/{_f}"] = (
        "/run/media/zhan/d/AIStore/Qwen4-35B-Models-Uncensored/pack-uncensored/" + _f
    )

ABS_ROOT = "/run/media/zhan/d/AIStore/Qwen4-35B-Models-Uncensored"
UNCENSORED_ABS_PATHS = {
    "pack": f"{ABS_ROOT}/pack-uncensored",
    "trunk40": f"{ABS_ROOT}/qwen4-35b-a3b-uncensored-trunk40.gguf",
    "ple": f"{ABS_ROOT}/ple/Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00002-of-00002.gguf",
    "expert-profile": f"{ABS_ROOT}/expert-profile.bin",
    "mtp": f"{ABS_ROOT}/mtp/rt",
    "dflash2": "",  # filled with mirror dflash2 pack below (kept shared)
}

# SePPia model: Qwen4-35B-A3B-Uncensored-AD-Q4_K_M (2-shard GGUF) with its
# dflash2 drafter sidecar next to it. The built-in seppia adapter builds the
# launch command from route.model_path + extra_vars (no run-config profile).
SEPPIA_MODEL_PATH = (
    "/run/media/zhan/d/AIStore/ComfyModels/LLM/models/"
    "Qwen4-35B-A3B-Uncensored-AD-Q4_K_M/"
    "Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00001-of-00002.gguf"
)

# Linux-only note appended to every template description shown in the UI.
_LINUX_NOTE = "【仅 Linux：模型路径基于 /run/media/zhan/d 挂载点，其它系统需自行修改】"

TEMPLATES = {
    "strata-tuned-symlink": {
        "label": "Strata · tuned（软连镜像 · Linux）",
        "description": "Qwen4-35B tuned dflash2，模型走 .strata-mirror 软链接；目录移动后可在软链接管理一键修复。" + _LINUX_NOTE,
        "id_prefix": "strata-tuned-symlink",
        "name": "qwen4-35b-strata-tuned-dflash2-imported",
        "port": 8012, "ctx": 32768, "ngl": 99, "gpu_mem": 0.9,
        "aliases": [], "startup_timeout": 600,
        "profile_prefix": "strata-tuned-symlink",
        "symlinks": TUNED_SYMLINKS,
    },
    "strata-uncensored-symlink": {
        "label": "Strata · uncensored（软连镜像 · Linux）",
        "description": "Qwen4-35B uncensored dflash2，模型走 .strata-mirror 软链接；目录移动后可在软链接管理一键修复。" + _LINUX_NOTE,
        "id_prefix": "strata-uncensored-symlink",
        "name": "qwen4-35b-uncensored-strata-dflash2-imported",
        "port": 8016, "ctx": 32768, "ngl": 99, "gpu_mem": 0.9,
        "aliases": [], "startup_timeout": 600,
        "profile_prefix": "strata-uncensored-symlink",
        "symlinks": UNCENSORED_SYMLINKS,
    },
    "strata-uncensored-absolute": {
        "label": "Strata · uncensored（绝对路径 · Linux）",
        "description": "Qwen4-35B uncensored dflash2，profile 直接引用 D 盘模型绝对路径；不建软链接。" + _LINUX_NOTE,
        "id_prefix": "strata-uncensored-absolute",
        "name": "qwen4-35b-uncensored-strata-dflash2-abs",
        "port": 8018, "ctx": 32768, "ngl": 99, "gpu_mem": 0.9,
        "aliases": [], "startup_timeout": 600,
        "profile_prefix": "strata-uncensored-abs",
        "symlinks": {},
    },
    "seppia-qwen4-uncensored": {
        "label": "SePPia · Qwen4 uncensored（DFlash2 · Linux）",
        "description": (
            "Qwen4-35B-A3B-Uncensored Q4_K_M GGUF，内置 seppia 适配器 + dflash2 投机解码；无需 profile/软链接。"
            + _LINUX_NOTE
        ),
        "engine": "seppia",
        "id_prefix": "seppia-qwen4-uncensored",
        "name": "qwen4-35b-seppia-uncensored",
        "port": 8003, "ctx": 32768, "ngl": 99, "gpu_mem": 0.9,
        "model_path": SEPPIA_MODEL_PATH,
        "extra_vars": {"drafter": "dflash2"},
        "aliases": [], "startup_timeout": 600,
        "symlinks": {},
    },
}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def list_templates() -> list:
    return [{"key": k, "label": v["label"], "description": v["description"]}
            for k, v in TEMPLATES.items()]


def _unique(base: str, taken: set) -> str:
    if base not in taken:
        return base
    for i in range(2, 10000):
        candidate = f"{base}-{i}"
        if candidate not in taken:
            return candidate
    raise RuntimeError("no unique name available")


def _default_cwd() -> str:
    """Strata component cwd: same terminal dir the working profiles use."""
    return str(Path.home() / ".local/share/strata/terminal/0.1.78")


def _mirror_root() -> str:
    return str(cfg.app_dir() / ".strata-mirror")


def _ensure_symlinks(spec: dict) -> list:
    """Create missing links only; never overwrite existing ones."""
    created = []
    root = cfg.app_dir() / ".strata-mirror"
    for rel, target in spec.get("symlinks", {}).items():
        lp = root / rel
        if lp.is_symlink() or lp.exists():
            continue
        result = symlinks_mod.create(str(root), rel, target, allow_broken=True)
        if result.get("error"):
            raise RuntimeError(f"创建软链接 {rel} 失败: {result['error']}")
        created.append(rel)
    return created


def import_template(key: str, config: dict) -> dict:
    """Materialise a template: write profile JSON and return a new route.

    Does not mutate ``config``. The caller (gateway) appends the returned route
    and persists it. Raises ``ValueError`` for an unknown key.
    """
    spec = TEMPLATES.get(key)
    if not spec:
        raise ValueError(f"未知模板: {key}")

    routes = config.get("routes", [])
    taken_ids = {str(r.get("id") or "") for r in routes}
    taken_names = {str(r.get("name") or "") for r in routes}
    mirror = _mirror_root()
    install = f"{mirror}/install"

    created_links = _ensure_symlinks(spec)

    # Pick an unused port from the template's suggested port upwards.
    used_ports = {int(r.get("port") or 0) for r in routes}
    port = int(spec["port"])
    while port in used_ports or port == 8090:
        port += 1

    # SePPia needs no profile/symlinks/cwd — the built-in adapter renders the
    # command from route.model_path + extra_vars. Return the route directly.
    if spec.get("engine") == "seppia":
        rid = _unique(spec["id_prefix"], taken_ids)
        name = _unique(spec["name"], taken_names)
        route = {
            "id": rid,
            "name": name,
            "engine": "seppia",
            "port": port,
            "ctx": int(spec["ctx"]),
            "ngl": int(spec["ngl"]),
            "gpu_mem": float(spec["gpu_mem"]),
            "model_path": spec["model_path"],
            "aliases": list(spec.get("aliases") or []),
            "extra_vars": dict(spec.get("extra_vars") or {}),
            "startup_timeout": int(spec.get("startup_timeout", 600)),
        }
        return {"route": route, "profile": "", "symlinks_created": created_links,
                "label": spec["label"]}

    cwd = _default_cwd()
    if key == "strata-tuned-symlink":
        profile = _tuned_profile(mirror, cwd)
    elif key == "strata-uncensored-symlink":
        paths = {
            "pack": f"{mirror}/data/packs/qwen4-35b-a3b-uncensored",
            "trunk40": f"{mirror}/model-uncensored/trunk40-uncensored.gguf",
            "ple": f"{mirror}/model-uncensored/ple-00002-of-00002.gguf",
            "expert-profile": f"{mirror}/model-uncensored/expert-profile.bin",
            "mtp": f"{mirror}/model-uncensored/mtp-rt",
            "dflash2": f"{mirror}/data/dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack",
        }
        profile = _uncensored_profile(paths, cwd, install)
    else:  # strata-uncensored-absolute
        paths = dict(UNCENSORED_ABS_PATHS)
        paths["dflash2"] = f"{mirror}/data/dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack"
        profile = _uncensored_profile(paths, cwd, install, absolute=True)

    profile_path = Path(install) / f"{spec['profile_prefix']}-{port}.json"
    # Avoid a name clash if a previous import used the same free port.
    n = 1
    while profile_path.exists():
        profile_path = Path(install) / f"{spec['profile_prefix']}-{port}-{n}.json"
        n += 1
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = profile_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, profile_path)

    env = {
        "STRATA_DATA_DIR": f"{mirror}/data",
        "STRATA_INSTALL_DIR": install,
        "XDG_STATE_HOME": f"{mirror}/state",
        "XDG_CONFIG_HOME": f"{mirror}/config",
        "STRATA_RUNTIME_DIR": f"{mirror}/runtime",
    }
    rid = _unique(spec["id_prefix"], taken_ids)
    name = _unique(spec["name"], taken_names)
    route = {
        "id": rid,
        "name": name,
        "engine": "strata",
        "port": port,
        "ctx": int(spec["ctx"]),
        "ngl": int(spec["ngl"]),
        "gpu_mem": float(spec["gpu_mem"]),
        "model_path": "",
        "aliases": list(spec.get("aliases") or []),
        "extra_vars": {"profile": str(profile_path)},
        "env": env,
        "startup_timeout": int(spec.get("startup_timeout", 600)),
    }
    return {"route": route, "profile": str(profile_path), "symlinks_created": created_links,
            "label": spec["label"]}
