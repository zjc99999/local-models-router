"""Focused test for the engine startup-progress tracker (v1.2.1).

Uses a temp LMR_DATA_DIR and a fake executable that sleeps before answering
/health, so no real GPU / model is needed. Run: python3 tests/startup_progress_test.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

tmp = tempfile.mkdtemp(prefix="lmr-startup-test-")
os.environ["LMR_DATA_DIR"] = tmp

from lmr import config, gateway as gw_mod  # noqa: E402

PORT = 18191
MODEL_PORT = 18192
FAKE = Path(tmp) / "fake_engine.py"
# Give the script a shebang so subprocess can exec it directly.
FAKE.write_text(f'''\
#!/usr/bin/env python3
import http.server, sys, time
time.sleep(2)  # simulate a slow model load
print("fake engine: model loaded", flush=True)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", {MODEL_PORT}), H).serve_forever()
''', encoding="utf-8")
FAKE.chmod(0o755)

config.save_config({
    "gateway": {"host": "127.0.0.1", "port": PORT, "token": ""},
    "engines": [{"key": "fake", "name": "Fake", "executable": "fake_engine",
                 "executable_path": str(FAKE), "health_path": "/health",
                 "start_template": '"${exe}" --port ${port}'}],
    "routes": [{"id": "fake-route", "name": "fake-model", "engine": "fake",
                "port": MODEL_PORT, "model_path": "/tmp/model.gguf",
                "startup_timeout": 20}],
    "settings": {},
    "security": {},
})

g = gw_mod.Gateway()
gw_mod.Handler.gateway = g
server = gw_mod.ThreadingHTTPServer(("127.0.0.1", PORT), gw_mod.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
time.sleep(0.3)
# Make sure the fake engine's health port is free before starting (a prior
# failed test run may have left a detached engine holding the port).
s = __import__("socket").socket()
try:
    s.bind(("127.0.0.1", MODEL_PORT))
except OSError:
    import subprocess
    subprocess.run(["fuser", "-k", f"{MODEL_PORT}/tcp"], capture_output=True)
    time.sleep(0.3)
finally:
    s.close()

# Fire /use in a background thread; simulate the UI polling /api/startup while
# the POST is still blocked in ensure_route.
result = {}
def do_use():
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"http://127.0.0.1:{PORT}/use",
                                   data=json.dumps({"model": "fake-model"}).encode(),
                                   headers={"Content-Type": "application/json"}),
            timeout=15,
        ) as r:
            result["body"] = json.loads(r.read())
    except Exception as e:
        result["error"] = str(e)
t = threading.Thread(target=do_use, daemon=True)
t.start()

seen_phases, seen_progress = [], []
for _ in range(20):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/startup", timeout=2) as r:
            s = json.loads(r.read())
        seen_phases.append(s["phase"])
        seen_progress.append(s["progress"])
        if s["phase"] == "loading":
            assert s["label"] and 25 <= s["progress"] <= 95, s
    except Exception as e:
        print("poll error", e)
    time.sleep(0.25)
t.join(timeout=12)

assert "error" not in result, result
assert result["body"]["status"] == "ok", result
assert "loading" in seen_phases, seen_phases
assert seen_progress[-1] >= seen_progress[0], seen_progress
snap = g.startup_snapshot()
assert snap["phase"] == "ready" and snap["progress"] == 100, snap
print("PASS phases:", sorted(set(seen_phases)), "progress:", seen_progress)
server.shutdown()
