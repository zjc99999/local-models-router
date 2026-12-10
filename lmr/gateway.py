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
        """Auto-reload when config.json changed on disk (poll called per request)."""
        sig = self._config_signature()
        if sig != getattr(self, "_config_sig", None):
            self.reload_config(force=True)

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
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:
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
            return port

        with self._lock:
            # Re-check inside lock (another thread may have switched).
            if self._active == rid and self.pm.is_running(rid) and self.health_ok(port, health_path):
                return port
            # --- 全局单引擎：停掉 llama 路由与其它 seppia/strata 路由 ---
            # _free_engines also waits for VRAM when it stops anything.
            self._free_engines(keep=rid)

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
            try:
                self.pm.start(
                    rid, command,
                    env=route.get("env") or None,
                    cwd=route.get("cwd") or None,
                    log_file=f"engine-{rid}.log",
                )
            except Exception as exc:
                raise RuntimeError(f"failed to launch engine: {exc}") from exc

            timeout = int(route.get("startup_timeout", 300))
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.health_ok(port, health_path):
                    self._active = rid
                    cfg.save_state({"active": rid, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": self.pm.pid(rid)})
                    self.log(f"后端 [{route.get('name')}] 就绪 port={port} pid={self.pm.pid(rid)}")
                    return port
                if not self.pm.is_running(rid):
                    raise RuntimeError(f"engine exited during startup; see data/logs/engine-{rid}.log")
                time.sleep(1)
            raise RuntimeError(f"engine startup timeout ({timeout}s); see data/logs/engine-{rid}.log")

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
            resp = urllib.request.urlopen(req, timeout=int(self.config["gateway"].get("request_timeout", 600)))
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
        elif path == "/api/stats":
            self.send_json(200, g.stats.snapshot())
        elif path == "/api/benchmark":
            self.send_json(200, g._bench_state)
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

        if path == "/api/config":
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
