"""Portability helpers transplanted from the legacy seppia-router.

Two capabilities live here:

* ``resolve_model_path`` — resolve a route's ``model_path`` (which may be a
  relative path like ``AIStore/ComfyModels/LLM/models/foo.gguf``) against a
  list of candidate mount roots.  This keeps routes working when a USB drive
  is mounted at a different point (e.g. ``/run/media/zhan/d`` → ``/mnt/d``).

* ``wait_gpu_free`` — poll ``nvidia-smi`` until VRAM used drops below a
  threshold before launching the next engine.  When a large MoE model is
  unloaded, CUDA memory can linger for a few seconds; starting the next
  engine too early causes OOM.

Both are best-effort and stdlib-only: on a machine without nvidia-smi, or
when no candidate root matches, they degrade gracefully.
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable, List, Optional


def _default_model_roots() -> List[str]:
    """Platform-aware fallback roots; all are best-effort hints only."""
    home = str(Path.home())
    if os.name == "nt":
        import string
        roots = [f"{d}:\\" for d in string.ascii_uppercase]
        return roots + [os.path.join(home, "Models")]
    if sys.platform == "darwin":
        return [
            os.path.join(home, "Models"),
            "/Volumes",
            "/Users/Shared/Models",
        ]
    # Linux: removable drives are commonly mounted under these prefixes.
    return [
        "/mnt", "/media",
        os.path.join(home, "models"),
        "/mnt/d", "/media/d",
    ]


DEFAULT_MODEL_ROOTS: List[str] = _default_model_roots()

_nvidia_smi = shutil.which("nvidia-smi")


def resolve_model_path(
    model_path: str,
    roots: Optional[Iterable[str]] = None,
    extra_candidates: Optional[Iterable[str]] = None,
) -> str:
    """Return an absolute, existing path for ``model_path``.

    Resolution order:
      1. Absolute path that exists -> returned as-is.
      2. Relative path (or absolute path whose mount changed) joined with each
         candidate root -> first existing match wins.
      3. Basename search under each candidate root (recursive, bounded) ->
         first existing match wins.
      4. Nothing found -> return the original string unchanged (the engine
         will report the error in its log, same as before).
    """
    if not model_path:
        return model_path
    p = Path(model_path).expanduser()
    if p.is_absolute() and p.exists():
        return str(p.resolve())

    candidates: List[str] = []
    if roots:
        candidates.extend(str(r) for r in roots)
    else:
        candidates.extend(DEFAULT_MODEL_ROOTS)
    if extra_candidates:
        candidates.extend(str(r) for r in extra_candidates)

    rel = Path(model_path)
    parts = rel.parts
    # Stale mount prefixes written on Linux (e.g. /mnt/d, /media/<user>/d)
    # restored on Windows should map to the corresponding drive letter.
    _stale_drive_variants: List[Path] = []
    if os.name == "nt" and rel.is_absolute() and len(parts) > 1:
        head = parts[0].lower()
        tail_parts = parts[1:]
        drive = ""
        if parts[0] == "/" and tail_parts and len(tail_parts[0]) == 1 and tail_parts[0].isalpha():
            drive = tail_parts[0].upper()
            tail_parts = tail_parts[1:]
        elif head in ("/mnt", "\\mnt") and len(tail_parts) >= 2 and tail_parts[0].lower() == "d":
            drive = "D"
            tail_parts = tail_parts[1:]
        elif head.startswith("/media") and len(tail_parts) >= 2 and tail_parts[0].lower() == "d":
            drive = "D"
            tail_parts = tail_parts[1:]
        if drive and tail_parts:
            _stale_drive_variants.append(Path(drive + ":\\").joinpath(*tail_parts))
    for root in candidates:
        root_path = Path(root).expanduser()
        if not root_path.exists():
            continue
        # 2. try rooted relative path
        joined = root_path / rel
        if joined.exists():
            return str(joined.resolve())
        # If the configured path was absolute with a stale mount prefix,
        # strip leading "/" and try the tail under this root too.
        if rel.is_absolute() and len(parts) > 1:
            tail = Path(*parts[1:])
            joined = root_path / tail
            if joined.exists():
                return str(joined.resolve())
        # 2b. on Windows, try the drive-letter mapping of a Linux mount path
        for variant in _stale_drive_variants:
            if variant.exists():
                return str(variant.resolve())

    # 3. basename search (bounded) for portability when directories move.
    basename = p.name
    for root in candidates:
        root_path = Path(root).expanduser()
        if not root_path.is_dir():
            continue
        # Skip likely-inaccessible roots (empty optical drives, unmounted
        # /Volumes stubs, permission-denied dirs) without aborting the pass.
        def _onerror(exc: OSError) -> None:
            return None  # silently skip unreadable directories

        for dirpath, dirnames, _ in os.walk(root_path, onerror=_onerror):
            depth = len(Path(dirpath).parts) - len(root_path.parts)
            if depth >= 8:
                dirnames.clear()
                continue
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            try:
                entries = os.listdir(dirpath)
            except OSError:
                continue
            if basename in entries:
                hit = Path(dirpath) / basename
                if hit.is_file():
                    return str(hit.resolve())
    return model_path


def gpu_used_mib() -> Optional[int]:
    """Return VRAM used in MiB, or None if unavailable."""
    if not _nvidia_smi:
        return None
    try:
        out = subprocess.run(
            [_nvidia_smi, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            return int(out.stdout.strip().splitlines()[0].strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def wait_gpu_free(
    threshold_mib: int = 2500,
    timeout: float = 90.0,
    interval: float = 1.0,
    log=None,
) -> bool:
    """Block until VRAM usage <= threshold_mib, or timeout.

    Returns True when memory is free (or no GPU is present), False on timeout.
    """
    if gpu_used_mib() is None:
        return True  # no GPU / nvidia-smi: nothing to wait for
    deadline = time.time() + timeout
    while True:
        used = gpu_used_mib()
        if used is None:
            return True
        if used <= threshold_mib:
            return True
        if time.time() >= deadline:
            if log:
                log(f"等待显存释放超时：仍占用 {used} MiB（阈值 {threshold_mib} MiB）")
            return False
        time.sleep(interval)
