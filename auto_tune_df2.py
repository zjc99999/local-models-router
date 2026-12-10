#!/usr/bin/env python3
"""Auto-tune harness: benchmark every DFlash2 variant through the LMR gateway,
rank by tokens_per_second, save results, and print the recommended config.

Run on the real-GPU machine with the gateway up:
    bash scripts/start.sh --no-browser
    python3 auto_tune_df2.py --max-tokens 128

The gateway's /api/benchmark auto-starts/stops each route's engine in turn, so
no manual engine juggling is needed. Each route's profile already carries its
user_args (--spec N --draft-conf X), verified by `strata serve --plan`.
"""
import argparse
import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GW = "http://127.0.0.1:8080"
MANIFEST = ROOT / "data" / "df2-tuning-manifest.json"
RESULTS = ROOT / "data" / "df2-tuning-results.json"
DEFAULT_PROMPT = (
    "请详细解释一下 Transformer 架构中注意力机制的工作原理，"
    "包括自注意力、多头注意力以及位置编码的作用，并举例说明。"
)


class HttpError(Exception):
    def __init__(self, path, code, body):
        self.code = code
        self.body = body
        super().__init__(f"{path} -> HTTP {code}: {body[:300]}")


def _read(resp):
    return json.loads(resp.read().decode("utf-8", "replace"))


def api_get(path):
    """Gateway /health returns 503 while degraded (no active engine); that is a
    valid, expected response — parse its JSON body instead of raising."""
    try:
        with urllib.request.urlopen(GW + path, timeout=30) as r:
            return _read(r)
    except urllib.error.HTTPError as e:
        return _read(e)


def api_post(path, obj):
    data = json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(GW + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return _read(r)
    except urllib.error.HTTPError as e:
        raise HttpError(path, e.code, e.read().decode("utf-8", "replace")) from e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-tokens", type=int, default=128, help="tokens per task (default 128; longer = steadier rate)")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    ap.add_argument("--repeats", type=int, default=1, help="repeat whole batch N times and average (default 1)")
    ap.add_argument("--no-baselines", action="store_true", help="skip plain/no-spec baselines")
    args = ap.parse_args()

    try:
        api_get("/health")
    except Exception as exc:
        print(f"ERROR: gateway not reachable at {GW}: {exc}", file=sys.stderr)
        print("Start it first: bash scripts/start.sh --no-browser", file=sys.stderr)
        sys.exit(2)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    variants = manifest["variants"]

    tasks = []
    meta = {}  # route_id -> descriptor
    if not args.no_baselines:
        for rid, label in [("strata-qwen4-35b-tuned", "baseline: tuned (no speculation)"),
                           ("strata-qwen4-35b-tuned-dflash2", "dflash2: primary (spec 5 / conf 0.5)")]:
            tasks.append({"route_id": rid, "engine_key": "strata",
                          "prompt": args.prompt, "max_tokens": args.max_tokens})
            meta[rid] = {"id": rid, "label": label, "spec": "-", "conf": "-"}
    for v in variants:
        tasks.append({"route_id": v["id"], "engine_key": "strata",
                      "prompt": args.prompt, "max_tokens": args.max_tokens})
        meta[v["id"]] = {"id": v["id"], "label": f"variant {v['slug']} (spec {v['spec']} / conf {v['conf']:g})",
                         "spec": v["spec"], "conf": v["conf"], "note": v["note"],
                         "profile": v["profile"], "recommended": v.get("recommended", False)}

    all_results = []
    for rep in range(args.repeats):
        print(f"\n=== repeat {rep + 1}/{args.repeats} — submitting {len(tasks)} tasks ===", flush=True)
        api_post("/api/benchmark", {"tasks": tasks})
        while True:
            st = api_get("/api/benchmark")
            if not st.get("running"):
                break
            print(f"  progress {st.get('progress')}/{st.get('total')}", flush=True)
            time.sleep(3)
        if st.get("error"):
            print(f"  benchmark error: {st['error']}", file=sys.stderr)
        for r in st.get("results", []):
            r["repeat"] = rep + 1
            all_results.append(r)

    # Aggregate by route_id (average tok/s across repeats).
    agg = {}
    for r in all_results:
        rid = r.get("route_id")
        if not rid or r.get("error") or "tokens_per_second" not in r:
            continue
        agg.setdefault(rid, {"rates": [], "tokens": []})
        agg[rid]["rates"].append(r["tokens_per_second"])
        agg[rid]["tokens"].append(r.get("completion_tokens", 0))

    ranked = []
    for rid, d in agg.items():
        rates = d["rates"]
        avg = sum(rates) / len(rates)
        ranked.append({"id": rid, "avg_tps": round(avg, 2), "runs": rates,
                       "avg_tokens": round(sum(d["tokens"]) / len(d["tokens"]), 1),
                       **meta.get(rid, {})})
    ranked.sort(key=lambda x: x["avg_tps"], reverse=True)

    payload = {"time": datetime.now().astimezone().isoformat(), "prompt": args.prompt,
               "max_tokens": args.max_tokens, "repeats": args.repeats,
               "ranking": ranked, "raw": all_results}
    RESULTS.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n=== RANKING (tokens/s, higher is better) ===")
    base_rate = next((r["avg_tps"] for r in ranked if r["id"] == "strata-qwen4-35b-tuned"), None)
    for i, r in enumerate(ranked, 1):
        delta = ""
        if base_rate and r["id"] != "strata-qwen4-35b-tuned":
            delta = f"  ({r['avg_tps'] - base_rate:+.2f} vs no-spec, {r['avg_tps'] / base_rate:.2f}x)"
        print(f"{i:2d}. {r['avg_tps']:7.2f} tok/s  {r['id']:34s} runs={r['runs']}{delta}")

    best = ranked[0] if ranked else None
    print("\n=== RECOMMENDATION ===")
    if best:
        print(f"Best: {best['id']} at {best['avg_tps']} tok/s")
        if best.get("profile"):
            print(f"Winning profile: {best['profile']}")
            print(f"  --spec {best.get('spec')}  --draft-conf {best.get('conf')}")
            print(f"To make it permanent: set this profile in route 'strata-qwen4-35b-tuned-dflash2' extra_vars.profile")
        else:
            print("Winner is a baseline (no speculation).")
    else:
        print("No successful results — check engine logs (data/logs/engine-*.log).")
    print(f"\nResults saved: {RESULTS}")


if __name__ == "__main__":
    main()
