"""GUI-backed symlink manager for model mirrors.

Safety model:
  * Every *write* (create / delete / repair) is confined to a managed root that
    must resolve inside the project directory, so the web API can never write
    links to arbitrary system locations.
  * Link *targets* may be any path (e.g. model files on a mounted D drive);
    a target is only ever read for existence/size, never modified.
  * Repairs are suggestions first: a broken link is only rewritten when the
    proposed target is confirmed to exist at apply time.
"""
import json
import os
from pathlib import Path

from . import config as cfg

# Default rewrite rule: the mirror was built when the D-drive folder was named
# "Ai"; the models were later moved to "AIStore" but the links were not updated.
DEFAULT_RULES = [
    {"from": "/d/Ai/Qwen4-35B-Models", "to": "/d/AIStore/Qwen4-35B-Models"},
]


# --------------------------------------------------------------------------- #
# rules (persisted in data/symlink_rules.json)
# --------------------------------------------------------------------------- #
def rules_path() -> Path:
    return cfg.data_dir() / "symlink_rules.json"


def load_rules() -> list:
    fp = rules_path()
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [r for r in data
                    if isinstance(r, dict) and r.get("from") and r.get("to")]
    except Exception:
        pass
    return [dict(r) for r in DEFAULT_RULES]


def save_rules(rules: list) -> list:
    clean = []
    for r in rules if isinstance(rules, list) else []:
        if not isinstance(r, dict):
            continue
        f, t = str(r.get("from") or ""), str(r.get("to") or "")
        if f and t and f != t:
            clean.append({"from": f, "to": t})
    fp = rules_path()
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(fp.suffix + ".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, fp)
    return clean


# --------------------------------------------------------------------------- #
# path helpers
# --------------------------------------------------------------------------- #
def _within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _within_link_path(p: Path, parent: Path) -> bool:
    """Check a symlink's own location without following the link.

    `Path.resolve()` on a symlink follows it to the target, which for a model
    mirror lives outside the managed root — so a plain `_within(p)` would
    wrongly report every link as out-of-bounds. Resolve only the parent dir.
    """
    try:
        lexical = p.parent.resolve() / p.name
        lexical.relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def managed_root(root_arg: str = "") -> tuple:
    """Return (root_path, error). Links may only be written inside app_dir()."""
    base = cfg.app_dir().resolve()
    if root_arg:
        p = Path(root_arg).expanduser()
        if not p.is_absolute():
            p = base / p
        p = p.resolve()
    else:
        p = base / ".strata-mirror"
        p = p.resolve() if p.exists() else p
    if not _within(p, base):
        return None, "根目录必须位于项目目录内：" + str(base)
    if p.exists() and not p.is_dir():
        return None, "根目录不是文件夹：" + str(p)
    return p, None


def _abs_target(link: Path) -> Path:
    """Absolute path a symlink resolves to, based on its raw readlink value."""
    raw = os.readlink(link)
    t = Path(raw)
    if not t.is_absolute():
        t = link.parent / t
    return Path(os.path.abspath(str(t)))


def suggest(target: str, rules: list):
    """Return the first rewritten target that actually exists, else None."""
    for r in rules:
        new = target.replace(r["from"], r["to"])
        if new != target and os.path.exists(new):
            return new
    return None


# --------------------------------------------------------------------------- #
# list / fix / create / delete
# --------------------------------------------------------------------------- #
def list_links(root_arg: str = "") -> dict:
    root, err = managed_root(root_arg)
    if err:
        return {"error": err}
    rules = load_rules()
    links = []
    if root.is_dir():
        for dirpath, dirnames, filenames in os.walk(root):
            for name in sorted(dirnames + filenames):
                p = Path(dirpath) / name
                if not p.is_symlink():
                    continue
                try:
                    raw = os.readlink(p)
                except OSError as exc:
                    raw = "<读取失败: %s>" % exc
                abs_t = _abs_target(p)
                exists = os.path.exists(abs_t)
                size = None
                is_dir = False
                if exists:
                    is_dir = os.path.isdir(abs_t)
                    if not is_dir and os.path.isfile(abs_t):
                        try:
                            size = os.path.getsize(abs_t)
                        except OSError:
                            size = None
                links.append({
                    "rel": str(p.relative_to(root)),
                    "path": str(p),
                    "target": raw,
                    "target_abs": str(abs_t),
                    "status": "ok" if exists else "broken",
                    "target_exists": exists,
                    "is_dir": is_dir,
                    "size": size,
                    "suggestion": None if exists else suggest(raw, rules),
                })
    broken = sum(1 for l in links if l["status"] == "broken")
    fixable = sum(1 for l in links if l["status"] == "broken" and l["suggestion"])
    return {"root": str(root), "links": links, "rules": rules,
            "total": len(links), "broken": broken, "fixable": fixable}


def fix(root_arg: str, items: list) -> dict:
    """Repair specific links. Each item: {rel, target}. Re-checks target exists."""
    root, err = managed_root(root_arg)
    if err:
        return {"error": err}
    results = []
    for it in items if isinstance(items, list) else []:
        rel, target = str(it.get("rel") or ""), str(it.get("target") or "")
        entry = {"rel": rel, "target": target, "ok": False, "error": ""}
        p = root / rel
        if not _within_link_path(p, root):
            entry["error"] = "路径越界（不在受管根目录内）"
            results.append(entry)
            continue
        if not p.is_symlink():
            entry["error"] = "该路径不是软链接"
            results.append(entry)
            continue
        if not target or not os.path.exists(target):
            entry["error"] = "目标不存在，拒绝修复：" + target
            results.append(entry)
            continue
        try:
            os.unlink(p)
            os.symlink(target, p)
            entry["ok"] = True
        except OSError as exc:
            entry["error"] = str(exc)
        results.append(entry)
    return {"results": results,
            "fixed": sum(1 for r in results if r["ok"])}


def fix_all(root_arg: str) -> dict:
    """Repair every broken link that has a valid suggestion."""
    data = list_links(root_arg)
    if "error" in data:
        return data
    items = [{"rel": l["rel"], "target": l["suggestion"]}
             for l in data["links"] if l["status"] == "broken" and l["suggestion"]]
    return fix(root_arg, items)


def create(root_arg: str, link_path: str, target: str,
           force: bool = False, allow_broken: bool = False) -> dict:
    root, err = managed_root(root_arg)
    if err:
        return {"error": err}
    if not link_path or not target:
        return {"error": "请填写链接路径和目标路径"}
    lp = Path(link_path).expanduser()
    if not lp.is_absolute():
        lp = root / lp
    lp = Path(os.path.abspath(str(lp)))
    if not _within_link_path(lp, root):
        return {"error": "链接路径必须在受管根目录内：" + str(root)}
    if lp.is_symlink() or lp.exists():
        if not force:
            return {"error": "该路径已存在；勾选“覆盖”后再创建"}
        try:
            if lp.is_dir() and not lp.is_symlink():
                os.rmdir(lp)
            else:
                os.unlink(lp)
        except OSError as exc:
            return {"error": "删除旧链接失败：" + str(exc)}
    if not allow_broken and not os.path.exists(target):
        return {"error": "目标不存在：" + target + "（如需强制创建请勾选“允许断链”）"}
    try:
        lp.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, lp)
    except OSError as exc:
        return {"error": str(exc)}
    return {"ok": True, "path": str(lp), "target": target}


def delete(root_arg: str, rel: str) -> dict:
    root, err = managed_root(root_arg)
    if err:
        return {"error": err}
    p = root / rel
    if not p.is_symlink():
        return {"error": "该路径不是软链接，拒绝删除"}
    if not _within_link_path(p, root):
        return {"error": "路径越界，拒绝删除"}
    try:
        os.unlink(p)
    except OSError as exc:
        return {"error": str(exc)}
    return {"ok": True, "path": str(p)}
