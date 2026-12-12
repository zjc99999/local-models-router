"""LMR core gateway: OpenAI-compatible routing plus a management Web API.

Design:
  * One engine runs at a time. Switching stops the old process by exact PID,
    starts the new one, and waits for its health endpoint.
  * Routes map a public model name to {engine, model_path, port, params}.
  * Requests are transparently proxied (including streaming) to the engine.
  * The same HTTP server also serves the Web console and its JSON API.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional

from . import adapters as adapters_mod
from . import config as cfg
from . import discovery
from . import portability
from . import environment
from . import runtime as runtime_mod
from . import stats as stats_mod
from . import llama_router as llama_router_mod
from . import symlinks as symlinks_mod
from . import route_templates as route_templates_mod
from .process import ProcessManager

WEB_DIR = Path(__file__).resolve().parent / "web"


class Gateway:
    def __init__(self):
        self.config = cfg.load_config()
        self._config_sig = self._config_signature()
        self.pm = ProcessManager(log_dir=str(cfg.logs_dir()))
        self.stats = stats_mod.StatsCollector()
        self._lock = threading.RLock()
        self._active: Optional[str] = None      # active route id
        # Restore the active route from the persisted state after a gateway
        # restart, so the dashboard can still show / stop an engine launched
        # in a previous run.
        state = cfg.load_state() or {}
        persisted_pid = state.get("pid")
        persisted_rid = state.get("active")
        if persisted_pid and persisted_rid and self.route_by_id(persisted_rid):
            # The engine was launched in a previous gateway run and is still
            # alive: adopt it so the dashboard can track and stop it.
            from .process import _pid_alive
            if _pid_alive(int(persisted_pid)):
                self.pm.adopt(persisted_rid, int(persisted_pid))
                self._active = persisted_rid
        self._bench_state: dict = {"running": False, "progress": 0, "total": 0, "results": [], "error": ""}
        # Startup progress tracker, polled by the Web UI during engine launches.
        # NOTE: must NOT share self._lock — ensure_route holds _lock for the
        # whole (multi-minute) health wait, which would block every poll.
        self._startup_lock = threading.Lock()
        self._startup_state: dict = {
            "running": False, "route_id": None, "model": None,
            "phase": "idle", "label": "", "progress": 0,
            "started": 0.0, "elapsed": 0.0, "timeout": 0,
            "error": "", "log_tail": [],
        }
        # Two-layer llama router manager (rebuilt on config reload)
        self._llama_router: Optional[llama_router_mod.LlamaRouterManager] = None
        self._sync_llama_router()

    def _sync_llama_router(self):
        """Recreate the llama router manager from the current config section."""
        section = self.config.get("llama_router") or {}
        if section.get("enabled") and self._llama_router is None:
            self._llama_router = llama_router_mod.LlamaRouterManager(section)
        elif not section.get("enabled"):
            self._llama_router = None
        elif self._llama_router is not None:
            old_port = self._llama_router.port
            self._llama_router.settings = section
            # Port change while running: restart the router on the new port so
            # health/status/proxy all agree with config (user request m02866).
            if old_port != self._llama_router.port and self._llama_router.is_running():
                self.log(f"llama 路由端口变更 {old_port} → {self._llama_router.port}，重启路由")
                self._llama_router.stop()
                self._llama_router.start()

    # ---------- config helpers ----------
    def _config_signature(self) -> tuple:
        """Signature of the on-disk config: (mtime_ns, size).

        Used to detect edits made by an external process / direct file edit
        without requiring a manual reload call.
        """
        try:
            st = cfg.config_path().stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return (0, 0)

    def reload_config(self, force: bool = False) -> dict:
        """Reload config from disk if it changed.

        Returns a short dict describing what happened, used by the API.
        When ``force`` is True reload unconditionally (manual button).
        """
        with self._lock:
            sig = self._config_signature()
            if force or sig != getattr(self, "_config_sig", None):
                old_routes = {r.get("id") for r in self.config.get("routes", [])}
                self.config = cfg.load_config()
                self._config_sig = sig
                self._sync_llama_router()
                new_routes = {r.get("id") for r in self.config.get("routes", [])}
                added = new_routes - old_routes
                if added:
                    self.log(f"配置热重载：新增 {len(added)} 条路由")
                return {"status": "ok", "reloaded": True, "routes": len(self.config.get("routes", []))}
            return {"status": "ok", "reloaded": False, "routes": len(self.config.get("routes", []))}

    def maybe_reload_config(self):
        """Auto-reload when config.json changed on disk (poll called per request).

        Also reconciles the active engine with the process that is truly
        running, so the dashboard/health never disagree with an engine that
        survived an interrupted startup.
        """
        sig = self._config_signature()
        if sig != getattr(self, "_config_sig", None):
            self.reload_config(force=True)
        self.reconcile_active()

    def save(self):
        cfg.save_config(self.config)
        self._sync_llama_router()
        # Our own write updates mtime; refresh signature so the next poll
        # doesn't treat it as an external edit.
        self._config_sig = self._config_signature()

    def route_by_name(self, name: str) -> Optional[dict]:
        name = (name or "").strip().lower()
        for route in self.config.get("routes", []):
            if route.get("name", "").lower() == name:
                return route
            for alias in route.get("aliases", []) or []:
                if alias.lower() == name:
                    return route
        return None

    def route_by_id(self, rid: str) -> Optional[dict]:
        return next((r for r in self.config.get("routes", []) if r.get("id") == rid), None)

    # ---------- auto-discover ----------
    def auto_discover_models(self) -> int:
        """Scan configured model roots and add newly found models as routes.

        Guarded by ``settings.auto_discover``.  Only files that are not
        already referenced by an existing route (by resolved path or file
        name) are added, so mount-point moves don't create duplicates.
        Returns the number of routes added.
        """
        settings = self.config.get("settings", {})
        if not settings.get("auto_discover", False):
            return 0
        # Two-layer llama router supersedes per-model auto-* routes: the single
        # 8005 router handles all GGUFs with on-demand backend ports. Skip
        # generating flat routes when it is active to avoid duplicate engines.
        if (self.config.get("llama_router") or {}).get("enabled"):
            return 0
        roots = settings.get("model_roots") or portability.DEFAULT_MODEL_ROOTS
        models = discovery.scan_models(roots)
        existing_paths = {
            str(Path(r.get("model_path", "")).resolve())
            for r in self.config.get("routes", [])
            if r.get("model_path")
        }
        existing_names = {
            Path(r.get("model_path", "")).name
            for r in self.config.get("routes", [])
            if r.get("model_path")
        }
        used_ports = {int(r.get("port") or 0) for r in self.config.get("routes", [])}
        # CUDA runtime path is Unix-only; Windows llama.cpp builds bundle the
        # DLLs next to the executable, so skip injecting LD_LIBRARY_PATH there.
        cuda_lib = ""
        if os.name != "nt":
            cuda_lib = os.path.expanduser(
                str(settings.get("llama_cuda_lib") or "~/app/llama/cuda/lib")
            )
        added = 0
        for m in models:
            low = m["name"].lower()
            # Skip projection heads, image models, split shards and non-GGUF
            # sidecars (safetensors/bin) — only full LLM GGUFs belong here.
            if low.startswith("mmproj") or "/image/" in m["path"].lower():
                continue
            if not low.endswith(".gguf"):
                continue
            if re.search(r"-\d{5}-of-\d{5}\.gguf$", low):
                continue
            if m.get("size_bytes", 0) < 500 * 1024 * 1024:
                continue
            if m["path"] in existing_paths or m["name"] in existing_names:
                continue
            params = discovery.infer_llama_params(m, used_ports)
            port = params["port"]
            while port in used_ports:
                port += 1
            used_ports.add(port)
            flags = []
            if params["cpu_moe"]:
                flags.append("--cpu-moe")
                flags.append(f"--moe-cache-mib {params['moe_cache_mib']}")
            name = m["name"].rsplit(".", 1)[0]
            route = {
                "id": f"auto-{params['model_id']}",
                "name": name,
                "aliases": [],
                "engine": "llama.cpp",
                "model_path": m["path"],
                "port": port,
                "ctx": params["ctx"],
                "ngl": params["ngl"],
                "native_webui": f"http://{self.config['gateway'].get('host', '127.0.0.1')}:{port}",
            }
            if flags:
                route["extra_vars"] = {"moe_flags": " ".join(flags)}
            if os.path.isdir(cuda_lib):
                route["env"] = {
                    "LD_LIBRARY_PATH": cuda_lib + (
                        os.pathsep + os.environ["LD_LIBRARY_PATH"]
                        if os.environ.get("LD_LIBRARY_PATH") else ""
                    )
                }
            tag = "MoE" if params["is_moe"] else "dense"
            self.log(
                f"自动发现: {name} [{tag}] ctx={params['ctx']} "
                f"moe_flags={' '.join(flags) or '-'} port={port}"
            )
            self.config.setdefault("routes", []).append(route)
            added += 1
        if added:
            self.save()
            self.log(f"启动自动发现：新增 {added} 条路由")
        return added

    # ---------- health ----------
    @staticmethod
    def health_ok(port: int, path: str = "/health", timeout: float = 2.0) -> bool:
        try:
            # Bypass any ambient HTTP proxy for localhost health checks: Python's
            # urllib does not honour CIDR entries in no_proxy (e.g. 127.0.0.0/8),
            # so it would route 127.0.0.1 through the proxy and always fail.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:
                return resp.status == 200
        except Exception:
            return False

    def active_info(self) -> dict:
        rid = self._active
        route = self.route_by_id(rid) if rid else None
        if not route:
            return {"active": None, "running": False, "port": None, "engine": None, "model": None}
        port = route.get("port")
        engine = route.get("engine")
        adapter = adapters_mod.get_adapter(engine, self.config.get("engines", []))
        health_path = adapter.health_path if adapter else "/health"
        running = self.health_ok(port, health_path) if port else False
        return {
            "active": rid,
            "model_name": route.get("name"),
            "running": running,
            "port": port,
            "engine": engine,
            "model_path": route.get("model_path"),
            "pid": self.pm.pid(rid),
        }

    def reconcile_active(self) -> None:
        """Reconcile in-memory ``_active`` with the engine that is truly running.

        ``_active`` can desync from reality when an engine is launched but the
        startup/health-wait path is interrupted (thread exit, client closed the
        request, gateway crash) before it records the active route. The managed
        child process survives, yet ``/health`` and the dashboard report "no
        engine loaded" because ``_active`` is still None. Called once per HTTP
        request so the UI, health endpoint and proxy converge on real state.

        Uses a non-blocking lock: during a long startup ``ensure_route`` holds
        the lock for the whole health-wait, and we must not stall the dashboard
        on it (the engine is being launched anyway, so no reconciliation is
        needed at that moment).
        """
        if not self._lock.acquire(blocking=False):
            return
        try:
            # 1) Active route points at a dead/unknown process -> forget it.
            if self._active:
                if self.pm.pid(self._active) and self.pm.is_running(self._active):
                    return  # consistent, nothing to do
                self.log(f"对账：活跃路由 {self._active} 的进程已退出，清除状态")
                self._active = None
                cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
            # 2) No active route but a managed engine is alive -> adopt it.
            for m in list(self.pm.all_info()):
                if not m or not m.get("running"):
                    continue
                rid = m.get("name")
                route = self.route_by_id(rid)
                if not route:
                    continue
                self._active = rid
                cfg.save_state({
                    "active": rid, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "pid": m.get("pid"),
                })
                self.log(f"对账：接管运行中的引擎 [{route.get('name')}] rid={rid} pid={m.get('pid')}")
                break
        finally:
            self._lock.release()

    # ---------- startup progress ----------
    def _startup_update(self, *, running: bool = None, route_id: str = None,
                        model: str = None, phase: str = None, label: str = None,
                        progress: int = None, error: str = None, reset: bool = False) -> None:
        """Update the mutable startup-progress snapshot without holding _lock.

        Polled via GET /api/startup. A dedicated lock keeps the snapshot
        self-consistent; it is never taken while _lock is held for long, so the
        dashboard stays responsive during a slow health-wait.
        """
        s = self._startup_state
        if reset:
            s.update({"running": False, "route_id": None, "model": None, "phase": "idle",
                      "label": "", "progress": 0, "started": 0.0, "elapsed": 0.0,
                      "timeout": 0, "error": "", "log_tail": []})
            return
        if running is not None:
            s["running"] = running
        if route_id is not None:
            s["route_id"] = route_id
        if model is not None:
            s["model"] = model
        if phase is not None:
            s["phase"] = phase
        if label is not None:
            s["label"] = label
        if progress is not None:
            s["progress"] = max(0, min(100, int(progress)))
        if error is not None:
            s["error"] = error
        if s.get("started"):
            s["elapsed"] = round(time.time() - s["started"], 1)

    def _startup_begin(self, route: dict) -> None:
        """Mark the start of a fresh (non-deduplicated) engine launch."""
        s = self._startup_state
        s["running"] = True
        s["route_id"] = route.get("id")
        s["model"] = route.get("name")
        s["phase"] = "preparing"
        s["label"] = "准备启动…"
        s["progress"] = 2
        s["error"] = ""
        s["started"] = time.time()
        s["elapsed"] = 0.0
        s["log_tail"] = []

    def startup_snapshot(self) -> dict:
        """Return a snapshot of the startup progress (for GET /api/startup)."""
        s = self._startup_state
        with self._startup_lock:
            out = dict(s)
        # Keep a short, live tail of the engine log so users see real load steps.
        rid = out.get("route_id")
        if rid:
            try:
                fp = cfg.logs_dir() / f"engine-{rid}.log"
                if fp.is_file():
                    with fp.open("rb") as fh:
                        fh.seek(0, os.SEEK_END)
                        fh.seek(max(0, fh.tell() - 64 * 1024))
                        lines = fh.read().decode("utf-8", "replace").splitlines()
                    out["log_tail"] = [ln[:300] for ln in lines[-12:]]
            except OSError:
                pass
        if out.get("running") and out.get("started"):
            out["elapsed"] = round(time.time() - out["started"], 1)
        return out

    # ---------- global single-engine guard ----------
    def _free_engines(self, keep: str = "") -> None:
        """Stop every inference engine except ``keep`` (global single-engine).

        ``keep`` may be ``"llama"`` (keep the llama router) or a seppia/strata
        route id; ``""`` stops both families. Caller must hold ``self._lock``.
        """
        stopped = False
        if keep != "llama":
            lr = self._llama_router
            if lr and lr.is_running():
                self.log("全局单引擎：停止 llama 路由（含其加载的模型）")
                lr.stop()
                stopped = True
        if self._active and self._active != keep:
            self.log(f"全局单引擎：停止路由 {self._active}")
            self.pm.stop(self._active)
            self._active = None
            cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
            stopped = True
        if stopped:
            settings = self.config.get("settings", {})
            if settings.get("gpu_wait_enabled", True):
                threshold = int(settings.get("gpu_wait_threshold_mib", 2500))
                self.log(f"等待显存释放（阈值 {threshold} MiB）…")
                portability.wait_gpu_free(
                    threshold_mib=threshold, timeout=90.0, interval=1.0, log=self.log,
                )

    # ---------- engine lifecycle ----------
    def stop_active(self) -> dict:
        with self._lock:
            had = bool(self._active) or bool(self._llama_router and self._llama_router.is_running())
            # 全局停止：同时停掉 llama 路由与 seppia/strata 路由。
            self._free_engines(keep="")
            cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"status": "ok", "stopped": had}

    def ensure_route(self, route: dict) -> int:
        """Ensure `route`'s engine is running; return its port."""
        rid = route["id"]
        port = int(route.get("port") or 0)
        if not port:
            raise RuntimeError(f"route '{route.get('name')}' has no port configured")
        adapter = adapters_mod.get_adapter(route.get("engine"), self.config.get("engines", []))
        health_path = adapter.health_path if adapter else "/health"

        # Already running and healthy?
        if self._active == rid and self.pm.is_running(rid) and self.health_ok(port, health_path):
            self._startup_update(running=True, route_id=rid, model=route.get("name"),
                                 phase="ready", label="引擎就绪", progress=100)
            return port

        # Reflect that a startup has begun even before we take the lock (the
        # wait for an existing launch happens in _start_with_progress).
        self._startup_begin(route)
        with self._lock:
            # Re-check inside lock (another thread may have switched).
            if self._active == rid and self.pm.is_running(rid) and self.health_ok(port, health_path):
                self._startup_update(phase="ready", label="引擎就绪", progress=100)
                return port
            # --- 全局单引擎：停掉 llama 路由与其它 seppia/strata 路由 ---
            # _free_engines also waits for VRAM when it stops anything.
            self._startup_update(phase="stopping", label="释放旧引擎与显存…", progress=8)
            self._free_engines(keep=rid)
            self._startup_update(phase="resolving", label="解析引擎与模型路径…", progress=15)

            if not adapter:
                raise RuntimeError(f"unknown engine '{route.get('engine')}' for route '{route.get('name')}'")

            configured_exe = route.get("executable_path") or next(
                (e.get("executable_path", "") for e in self.config.get("engines", []) if e.get("key") == route.get("engine")),
                "",
            )
            exe = adapter.resolved_executable(configured_exe)
            if not exe:
                raise RuntimeError(f"engine '{adapter.name}' executable not found; set its path in engine settings")

            # --- ③ resolve model_path against candidate mount roots ---
            settings = self.config.get("settings", {})
            raw_model = route.get("model_path", "")
            model_path = portability.resolve_model_path(
                raw_model, roots=settings.get("model_roots") or None
            )
            if model_path != raw_model:
                self.log(f"模型路径已重定位：{raw_model} -> {model_path}")

            ctx = {
                "exe": exe,
                "model": model_path,
                "port": port,
                "host": self.config["gateway"].get("host", "127.0.0.1"),
                "ctx": route.get("ctx", 8192),
                "ngl": route.get("ngl", 99),
                "gpu_mem": route.get("gpu_mem", 0.9),
            }
            ctx.update({k: v for k, v in (route.get("extra_vars") or {}).items()})
            command = adapter.build_command(ctx)
            log_line = " ".join(command)
            self.log(f"启动 [{route.get('name')}] engine={adapter.name}: {log_line}")
            self._startup_update(phase="launching", label="引擎进程已启动，开始加载模型…", progress=25)
            try:
                self.pm.start(
                    rid, command,
                    env=route.get("env") or None,
                    cwd=route.get("cwd") or None,
                    log_file=f"engine-{rid}.log",
                )
            except Exception as exc:
                self._startup_update(running=False, phase="error", label="启动失败",
                                     error=f"failed to launch engine: {exc}")
                raise RuntimeError(f"failed to launch engine: {exc}") from exc

            # Persist the launch immediately, before waiting for health.  If the
            # startup wait is interrupted, reconcile_active() can still adopt
            # the surviving process on the next request instead of reporting
            # "no engine loaded" while VRAM is in use.
            self._active = rid
            cfg.save_state({
                "active": rid, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "pid": self.pm.pid(rid),
            })

            timeout = int(route.get("startup_timeout", 300))
            deadline = time.time() + timeout
            self._startup_state["timeout"] = timeout
            # Loading occupies progress 25→95. Use a smooth time-based ramp so
            # the bar always advances even when the engine log is silent; a
            # short log line from /health can nudge it forward as tiers load.
            while time.time() < deadline:
                if self.health_ok(port, health_path):
                    self._active = rid
                    cfg.save_state({"active": rid, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": self.pm.pid(rid)})
                    self.log(f"后端 [{route.get('name')}] 就绪 port={port} pid={self.pm.pid(rid)}")
                    self._startup_update(running=True, phase="ready", label="引擎就绪",
                                         progress=100, error="")
                    return port
                if not self.pm.is_running(rid):
                    self._clear_failed_start(rid)
                    self._startup_update(running=False, phase="error", label="启动失败",
                                         error="engine exited during startup")
                    raise RuntimeError(f"engine exited during startup; see data/logs/engine-{rid}.log")
                loaded_frac = max(0.0, min(1.0, (time.time() - (self._startup_state["started"] or time.time())) / max(1, timeout)))
                # dwell at 25..90 while loading; jump to 95 on health just before ready
                self._startup_update(phase="loading", label="正在加载模型（可能持续数分钟）…",
                                     progress=int(25 + 65 * loaded_frac))
                time.sleep(1)
            self._clear_failed_start(rid)
            self._startup_update(running=False, phase="error", label="启动超时",
                                 error=f"engine startup timeout ({timeout}s)")
            raise RuntimeError(f"engine startup timeout ({timeout}s); see data/logs/engine-{rid}.log")

    def _clear_failed_start(self, rid: str) -> None:
        """Roll back state for an engine that failed/died during startup."""
        try:
            self.pm.stop(rid)
        except Exception:
            pass
        if self._active == rid:
            self._active = None
        cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
        self.log(f"后端 [{rid}] 启动失败，已清理状态")

    # ---------- logging ----------
    def log(self, message: str) -> None:
        cfg.logs_dir().mkdir(parents=True, exist_ok=True)
        path = cfg.logs_dir() / "gateway.log"
        try:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
        except OSError:
            pass

    # ---------- proxy ----------
    def proxy(self, handler: "Handler", raw: bytes, path: str) -> None:
        started = time.monotonic()
        error = False
        usage = None
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            handler.send_json(400, {"error": "invalid json"})
            return
        route = self.route_by_name(body.get("model", ""))
        # Two-layer llama router: a model discovered by the router is not in
        # config.routes.  Load it (unloading any current model first) and proxy
        # straight to the 5-digit backend port llama assigned.
        using_llama_router = False
        if route is None and self._llama_router and self._llama_router.is_running():
            model_name = body.get("model", "")
            known = {m["id"] for m in self._llama_router.list_models()}
            if model_name in known:
                # 全局单引擎：加载 llama 模型前先停掉 seppia/strata 路由。
                with self._lock:
                    self._free_engines(keep="llama")
                res = self._llama_router.load_model(model_name, prompt="hi", max_tokens=1)
                if not res.get("ok"):
                    handler.send_json(502, {"error": res.get("error", "llama load failed")})
                    return
                port = res.get("backend_port")
                if not port:
                    handler.send_json(502, {"error": "llama router did not allocate a backend port"})
                    return
                using_llama_router = True
                self.log(f"llama 路由按需加载 {model_name} → :{port}")
                engine = "llama.cpp"
        if route is None and not using_llama_router:
            default = self.config["settings"].get("default_model", "")
            route = self.route_by_name(default) if default else None
        if route is None and not using_llama_router:
            handler.send_json(404, {"error": f"no route for model '{body.get('model')}'"})
            return
        if not using_llama_router:
            engine = route.get("engine", "")
        try:
            if not using_llama_router:
                port = self.ensure_route(route)
        except Exception as exc:
            error = True
            self.log(f"路由失败: {exc}")
            handler.send_json(503, {"error": str(exc)})
            self.stats.record(body.get("model", ""), engine, None, (time.monotonic() - started) * 1000, True)
            return

        target = f"http://127.0.0.1:{port}{path}"
        req = urllib.request.Request(
            target, data=raw,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            resp = opener.open(req, timeout=int(self.config["gateway"].get("request_timeout", 600)))
            handler.send_response(resp.status)
            for key, value in resp.headers.items():
                if key.lower() not in ("transfer-encoding", "connection", "content-length"):
                    handler.send_header(key, value)
            handler.send_header("Connection", "close")
            handler.end_headers()
            buf = bytearray()
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                try:
                    handler.wfile.write(chunk)
                    handler.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    break
            # Best-effort usage extraction from non-streaming responses.
            try:
                payload = json.loads(bytes(buf).decode("utf-8", "replace"))
                usage = payload.get("usage")
            except Exception:
                pass
        except urllib.error.HTTPError as exc:
            error = True
            body = exc.read()
            handler.send_response(exc.code)
            handler.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(body)
        except Exception as exc:
            error = True
            handler.send_json(502, {"error": f"backend request failed: {exc}"})
        finally:
            self.stats.record(
                body.get("model", ""), engine, usage,
                (time.monotonic() - started) * 1000, error,
            )

    # ---------- benchmark ----------
    def benchmark(self, route_id: str, engine_key: str, prompt: str, max_tokens: int) -> dict:
        """Run a short generation against one route; return timing metrics."""
        route = dict(self.route_by_id(route_id) or {})
        if not route:
            raise RuntimeError(f"route '{route_id}' not found")
        route["engine"] = engine_key
        port = self.ensure_route(route)
        adapter = adapters_mod.get_adapter(engine_key, self.config.get("engines", []))
        chat_path = adapter.chat_path if adapter else "/v1/chat/completions"
        payload = {
            "model": route.get("name", "test"),
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "stream": False,
            "temperature": 0,
        }
        raw = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{chat_path}", data=raw,
            headers={"Content-Type": "application/json"}, method="POST")
        t0 = time.monotonic()
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        elapsed = time.monotonic() - t0
        usage = data.get("usage", {}) or {}
        completion = int(usage.get("completion_tokens", 0) or 0)
        text = ""
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            pass
        return {
            "route_id": route_id,
            "engine": engine_key,
            "model": route.get("name"),
            "total_seconds": round(elapsed, 3),
            "completion_tokens": completion,
            "tokens_per_second": round(completion / elapsed, 2) if elapsed > 0 else 0,
            "sample": text[:200],
        }

    def benchmark_batch(self, tasks: list) -> None:
        state = self._bench_state
        state.update(running=True, progress=0, total=len(tasks), results=[], error="")
        for task in tasks:
            try:
                result = self.benchmark(
                    task["route_id"], task["engine_key"],
                    task.get("prompt", "用一句话介绍你自己。"),
                    int(task.get("max_tokens", 48)),
                )
                state["results"].append(result)
            except Exception as exc:
                state["results"].append({
                    "route_id": task.get("route_id"),
                    "engine": task.get("engine_key"),
                    "error": str(exc),
                })
                self.log(f"基准测试失败: {exc}")
            state["progress"] += 1
        state["running"] = False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    gateway: Gateway

    def log_message(self, fmt, *args):
        pass  # Suppress default stderr access log; gateway.log handles it.

    @staticmethod
    def _profile_paths(g, engine_only: bool = False):
        """Profile paths referenced by routes in the current config."""
        return {
            (r.get("extra_vars") or {}).get("profile")
            for r in g.config.get("routes", [])
            if (not engine_only or r.get("engine") == "strata")
            and (r.get("extra_vars") or {}).get("profile")
        }

    # ---------- response helpers ----------
    def send_json(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_file(self, path: Path, ctype: str = "text/html; charset=utf-8") -> None:
        try:
            body = path.read_bytes()
        except OSError:
            self.send_json(404, {"error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _auth_ok(self) -> bool:
        security = self.gateway.config.get("security", {})
        token = (security.get("token") or "").strip()
        if not token:
            return True
        header = self.headers.get("Authorization", "")
        return header == f"Bearer {token}" or self.headers.get("X-LMR-Token") == token

    # ---------- GET ----------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self.send_file(WEB_DIR / "index.html")
            return
        # Static assets
        if path.startswith("/assets/"):
            rel = Path(path.lstrip("/"))
            target = (WEB_DIR / rel).resolve()
            if WEB_DIR.resolve() in target.parents and target.is_file():
                suffix = target.suffix.lower()
                ctype = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}.get(suffix, "application/octet-stream")
                self.send_file(target, ctype)
            else:
                self.send_json(404, {"error": "not found"})
            return
        if path in ("/chat", "/logs/view"):
            name = "chat.html" if path == "/chat" else "logs.html"
            self.send_file(WEB_DIR / name)
            return

        if not self._auth_ok():
            self.send_json(401, {"error": "unauthorized"})
            return

        g = self.gateway
        g.maybe_reload_config()
        if path in ("/health", "/v1/health"):
            info = g.active_info()
            cfg_web = g.config["gateway"]
            host = cfg_web.get("host", "127.0.0.1")
            port = cfg_web.get("port", 8080)
            running = info["running"]
            native = None
            if running and info.get("port"):
                adapter = adapters_mod.get_adapter(info.get("engine"), g.config.get("engines", []))
                if adapter and adapter.api_base_override:
                    native = adapter.api_base_override
                else:
                    native = f"http://{host}:{info['port']}"
            # "degraded" here means only "no engine loaded yet", NOT that the
            # gateway itself is down.  auto_tune_df2.py relies on HTTP 503 as
            # this signal, so keep the status code; add explicit fields so the
            # UI can say "网关就绪 / 未加载引擎" instead of the misleading
            # "后端未运行".  The llama router is an independent second layer.
            lr_info = None
            if g._llama_router and g._llama_router.is_running():
                lr_info = {"running": True, "base_url": g._llama_router.base_url,
                           "port": g._llama_router.port,
                           "loaded": [m["id"] for m in g._llama_router.list_models()
                                      if m.get("loaded")]}
            self.send_json(200 if running else 503, {
                "status": "ok" if running else "degraded",
                "gateway": f"http://{host}:{port}",
                "gateway_ready": True,
                "engine_loaded": running,
                "llama_router": lr_info,
                "active": info["active"],
                "active_model": info.get("model_name"),
                "port": info.get("port"),
                "engine": info.get("engine"),
                "pid": info.get("pid"),
                "native_webui": native,
                "startup": g.startup_snapshot(),
            })
        elif path in ("/v1/models", "/models"):
            data = []
            seen_ids = set()
            for r in g.config.get("routes", []):
                rid = r.get("name")
                if rid:
                    seen_ids.add(rid)
                data.append({
                    "id": rid, "object": "model", "owned_by": "lmr",
                    "engine": r.get("engine"), "port": r.get("port"),
                    "aliases": r.get("aliases", []),
                    "native_webui": r.get("native_webui")
                    or f"http://{g.config['gateway'].get('host', '127.0.0.1')}:{r['port']}"
                    if r.get("port") else None,
                })
            # Aggregate the llama router's GGUF list so agents pointed at the
            # single 8080 gateway can discover and use any llama model too.
            # Without this, /v1/models only exposed the 3 static SePPia/Strata
            # routes (user report m02866) even though chat proxying worked.
            if g._llama_router and g._llama_router.is_running():
                for m in g._llama_router.list_models():
                    mid = m.get("id")
                    if not mid or mid in seen_ids:
                        continue
                    seen_ids.add(mid)
                    entry = {
                        "id": mid, "object": "model", "owned_by": "llama-router",
                        "engine": "llama.cpp", "port": g._llama_router.port,
                        "backend_port": m.get("backend_port"),
                        "aliases": [],
                        "native_webui": g._llama_router.base_url + "/?model=" + urllib.parse.quote(mid),
                        "multimodal": bool(m.get("multimodal")),
                    }
                    data.append(entry)
            self.send_json(200, {"object": "list", "data": data})
        elif path == "/api/environment":
            self.send_json(200, environment.get_environment())
        elif path == "/api/config":
            self.send_json(200, g.config)
        elif path in ("/api/engines", "/api/engines/detect"):
            self.send_json(200, {"engines": adapters_mod.detect_engines(g.config)})
        elif path == "/api/models/discover":
            roots = qs.get("root", [])
            if roots:
                roots = [p for value in roots for p in value.split(",") if p.strip()]
            if not roots:
                roots = g.config.get("settings", {}).get("model_roots") or portability.DEFAULT_MODEL_ROOTS
            models = discovery.scan_models(roots)
            used_ports = {int(r.get("port") or 0) for r in g.config.get("routes", [])}
            for m in models:
                m["llama_params"] = discovery.infer_llama_params(m, used_ports)
                used_ports.add(m["llama_params"]["port"])
            self.send_json(200, {"models": models})
        elif path == "/api/routes":
            self.send_json(200, {"routes": g.config.get("routes", []), "active": g.active_info()})
        elif path == "/api/route-templates":
            self.send_json(200, {"templates": route_templates_mod.list_templates()})
        elif path == "/api/profiles":
            # List the run-config JSON files referenced by routes, so the UI
            # can show each profile path and offer to open/edit it.
            profiles = []
            seen = set()
            for r in g.config.get("routes", []):
                p = (r.get("extra_vars") or {}).get("profile")
                if p and p not in seen and os.path.isfile(p):
                    seen.add(p)
                    try:
                        content = Path(p).read_text(encoding="utf-8")
                        json.loads(content)
                        valid = True
                    except Exception:
                        valid = False
                    profiles.append({"path": p, "name": os.path.basename(p), "valid": valid,
                                     "route": r.get("name") or r.get("id")})
            self.send_json(200, {"profiles": profiles})
        elif path == "/api/profile":
            # Read one profile JSON by exact path. Only files that are already
            # referenced by a route may be read — no arbitrary filesystem access.
            p = qs.get("path", [""])[0]
            allowed = self._profile_paths(g)
            if not p or p not in allowed or not os.path.isfile(p):
                self.send_json(404, {"error": "profile not found or not referenced by a route"})
                return
            try:
                content = Path(p).read_text(encoding="utf-8")
                json.loads(content)
            except Exception as exc:
                self.send_json(400, {"error": f"profile is not valid JSON: {exc}"})
                return
            self.send_json(200, {"path": p, "content": content})
        elif path == "/api/stats":
            self.send_json(200, g.stats.snapshot())
        elif path == "/api/benchmark":
            self.send_json(200, g._bench_state)
        elif path == "/api/startup":
            self.send_json(200, g.startup_snapshot())
        elif path == "/api/logs/list":
            logs = []
            for fp in sorted(cfg.logs_dir().glob("*.log")):
                logs.append({"name": fp.name, "size": fp.stat().st_size, "mtime": fp.stat().st_mtime})
            self.send_json(200, {"logs": logs})
        elif path == "/api/logs/tail":
            name = os.path.basename(qs.get("file", ["gateway.log"])[0])
            if not name.endswith(".log") or "/" in name or ".." in name:
                self.send_json(400, {"error": "invalid log file"})
                return
            fp = cfg.logs_dir() / name
            if not fp.is_file():
                self.send_json(404, {"error": "log not found"})
                return
            lines = max(1, min(int(qs.get("lines", ["200"])[0]), 2000))
            with fp.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 200 * 1024))
                tail = fh.read().decode("utf-8", "replace").splitlines()
            self.send_json(200, {"name": name, "lines": tail[-lines:], "size": size})
        elif path == "/api/processes":
            self.send_json(200, {"processes": g.pm.all_info(), "active": g._active})
        elif path == "/api/runtime":
            self.send_json(200, runtime_mod.snapshot(g.pm.all_info(), g._active, g.config.get("routes", [])))
        elif path == "/api/llama/status":
            lr = g._llama_router
            if not lr:
                self.send_json(200, {"enabled": False, "running": False,
                                     "message": "llama_router 未启用"})
                return
            self.send_json(200, {
                "enabled": True,
                "running": lr.is_running(),
                "port": lr.port,
                "base_url": lr.base_url,
                "models": lr.list_models() if lr.is_running() else [],
                "preset_path": str(lr._preset_path()),
                "models_max": lr.settings.get("models_max", 1),
                "autoload": False,
                "models_roots": lr._model_roots(),
                "multimodal": lr._multimodal_map,
            })
        elif path == "/api/llama/preset":
            lr = g._llama_router
            if not lr:
                self.send_json(400, {"error": "llama_router 未启用"})
                return
            pp = lr._preset_path()
            content = pp.read_text(encoding="utf-8") if pp.is_file() else ""
            self.send_json(200, {"path": str(pp), "content": content})
        elif path == "/api/symlinks":
            self.send_json(200, symlinks_mod.list_links(qs.get("root", [""])[0]))
        elif path == "/api/symlinks/rules":
            self.send_json(200, {"rules": symlinks_mod.load_rules()})
        else:
            self.send_json(404, {"error": "not found"})

    # ---------- POST ----------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""

        if not self._auth_ok():
            self.send_json(401, {"error": "unauthorized"})
            return

        g = self.gateway
        g.maybe_reload_config()
        # Engine proxy endpoints (OpenAI-compatible)
        if path in ("/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/responses"):
            g.proxy(self, raw, parsed.path)
            return

        try:
            body = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            self.send_json(400, {"error": "invalid json"})
            return

        if path in ("/use", "/v1/use"):
            name = body.get("model", "")
            route = g.route_by_name(name) or g.route_by_id(name)
            if not route:
                self.send_json(404, {"error": f"no route for '{name}'"})
                return
            try:
                port = g.ensure_route(route)
                adapter = adapters_mod.get_adapter(route.get("engine"), g.config.get("engines", []))
                native = None
                if adapter and adapter.api_base_override:
                    native = adapter.api_base_override
                elif port:
                    native = f"http://{g.config['gateway'].get('host','127.0.0.1')}:{port}"
                self.send_json(200, {"status": "ok", "active": route.get("id"), "port": port, "native_webui": native})
            except Exception as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/profile":
            p = body.get("path", "")
            content = body.get("content", "")
            # Only allow writing JSON files that are already referenced as a
            # strata route profile — never an arbitrary path.
            allowed = self._profile_paths(g, engine_only=True)
            if p not in allowed or not p.lower().endswith(".json"):
                self.send_json(400, {"error": "path is not a configured strata profile"})
                return
            try:
                parsed = json.loads(content)
                if not isinstance(parsed, dict):
                    raise ValueError("profile must be a JSON object")
            except Exception as exc:
                self.send_json(400, {"error": f"profile is not valid JSON: {exc}"})
                return
            fp = Path(p)
            if not fp.is_file():
                self.send_json(404, {"error": "profile file not found"})
                return
            try:
                # Atomic write: same pattern as config.save_config.
                tmp = fp.with_suffix(fp.suffix + ".tmp")
                tmp.write_text(json.dumps(parsed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp, fp)
            except Exception as exc:
                self.send_json(400, {"error": f"failed to write profile: {exc}"})
                return
            g.log(f"已更新 strata profile: {p}")
            self.send_json(200, {"status": "ok", "path": p})
        elif path == "/api/config":
            g.config = body
            g.save()
            self.send_json(200, {"status": "ok"})
        elif path == "/api/config/reload":
            result = g.reload_config(force=True)
            self.send_json(200, result)
        elif path == "/api/models/auto-discover":
            added = g.auto_discover_models()
            self.send_json(200, {"status": "ok", "added": added, "routes": len(g.config.get("routes", []))})
        elif path == "/api/config/reset":
            g.config = cfg.reset_config()
            self.send_json(200, {"status": "ok", "config": g.config})
        elif path == "/api/config/import":
            source = body.get("path", "")
            try:
                g.config = cfg.import_config(source)
                self.send_json(200, {"status": "ok", "config": g.config})
            except Exception as exc:
                self.send_json(400, {"error": str(exc)})
        elif path == "/api/config/export":
            destination = body.get("path", "")
            try:
                cfg.export_config(destination)
                self.send_json(200, {"status": "ok", "path": destination})
            except Exception as exc:
                self.send_json(400, {"error": str(exc)})
        elif path == "/api/engines":
            engine = dict(body)
            engines = g.config.setdefault("engines", [])
            existing = next((i for i, e in enumerate(engines) if e.get("key") == engine.get("key")), None)
            if existing is None:
                engines.append(engine)
            else:
                engines[existing] = engine
            g.save()
            self.send_json(200, {"status": "ok"})
        elif path == "/api/engines/delete":
            key = body.get("key")
            g.config["engines"] = [e for e in g.config.get("engines", []) if e.get("key") != key]
            g.save()
            self.send_json(200, {"status": "ok"})
        elif path == "/api/routes":
            route = dict(body)
            route.setdefault("id", route.get("name", str(int(time.time()))))
            routes = g.config.setdefault("routes", [])
            idx = next((i for i, r in enumerate(routes) if r.get("id") == route["id"]), None)
            if idx is None:
                routes.append(route)
            else:
                routes[idx] = route
            g.save()
            self.send_json(200, {"status": "ok", "route": route})
        elif path == "/api/route-templates/import":
            # Materialise a template as a brand-new profile + route. Does not
            # overwrite anything; the returned route is opened in the edit
            # modal so the user reviews it before clicking 保存.
            key = body.get("key")
            try:
                result = route_templates_mod.import_template(key, g.config)
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
                return
            except Exception as exc:  # profile/symlink IO errors
                self.send_json(500, {"error": str(exc)})
                return
            self.send_json(200, {"status": "ok", **result})
        elif path == "/api/routes/delete":
            rid = body.get("id")
            if g._active == rid:
                g.stop_active()
            g.config["routes"] = [r for r in g.config.get("routes", []) if r.get("id") != rid]
            g.save()
            self.send_json(200, {"status": "ok"})
        elif path == "/api/stop":
            self.send_json(200, g.stop_active())
        elif path == "/api/llama/settings":
            # Persist llama-router settings (port/host/models_roots/models_max/
            # cuda_lib/executable/preset_overrides/extra_args) to config.json.
            # Changing the port requires a router restart to take effect; the
            # UI calls stop -> settings -> start when the port changes.
            section = dict(g.config.get("llama_router") or {})
            allowed = ("port", "host", "models_max", "models_roots",
                       "preset_overrides", "extra_args", "cuda_lib", "executable")
            for k in allowed:
                if k in body:
                    section[k] = body[k]
            section["enabled"] = True
            g.config["llama_router"] = section
            g.save()
            self.send_json(200, {"status": "ok", "llama_router": section})
        elif path == "/api/llama/start":
            lr = g._llama_router
            # Persist any settings the UI passed so port/roots edits survive.
            section = dict(g.config.get("llama_router") or {})
            changed = False
            for k in ("port", "host", "models_max", "models_roots",
                      "preset_overrides", "extra_args", "cuda_lib", "executable"):
                if k in body and section.get(k) != body[k]:
                    section[k] = body[k]
                    changed = True
            section["enabled"] = True
            if changed or not lr:
                g.config["llama_router"] = section
                g.save()
                lr = g._llama_router
            if not lr:
                self.send_json(400, {"error": "llama_router 未启用"})
                return
            # 全局单引擎：启动 llama 前先停掉 seppia/strata 路由并等待显存。
            with g._lock:
                g._free_engines(keep="llama")
            self.send_json(200, lr.start())
        elif path == "/api/llama/stop":
            lr = g._llama_router
            if not lr:
                self.send_json(400, {"error": "llama_router 未启用"})
                return
            self.send_json(200, lr.stop())
        elif path == "/api/llama/preset":
            lr = g._llama_router
            if not lr:
                self.send_json(400, {"error": "llama_router 未启用"})
                return
            section = dict(g.config.get("llama_router") or {})
            if body.get("overrides"):
                lr.settings["preset_overrides"] = body["overrides"]
                section["preset_overrides"] = body["overrides"]
            if body.get("models_roots"):
                lr.settings["models_roots"] = body["models_roots"]
                section["models_roots"] = body["models_roots"]
            g.config["llama_router"] = section
            g.save()
            self.send_json(200, lr.generate_preset())
        elif path == "/api/llama/load":
            lr = g._llama_router
            if not lr:
                self.send_json(400, {"error": "llama_router 未启用"})
                return
            model_id = body.get("model", "")
            if not model_id:
                self.send_json(400, {"error": "缺少 model 参数"})
                return
            if body.get("unload"):
                self.send_json(200, lr.unload_model(model_id))
                return
            # 全局单引擎：手动加载 llama 模型前停掉 seppia/strata 路由。
            with g._lock:
                g._free_engines(keep="llama")
            self.send_json(200, lr.load_model(model_id, body.get("prompt", "hi"),
                                              int(body.get("max_tokens") or 8)))
        elif path == "/api/llama/unload":
            lr = g._llama_router
            if not lr:
                self.send_json(400, {"error": "llama_router 未启用"})
                return
            model_id = body.get("model", "")
            if not model_id:
                self.send_json(400, {"error": "缺少 model 参数"})
                return
            self.send_json(200, lr.unload_model(model_id))
        elif path == "/api/process/kill":
            pid = int(body.get("pid") or 0)
            if pid <= 0:
                self.send_json(400, {"error": "invalid pid"})
                return
            # Only kill a PID we actually launched, or an inference engine
            # process detected by cmdline — never a random PID from the user.
            from .runtime import classify, list_processes
            managed = next((m for m in g.pm.all_info() if m.get("pid") == pid), None)
            found = next((p for p in list_processes() if p["pid"] == pid), None)
            allowed = bool(managed) or bool(found and classify(found["cmd"]))
            if not allowed:
                self.send_json(403, {"error": "PID is not a managed or recognized engine process"})
                return
            if managed:
                stopped = g.pm.stop(managed["name"])
                if g._active == managed["name"]:
                    g._active = None
                    cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
            else:
                try:
                    if os.name == "nt":
                        # Windows has no SIGTERM delivery to arbitrary PIDs;
                        # taskkill /PID is the supported way. /T also stops
                        # child processes so the whole engine is released.
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=15, check=False,
                        )
                        stopped = True
                    else:
                        import signal
                        os.kill(pid, signal.SIGTERM)
                        stopped = True
                except (ProcessLookupError, PermissionError, OSError, subprocess.SubprocessError) as exc:
                    stopped = False
                    g.log(f"停止 PID {pid} 失败: {exc}")
            g.log(f"已停止 PID {pid}（{'LMR 托管' if managed else '外部进程'}）")
            self.send_json(200, {"status": "ok", "pid": pid, "stopped": stopped})
        elif path == "/api/benchmark":
            if g._bench_state["running"]:
                self.send_json(409, {"error": "benchmark already running"})
                return
            tasks = body.get("tasks", [])
            if not tasks:
                self.send_json(400, {"error": "no tasks"})
                return
            threading.Thread(target=g.benchmark_batch, args=(tasks,), daemon=True).start()
            self.send_json(200, {"status": "started", "total": len(tasks)})
        elif path == "/api/stats/reset":
            g.stats.reset()
            self.send_json(200, {"status": "ok"})
        elif path == "/api/symlinks/fix":
            result = symlinks_mod.fix(body.get("root", ""), body.get("items", []))
            if "error" not in result and result.get("fixed"):
                g.log(f"修复软链接 {result['fixed']} 项")
            self.send_json(200, result)
        elif path == "/api/symlinks/fix-all":
            result = symlinks_mod.fix_all(body.get("root", ""))
            if "error" not in result and result.get("fixed"):
                g.log(f"批量修复断链 {result['fixed']} 项")
            self.send_json(200, result)
        elif path == "/api/symlinks/create":
            result = symlinks_mod.create(
                body.get("root", ""), body.get("link_path", ""), body.get("target", ""),
                force=bool(body.get("force")), allow_broken=bool(body.get("allow_broken")))
            if result.get("ok"):
                g.log(f"创建软链接 {result['path']} → {result['target']}")
            self.send_json(200, result)
        elif path == "/api/symlinks/delete":
            result = symlinks_mod.delete(body.get("root", ""), body.get("rel", ""))
            if result.get("ok"):
                g.log(f"删除软链接 {result['path']}")
            self.send_json(200, result)
        elif path == "/api/symlinks/rules":
            self.send_json(200, {"rules": symlinks_mod.save_rules(body.get("rules", []))})
        else:
            self.send_json(404, {"error": "not found"})


def serve(gateway: Gateway, host: str = "127.0.0.1", port: int = 8080) -> None:
    Handler.gateway = gateway
    server = ThreadingHTTPServer((host, port), Handler)
    gateway.log(f"网关已启动 http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        gateway.pm.stop_all()
        server.server_close()
