#!/usr/bin/env python3
"""Generate the DFlash2 tuning matrix (run configs + LMR routes + manifest).

Two real knobs, per strata_control/drafting.py measurements:
  --spec (window): 4 (MTP_WINDOW), 5 (.strata tier default), 6 (GGUF best / engine default),
                   8 (WIDE_WINDOW)
  --draft-conf:    0.35 (GGUF / most-experts), 0.5 (measured best on this machine), 0.65 (fewer slots)

Real GPU benchmark (auto_tune_df2.py, --max-tokens 128, 2 repeats) on this RTX 3060
found --spec 6 --draft-conf 0.5 fastest (88.49 tok/s, 1.42x baseline); see
data/df2-tuning-results.json. That variant is ordered first / recommended below.

`user_args` is authoritative: drafting.apply() keeps the person's --spec/--draft-conf
and drops the auto-generated ones, so each variant is a clean single override.

Idempotent: re-running rewrites the same variant configs/routes/manifest.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INSTALL = ROOT / ".strata-mirror" / "install"
BASE = INSTALL / "strata-qwen4-35b-a3b-ud-iq4_xs-tuned-dflash2.json"
CFG = ROOT / "data" / "config.json"
MANIFEST = ROOT / "data" / "df2-tuning-manifest.json"

# (spec, conf, note) — original order kept stable so variant->port mapping never changes.
# Notes carry the REAL GPU benchmark tok/s (auto_tune_df2.py --max-tokens 128, 2 repeats).
MATRIX = [
    (5, 0.50, "former .strata assumption: 83.69 tok/s (only 7th on real GPU)"),
    (6, 0.35, "GGUF measured optimum / engine default: 82.24 tok/s (slowest DF2 variant)"),
    (4, 0.50, "narrow window: 84.97 tok/s"),
    (8, 0.50, "wide window: 85.52 tok/s"),
    (5, 0.35, "GGUF conf: 84.13 tok/s"),
    (6, 0.50, "measured fastest on this RTX 3060: 88.49 tok/s, 1.42x baseline — RECOMMENDED"),
    (5, 0.65, "2nd fastest: 86.80 tok/s (higher conf, fewer expert slots)"),
]
RECOMMENDED_ID = "strata-df2-s6-c050"  # measured winner; must appear in MATRIX
PORT0 = 8006

ENV = {
    "STRATA_DATA_DIR": str(ROOT / ".strata-mirror" / "data"),
    "STRATA_INSTALL_DIR": str(ROOT / ".strata-mirror" / "install"),
    "XDG_STATE_HOME": str(ROOT / ".strata-mirror" / "state"),
    "XDG_CONFIG_HOME": str(ROOT / ".strata-mirror" / "config"),
    "STRATA_RUNTIME_DIR": str(ROOT / ".strata-mirror" / "runtime"),
}


def slug(spec, conf):
    return f"s{spec}-c{int(round(conf * 100)):03d}"


def main():
    base = json.loads(BASE.read_text(encoding="utf-8"))
    cfg = json.loads(CFG.read_text(encoding="utf-8"))
    routes = cfg.setdefault("routes", [])
    # Remove any previously generated tuning routes (id prefix) for idempotency.
    cfg["routes"] = [r for r in routes if not str(r.get("id", "")).startswith("strata-df2-")]
    routes = cfg["routes"]

    manifest = {"generated_by": "gen_df2_tuning_matrix.py", "baseline_route": "strata-qwen4-35b-tuned",
                "variants": []}

    for i, (spec, conf, note) in enumerate(MATRIX):
        s = slug(spec, conf)
        ident = f"strata-df2-{s}"
        name = f"qwen4-35b-df2-{s}"
        fname = f"strata-qwen4-35b-a3b-ud-iq4_xs-df2-{s}.json"

        v = json.loads(json.dumps(base))  # deep copy
        v["model_name"] = f"qwen4-35b-a3b-ud-iq4_xs-df2-{s}"
        v["log"] = str(INSTALL / f"strata-qwen4-35b-a3b-ud-iq4_xs-df2-{s}.log")
        v["user_args"] = ["--spec", str(spec), "--draft-conf", f"{conf:g}"]
        (INSTALL / fname).write_text(json.dumps(v, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

        routes.append({
            "name": name,
            "engine": "strata",
            "port": PORT0 + i,
            "ctx": 32768,
            "ngl": 99,
            "gpu_mem": 0.9,
            "aliases": [f"df2-{s}"],
            "extra_vars": {"profile": str(INSTALL / fname)},
            "env": dict(ENV),
            "id": ident,
        })
        manifest["variants"].append({
            "id": ident, "spec": spec, "conf": conf, "slug": s,
            "profile": str(INSTALL / fname), "port": PORT0 + i, "note": note,
            "recommended": ident == RECOMMENDED_ID,
        })
        print(f"{ident:26s} port {PORT0 + i}  --spec {spec} --draft-conf {conf:g}  {fname}")

    CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {len(MATRIX)} variants; routes total = {len(routes)}")
    print(f"Manifest: {MANIFEST}")


if __name__ == "__main__":
    main()
