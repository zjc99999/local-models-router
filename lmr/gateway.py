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
from . import environment
from . import runtime as runtime_mod
from . import stats as stats_mod
from .process import ProcessManager

WEB_DIR = Path(__file__).resolve().parent / "web"


class Gateway:
    def __init__(self):
        self.config = cfg.load_config()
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

    # ---------- config helpers ----------
    def reload_config(self):
        self.config = cfg.load_config()

    def save(self):
        cfg.save_config(self.config)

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

    # ---------- engine lifecycle ----------
    def stop_active(self) -> dict:
        with self._lock:
            if self._active:
                self.pm.stop(self._active)
                self._active = None
                cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
                return {"status": "ok", "stopped": True}
            # Also clear any stale state file.
            cfg.save_state({"active": None, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"status": "ok", "stopped": False}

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
            if self._active:
                self.pm.stop(self._active)
                self._active = None

            if not adapter:
                raise RuntimeError(f"unknown engine '{route.get('engine')}' for route '{route.get('name')}'")

            configured_exe = route.get("executable_path") or next(
                (e.get("executable_path", "") for e in self.config.get("engines", []) if e.get("key") == route.get("engine")),
                "",
            )
            exe = adapter.resolved_executable(configured_exe)
            if not exe:
                raise RuntimeError(f"engine '{adapter.name}' executable not found; set its path in engine settings")

            ctx = {
                "exe": exe,
                "model": route.get("model_path", ""),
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
        if route is None:
            default = self.config["settings"].get("default_model", "")
            route = self.route_by_name(default) if default else None
        if route is None:
            handler.send_json(404, {"error": f"no route for model '{body.get('model')}'"})
            return
        engine = route.get("engine", "")
        try:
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
            self.send_json(200 if running else 503, {
                "status": "ok" if running else "degraded",
                "gateway": f"http://{host}:{port}",
                "active": info["active"],
                "active_model": info.get("model_name"),
                "port": info.get("port"),
                "engine": info.get("engine"),
                "pid": info.get("pid"),
                "native_webui": native,
            })
        elif path in ("/v1/models", "/models"):
            data = []
            for r in g.config.get("routes", []):
                data.append({
                    "id": r.get("name"), "object": "model", "owned_by": "lmr",
                    "engine": r.get("engine"), "port": r.get("port"),
                    "aliases": r.get("aliases", []),
                })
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
                roots = [str(Path.home())]
            self.send_json(200, {"models": discovery.scan_models(roots)})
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
                import signal
                try:
                    os.kill(pid, signal.SIGTERM)
                    stopped = True
                except (ProcessLookupError, PermissionError, OSError) as exc:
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
