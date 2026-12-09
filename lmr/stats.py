"""Call statistics and persistence."""
import time
from collections import defaultdict
from typing import Dict, Optional

from .config import stats_path, load_config


def _empty() -> dict:
    return {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            "errors": 0, "total_latency_ms": 0.0, "engines": {}, "models": {}}


def load_stats() -> dict:
    path = stats_path()
    if path.exists():
        try:
            import json
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                base = _empty()
                base.update(data)
                return base
        except (OSError, ValueError):
            pass
    return _empty()


def save_stats(stats: dict) -> None:
    import json
    import os
    import tempfile

    path = stats_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".stats-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(stats, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class StatsCollector:
    def __init__(self):
        self._data = load_stats()

    def record(self, model: str, engine: str, usage: Optional[dict],
               latency_ms: float, error: bool = False) -> None:
        d = self._data
        d["requests"] += 1
        d["total_latency_ms"] += latency_ms
        if error:
            d["errors"] += 1
        usage = usage or {}
        prompt = int(usage.get("prompt_tokens", 0) or 0)
        completion = int(usage.get("completion_tokens", 0) or 0)
        total = int(usage.get("total_tokens", prompt + completion) or 0)
        d["prompt_tokens"] += prompt
        d["completion_tokens"] += completion
        d["total_tokens"] += total
        for bucket, key in ((d["engines"], engine), (d["models"], model)):
            entry = bucket.setdefault(key, {"requests": 0, "total_tokens": 0, "latency_ms": 0.0, "errors": 0})
            entry["requests"] += 1
            entry["total_tokens"] += total
            entry["latency_ms"] += latency_ms
            if error:
                entry["errors"] += 1
        save_stats(d)

    def snapshot(self) -> dict:
        data = self._data
        out = dict(data)
        if data["requests"]:
            out["avg_latency_ms"] = round(data["total_latency_ms"] / data["requests"], 2)
        else:
            out["avg_latency_ms"] = 0
        return out

    def reset(self) -> None:
        self._data = _empty()
        save_stats(self._data)
