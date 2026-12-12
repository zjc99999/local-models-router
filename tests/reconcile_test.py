#!/usr/bin/env python3
"""Regression test: dashboard/health must reflect a live engine even when the
in-memory active route desyncs (m04004).

Simulates the failing sequence:
  1. A managed engine process is launched and stays alive.
  2. ``_active`` is None (startup wait interrupted before recording state).
  3. ``reconcile_active()`` must adopt the process and restore state.
"""
import os
import sys
import tempfile
from pathlib import Path

# Use an isolated data dir so we never touch the real config/state/logs.
_TMP = tempfile.mkdtemp(prefix="lmr-reconcile-")
os.environ["LMR_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lmr import config as cfg
from lmr.gateway import Gateway

RID = "Qwen4-35B-Q4"
ROUTE = {
    "id": RID,
    "name": "Qwen4-35B-Q4",
    "engine": "seppia",
    "port": 8003,
    "model_path": "/fake/model.gguf",
}


def main():
    cfg.save_config({
        "gateway": {"host": "127.0.0.1", "port": 8080, "request_timeout": 5},
        "security": {"token": "", "allow_lan": False},
        "engines": [],
        "models": [],
        "routes": [ROUTE],
        "settings": {},
    })
    cfg.save_state({"active": None, "time": "2026-12-10 19:50:51"})

    g = Gateway()

    # Launch a long-lived detached process as the "engine" and register it.
    managed = g.pm.start(RID, ["/bin/sleep", "120"], log_file="engine-test.log")
    assert managed.pid > 0
    g._active = None  # simulate the desync

    # pending startup scenario: state still says none
    assert cfg.load_state().get("active") is None

    g.reconcile_active()
    assert g._active == RID, f"expected {RID}, got {g._active}"
    state = cfg.load_state()
    assert state.get("active") == RID, state
    assert state.get("pid") == managed.pid, state

    info = g.active_info()
    assert info["active"] == RID
    assert info["pid"] == managed.pid
    # health_ok will fail for sleep; running may be False, but active must stick.
    print(f"PASS: adopted pid={managed.pid} active={g._active} state={state}")

    # Reverse case: process dies -> reconcile clears it.
    g.pm.stop(RID)
    g.reconcile_active()
    assert g._active is None, f"expected None after death, got {g._active}"
    assert cfg.load_state().get("active") is None
    print("PASS: cleared dead engine state")


if __name__ == "__main__":
    main()
