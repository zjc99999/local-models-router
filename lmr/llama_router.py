"""llama.cpp native multi-model router manager.

Architecture (as verified by the user, m02866):
    gateway 8080  (total management entry; aggregates SePPia/Strata/llama models)
    llama router 8005  (llama-native multi-model entry, a PARALLEL gateway)
    per-model 5-digit port (e.g. 33221, allocated on demand by llama)

The 8080 gateway and the 8005 llama router are two parallel gateways: 8080 can
proxy llama chat requests too, but an agent that wants only llama's GGUF list
can point directly at 8005.  Both are exposed from the single management UI.

A single llama.cpp *router* instance is started with ``--models-preset``
(generated from the configured model roots) and ``--models-max 1``.  llama's
router mode supports native multi-model routing: POST /models/load with
``{"model": id}`` loads a model on demand and allocates a real 5-digit port
for that model's backend.

Key invariants (user request m02545):
  * Starting the router loads NO model (``--no-models-autoload``); a model is
    only loaded when the user explicitly asks for it.
  * Only ONE model is loaded at a time.  Loading a new model first unloads
    any currently-loaded model, then waits for the unload to finish.
  * llama marks child backends with LLAMA_SERVER_ROUTER_PORT, so a browser
    navigating directly to a 5-digit backend port gets HTTP 403
    ("Browser requests must go through the router").  The usable WebUI is
    therefore llama's router UI at ``<base_url>/?model=<id>``.

This module owns:
  * generating the preset INI (with MoE/ctx inference per model),
  * starting/stopping the router process,
  * listing models and their loaded backend ports from /v1/models,
  * loading/unloading models while preserving the single-model invariant.

Only stdlib + existing lmr modules are used.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from . import config as cfg
from .discovery import scan_models, infer_llama_params

IS_WINDOWS = os.name == "nt"
LLAMA_EXECUTABLE = "llama-server.exe" if IS_WINDOWS else "llama-server"
# Candidate locations are best-effort helper hints; PATH is always searched
# first. On Windows a .exe suffix is added when probing, and on macOS the
# conventional Applications/homebrew locations are included.
LLAMA_CANDIDATES = [
    str(Path.home() / "app/llama/bin/llama-b13071/llama-server"),
    str(Path.home() / "app/llama/bin/llama-server"),
    str(Path.home() / "app/llama/llama-server"),
]
if sys.platform == "darwin":
    LLAMA_CANDIDATES += [
        str(Path.home() / "llama.cpp/build/bin/llama-server"),
        "/opt/homebrew/bin/llama-server",  # Apple Silicon Homebrew
        "/usr/local/bin/llama-server",     # Intel Homebrew
        "/Applications/llama-server",
    ]
DEFAULT_CUDA_LIB = str(Path.home() / "app/llama/cuda/lib")


def _find_executable(explicit: str = "") -> Optional[str]:
    if explicit and Path(explicit).is_file():
        return explicit
    found = shutil_which(LLAMA_EXECUTABLE)
    if found:
        return found
    for c in LLAMA_CANDIDATES:
        probe = Path(c)
        if IS_WINDOWS and not probe.suffix:
            probe = probe.with_suffix(".exe")
        if probe.is_file():
            return str(probe)
    return None


def shutil_which(name: str) -> Optional[str]:
    # Windows PATHEXT: try the literal name and the usual executable suffixes.
    names = [name]
    if IS_WINDOWS:
        pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        names += [name + ext.lower() for ext in pathext.split(";") if ext]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        for n in names:
            candidate = Path(d) / n
            if candidate.is_file() and (IS_WINDOWS or os.access(candidate, os.X_OK)):
                return str(candidate)
    return None


def _slug(model_id: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", model_id).strip("-")
    return s or "model"


class LlamaRouterManager:
    """Lifecycle + control for the single llama.cpp router instance."""

    def __init__(self, settings: dict):
        self.settings = settings or {}
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()
        self._multimodal_map: Dict[str, str] = {}

    # ---------- settings helpers ----------
    @property
    def port(self) -> int:
        return int(self.settings.get("port") or 8005)

    @property
    def host(self) -> str:
        return str(self.settings.get("host") or "127.0.0.1")

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _model_roots(self) -> List[str]:
        roots = self.settings.get("models_roots") or []
        if not roots:
            roots = cfg.load_config().get("settings", {}).get("model_roots", [])
        return [r for r in roots if r]

    def _preset_path(self) -> Path:
        d = cfg.data_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d / "llama-router-preset.ini"

    # ---------- preset generation ----------
    def generate_preset(self) -> Dict[str, object]:
        """Scan configured roots and write a llama-server preset INI.

        Returns a summary dict {count, path, models:[...]}.
        """
        roots = self._model_roots()
        infos = scan_models(roots, extensions={".gguf"}, max_depth=6)
        overrides = self.settings.get("preset_overrides") or {}
        lines: List[str] = []
        models: List[str] = []
        # Multimodal: an mmproj GGUF is a projector sidecar, NOT a standalone
        # LLM.  Pair it with its base model (same folder / parent folder) and
        # attach via ``mmproj = <path>`` in that model's preset section.  This
        # way llama detects it as a multimodal model instead of listing the
        # projector as a separate (unusable) chat model (user request m02866).
        mmproj_by_dir: Dict[str, List[Path]] = {}
        for info in infos:
            name = Path(info.get("path", "")).name.lower()
            if name.startswith("mmproj") or "-mmproj" in name or "mmproj-" in name:
                d = str(Path(info["path"]).parent)
                mmproj_by_dir.setdefault(d, []).append(Path(info["path"]))
        multimodal_map: Dict[str, str] = {}  # base model path -> mmproj path
        for info in infos:
            if not str(info.get("format", "")).upper().startswith("GGUF"):
                continue
            name = Path(info.get("path", "")).name.lower()
            if name.startswith("mmproj") or "-mmproj" in name or "mmproj-" in name:
                continue  # never expose a projector as a chat model
            base_dir = Path(info["path"]).parent
            # Pair STRICTLY within the same directory: a model only becomes
            # multimodal when its companion mmproj sits beside it (user request
            # m02866).  Never reach into sibling subfolders — that produced
            # false positives (root-level text models inheriting another
            # model's projector).
            candidates = mmproj_by_dir.get(str(base_dir), [])
            if candidates:
                # Prefer the projector whose name shares the most with the
                # base model name; fall back to the first one in the folder.
                base_stem = Path(info["path"]).stem.lower()
                best = sorted(
                    candidates,
                    key=lambda p: (base_stem in p.name.lower()
                                   or p.name.lower().startswith("mmproj-")
                                   and base_stem[:20] in p.name.lower(),
                                   p.stat().st_size),
                    reverse=True,
                )[0]
                multimodal_map[info["path"]] = str(best)
        for info in infos:
            if not str(info.get("format", "")).upper().startswith("GGUF"):
                continue
            name = Path(info.get("path", "")).name.lower()
            if name.startswith("mmproj") or "-mmproj" in name or "mmproj-" in name:
                continue
            mid = _slug(Path(info["path"]).stem)
            params = infer_llama_params(info)
            section = {
                "model": info["path"],
                "ctx-size": params["ctx"],
                "n-gpu-layers": params["ngl"],
                "log-colors": "off",
            }
            if params.get("cpu_moe"):
                section["cpu-moe"] = "true"
                if params.get("moe_cache_mib"):
                    section["moe-cache-mib"] = params["moe_cache_mib"]
            mmproj = multimodal_map.get(info["path"])
            if mmproj:
                section["mmproj"] = mmproj
            ov = overrides.get(mid) or overrides.get(info.get("name", "")) or {}
            for key, value in ov.items():
                section[_ini_key(key)] = _ini_value(value)
            lines.append(f"[{mid}]")
            for key, value in section.items():
                lines.append(f"{key} = {value}")
            lines.append("")
            models.append(mid)
        preset = self._preset_path()
        with preset.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines))
        # Map by preset slug (the id llama reports in /v1/models), NOT by
        # filesystem path, so list_models() can flag multimodal models.
        self._multimodal_map = {
            _slug(Path(k).stem): v for k, v in multimodal_map.items()
        }
        return {"count": len(models), "path": str(preset), "models": models,
                "multimodal": dict(self._multimodal_map)}

    # ---------- process lifecycle ----------
    def start(self) -> Dict[str, object]:
        with self._lock:
            if self.is_running():
                return {"ok": True, "already_running": True, "port": self.port}
            exe = _find_executable(self.settings.get("executable", ""))
            if not exe:
                return {"ok": False, "error": "llama-server executable not found"}
            preset = self.generate_preset()
            if preset["count"] == 0:
                return {"ok": False, "error": "no GGUF models found in configured roots"}

            # Explicit --no-models-autoload: llama-server defaults autoload to
            # ENABLED, so starting the router must disable it or it would load
            # a model at startup.  Models are loaded only on explicit request.
            # models_max=1 enforces a single loaded model so 12 GB VRAM is
            # never over-committed.
            cmd = [
                exe,
                "--host", self.host,
                "--port", str(self.port),
                "--models-preset", preset["path"],
                "--models-max", str(self.settings.get("models_max", 1) or 1),
                "--no-models-autoload",
            ]
            extra = self.settings.get("extra_args") or {}
            for key, value in extra.items():
                if value is None or value is False:
                    continue
                flag = "--" + _ini_key(key)
                if value is True:
                    cmd.append(flag)
                else:
                    cmd.extend([flag, str(value)])

            env = os.environ.copy()
            cuda_lib = self.settings.get("cuda_lib") or DEFAULT_CUDA_LIB
            if os.name != "nt" and cuda_lib and Path(cuda_lib).is_dir():
                # Windows llama.cpp builds bundle CUDA DLLs next to the exe.
                # Linux uses LD_LIBRARY_PATH; macOS dyld uses DYLD_LIBRARY_PATH
                # (for locally built / unsigned llama binaries — SIP strips it
                # for signed system binaries, which is outside LMR's control).
                lib_var = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
                env[lib_var] = cuda_lib + os.pathsep + env.get(lib_var, "")

            logs = cfg.logs_dir()
            logs.mkdir(parents=True, exist_ok=True)
            log_path = logs / "llama-router.log"
            log_fh = open(log_path, "ab", buffering=0)
            popen_kwargs = dict(
                stdout=log_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, env=env,
            )
            if IS_WINDOWS:
                popen_kwargs["creationflags"] = (
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    | getattr(subprocess, "DETACHED_PROCESS", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True
            self._proc = subprocess.Popen(cmd, **popen_kwargs)
            # wait for health
            deadline = time.time() + 30
            while time.time() < deadline:
                if self._proc.poll() is not None:
                    return {"ok": False, "error": "router exited during startup",
                            "log": str(log_path)}
                if self.health_ok():
                    return {"ok": True, "port": self.port, "pid": self._proc.pid,
                            "models": preset["count"], "log": str(log_path)}
                time.sleep(0.3)
            return {"ok": False, "error": "router startup timeout", "log": str(log_path)}

    def stop(self) -> Dict[str, object]:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                pid = self._proc.pid
                if IS_WINDOWS:
                    try:
                        self._proc.terminate()
                    except OSError:
                        pass
                    try:
                        self._proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        try:
                            self._proc.kill()
                        except OSError:
                            pass
                else:
                    # POSIX: kill the whole group created with start_new_session.
                    try:
                        os.killpg(os.getpgid(pid), 15)
                    except (ProcessLookupError, PermissionError, OSError):
                        self._proc.terminate()
                    try:
                        self._proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(os.getpgid(pid), 9)
                        except (ProcessLookupError, PermissionError, OSError):
                            self._proc.kill()
                try:
                    self._proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            self._proc = None
            return {"ok": True}

    def is_running(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        return self.health_ok()

    def health_ok(self) -> bool:
        try:
            with urllib.request.urlopen(self.base_url + "/health", timeout=2) as r:
                return r.status == 200
        except (urllib.error.URLError, OSError):
            return False

    # ---------- model listing / loading ----------
    def _get_json(self, path: str, timeout: int = 5):
        try:
            with urllib.request.urlopen(self.base_url + path, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def list_models(self) -> List[dict]:
        data = self._get_json("/v1/models")
        models = []
        for m in (data or {}).get("data", []):
            status = m.get("status") or {}
            args = status.get("args") or []
            loaded = status.get("value") == "loaded"
            backend_port = None
            if loaded:
                try:
                    idx = args.index("--port")
                    backend_port = int(args[idx + 1])
                except (ValueError, IndexError):
                    backend_port = None
            models.append({
                "id": m.get("id"),
                "source": m.get("source"),
                "loaded": loaded,
                "status": status.get("value"),
                "backend_port": backend_port,
                "backend_url": f"http://{self.host}:{backend_port}/" if backend_port else None,
                "context_length": m.get("context_length"),
                "preset": status.get("preset", ""),
                "multimodal": m.get("id") in self._multimodal_map,
                "mmproj": self._multimodal_map.get(m.get("id")),
            })
        return models

    def _post_json(self, path: str, payload: dict, timeout: int = 30):
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path, data=body,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")

    def _loaded_models(self) -> List[str]:
        return [m["id"] for m in self.list_models() if m.get("loaded")]

    def unload_model(self, model_id: str) -> Dict[str, object]:
        """Unload one model and wait until the router reports it unloaded."""
        try:
            self._post_json("/models/unload", {"model": model_id})
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:400]
            return {"ok": False, "error": f"HTTP {e.code}: {detail}"}
        except (urllib.error.URLError, OSError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        # Wait for the LRU slot/VRAM to actually free before loading the next.
        deadline = time.time() + 60
        while time.time() < deadline:
            if model_id not in self._loaded_models():
                return {"ok": True, "model": model_id, "unloaded": True}
            time.sleep(0.3)
        return {"ok": True, "model": model_id, "unloaded": False,
                "warning": "unload still in progress after 60s"}

    def load_model(self, model_id: str, prompt: str = "hi",
                   max_tokens: int = 8) -> Dict[str, object]:
        """Load a model on demand, enforcing a single loaded model.

        With --models-max 1 llama will evict an idle LRU model automatically,
        but that path can block or race.  We therefore unload any loaded model
        ourselves first, wait for it to release VRAM, then load via the proper
        /models/load endpoint (no chat request, no token generation).
        """
        # 1) Always clear the way first: at most one model may be loaded.
        for current in self._loaded_models():
            if current != model_id:
                res = self.unload_model(current)
                if not res.get("ok"):
                    return {"ok": False, "error": f"卸载 {current} 失败: {res.get('error')}"}
        if model_id in self._loaded_models():
            return {"ok": True, "model": model_id, "already_loaded": True,
                    "backend_port": next((m["backend_port"] for m in self.list_models()
                                          if m["id"] == model_id), None)}
        # 2) Load via llama's dedicated endpoint.
        try:
            _, raw = self._post_json("/models/load", {"model": model_id}, timeout=180)
            result = json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:400]
            return {"ok": False, "error": f"HTTP {e.code}: {detail}"}
        except (urllib.error.URLError, OSError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        # 3) The load is asynchronous — poll until a real backend port appears.
        deadline = time.time() + 120
        backend = None
        while time.time() < deadline:
            for m in self.list_models():
                if m["id"] == model_id and m.get("backend_port"):
                    backend = m
                    break
            if backend:
                break
            time.sleep(0.5)
        loaded_now = self._loaded_models()
        if backend:
            return {"ok": True, "model": model_id,
                    "backend_port": backend["backend_port"],
                    "backend_url": backend["backend_url"],
                    "webui_url": self.base_url + "/?model=" + urllib.parse.quote(model_id),
                    "result": result,
                    "loaded_models": loaded_now}
        return {"ok": True, "model": model_id, "backend_port": None,
                "webui_url": self.base_url + "/?model=" + urllib.parse.quote(model_id),
                "warning": "load accepted but no backend port appeared yet",
                "result": result, "loaded_models": loaded_now}


def _ini_key(key: str) -> str:
    return re.sub(r"_", "-", key).strip("-")


def _ini_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def router_from_config(cfg_data: dict) -> Optional[LlamaRouterManager]:
    section = (cfg_data or {}).get("llama_router") or {}
    if not section.get("enabled"):
        return None
    return LlamaRouterManager(section)
