"""Model file discovery with GGUF metadata parsing (stdlib only)."""
import os
import re
import struct
from pathlib import Path
from typing import Dict, Iterable, List

GGUF_MAGIC = b"GGUF"

GGUF_VALUE_READERS = {
    0: lambda d, o: (struct.unpack_from("<B", d, o)[0], o + 1),       # uint8
    1: lambda d, o: (struct.unpack_from("<b", d, o)[0], o + 1),       # int8
    2: lambda d, o: (struct.unpack_from("<H", d, o)[0], o + 2),       # uint16
    3: lambda d, o: (struct.unpack_from("<h", d, o)[0], o + 2),       # int16
    4: lambda d, o: (struct.unpack_from("<I", d, o)[0], o + 4),       # uint32
    5: lambda d, o: (struct.unpack_from("<i", d, o)[0], o + 4),       # int32
    6: lambda d, o: (struct.unpack_from("<f", d, o)[0], o + 4),       # float32
    7: lambda d, o: (struct.unpack_from("<?", d, o)[0], o + 1),       # bool
    8: lambda d, o: _read_string(d, o),                                # string
    9: lambda d, o: _read_array(d, o),                                  # array
    10: lambda d, o: (struct.unpack_from("<Q", d, o)[0], o + 8),      # uint64
    11: lambda d, o: (struct.unpack_from("<q", d, o)[0], o + 8),      # int64
    12: lambda d, o: (struct.unpack_from("<d", d, o)[0], o + 8),      # float64
}


def _read_string(data: bytes, offset: int):
    length = struct.unpack_from("<Q", data, offset)[0]
    start = offset + 8
    return data[start:start + length].decode("utf-8", errors="replace"), start + length


def _read_array(data: bytes, offset: int):
    """Read a GGUF array. Its elements are described by a uint32 element type.

    Array-of-array is illegal in GGUF, so nested arrays are skipped defensively
    to avoid unbounded recursion on malformed metadata.
    """
    # GGUF array layout: uint32 element type FIRST, then uint64 count.
    if offset + 4 > len(data):
        return [], offset
    elem_type = struct.unpack_from("<I", data, offset)[0]
    offset += 4
    if offset + 8 > len(data):
        return [], offset
    count = struct.unpack_from("<Q", data, offset)[0]
    offset += 8
    reader = GGUF_VALUE_READERS.get(elem_type)
    if reader is None or elem_type == 9:
        return [], offset
    values = []
    for _ in range(min(count, 10000)):
        try:
            value, offset = reader(data, offset)
        except (struct.error, IndexError, UnicodeDecodeError):
            break
        if elem_type == 8 and len(value) > 2048:
            value = value[:2048] + "…"
        values.append(value)
    return values, offset


def read_gguf_metadata(path: str, max_bytes: int = 8 * 1024 * 1024) -> Dict[str, object]:
    """Read GGUF header metadata without loading the whole model file."""
    result: Dict[str, object] = {}
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            data = fh.read(min(size, max_bytes))
        if len(data) < 8 or data[:4] != GGUF_MAGIC:
            return result
        version = struct.unpack_from("<I", data, 4)[0]
        result["format"] = f"GGUF v{version}"
        offset = 8
        if version == 3:
            n_tensors = struct.unpack_from("<Q", data, offset)[0]
            offset += 8
            n_kv = struct.unpack_from("<Q", data, offset)[0]
            offset += 8
        else:
            n_tensors = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            n_kv = struct.unpack_from("<I", data, offset)[0]
            offset += 4
        result["tensor_count"] = n_tensors
        # First pass: read ALL key/value pairs into a raw dict. Two passes avoid
        # depending on where "general.architecture" happens to sit in the header.
        raw: Dict[str, object] = {}
        for _ in range(min(n_kv, 5000)):
            if offset + 8 > len(data):
                break
            key, offset = _read_string(data, offset)
            if offset + 4 > len(data):
                break
            value_type = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            reader = GGUF_VALUE_READERS.get(value_type)
            if reader is None:
                break
            try:
                value, offset = reader(data, offset)
            except (struct.error, IndexError, RecursionError, UnicodeDecodeError, ValueError):
                break
            raw[key] = value
        # Second pass: keep the general keys plus structural keys of whatever
        # architecture this GGUF declares (qwen4exp / qwen35moe / llama / …).
        keep = {
            "general.architecture", "general.name", "general.quantization_version",
            "general.file_type", "tokenizer.ggml.model",
        }
        for key in keep:
            if key in raw:
                result[key] = raw[key]
        arch_name = raw.get("general.architecture")
        if isinstance(arch_name, str) and arch_name:
            prefix = arch_name + "."
            structural = (
                "block_count", "embedding_length", "feed_forward_length",
                "expert_count", "expert_used_count", "context_length",
                "attention.head_count", "attention.head_count_kv",
            )
            for key, value in raw.items():
                if isinstance(key, str) and key.startswith(prefix) and any(
                    s in key for s in structural
                ):
                    result[key] = value
        return result
    except (OSError, struct.error, ValueError):
        return result


MODEL_EXTENSIONS = {".gguf", ".safetensors", ".bin", ".pt", ".onnx", ".mlc", ".ggml"}


def scan_models(roots: Iterable[str], extensions=None, max_depth: int = 6) -> List[dict]:
    """Walk given directories and collect model files with metadata."""
    exts = set(extensions or MODEL_EXTENSIONS)
    found = []
    seen = set()
    for root in roots:
        root_path = Path(root).expanduser()
        if not root_path.exists():
            continue
        if root_path.is_file():
            candidates = [root_path]
        else:
            candidates = []
            base_depth = len(root_path.parts)
            for dirpath, dirnames, filenames in os.walk(root_path):
                depth = len(Path(dirpath).parts) - base_depth
                if depth >= max_depth:
                    dirnames.clear()
                    continue
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for name in filenames:
                    if Path(name).suffix.lower() in exts:
                        candidates.append(Path(dirpath) / name)
        for path in candidates:
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            info = {
                "path": resolved,
                "name": path.name,
                "size_bytes": path.stat().st_size,
                "format": path.suffix.lower().lstrip(".").upper(),
            }
            if path.suffix.lower() == ".gguf":
                try:
                    info.update(read_gguf_metadata(resolved))
                except (OSError, ValueError, struct.error, RecursionError):
                    pass
                arch = info.get("general.architecture", "")
                prefix = arch + "."
                blocks = info.get(prefix + "block_count")
                if blocks:
                    emb = info.get(prefix + "embedding_length", 0)
                    ffn = info.get(prefix + "feed_forward_length", emb * 8 / 3)
                    heads = info.get(prefix + "attention.head_count", 1)
                    kv_heads = info.get(prefix + "attention.head_count_kv", heads)
                    # attention: q + k + v + o projections; MLP: gate + up + down
                    attn_per_block = emb * (emb + 2 * emb * kv_heads / max(heads, 1) + emb)
                    mlp_per_block = emb * (ffn * 2 + ffn) if ffn else 0
                    experts = info.get(prefix + "expert_count", 0)
                    used = info.get(prefix + "expert_used_count", experts)
                    if experts and used:
                        mlp_per_block = mlp_per_block * used
                    params = blocks * (attn_per_block + mlp_per_block) / 1e9
                    info["approx_params_b"] = round(params, 2)
            found.append(info)
    return sorted(found, key=lambda x: x["path"])


def infer_llama_params(info: dict, reserved_ports=None) -> dict:
    """Infer optimal llama.cpp runtime params for a discovered GGUF model.

    Ported from the project's generic llama entry (plan_backend in
    sh/gateway/discover_models.py) so LMR's auto-discovery creates
    ready-to-use routes with MoE flags and a dedicated port per model.
    Returns a dict merged into a gateway route:
      {ctx, ngl, cpu_moe, moe_cache_mib, port, is_moe, model_id}
    """
    arch = info.get("general.architecture", "")
    prefix = arch + "."
    gib = info.get("size_bytes", 0) / (1024 ** 3)
    experts = info.get(prefix + "expert_count") or 0
    used = info.get(prefix + "expert_used_count") or 0
    ctx_meta = info.get(prefix + "context_length") or 0
    is_moe = bool(experts and used)
    if is_moe:
        moe_cache_mib = 6144 if gib >= 25 else (4096 if gib >= 10 else 2048)
        ctx = 8192
    else:
        moe_cache_mib = 0
        ctx = 4096 if gib > 8 else 8192
    if ctx_meta:
        try:
            ctx = min(ctx, int(ctx_meta))
        except (TypeError, ValueError):
            pass
    ports = set(reserved_ports or ())
    port = 51001
    while port in ports:
        port += 1
    base_name = re.sub(r"\.gguf$", "", info.get("name", "model"), flags=re.I)
    slug = re.sub(r"[^a-z0-9]+", "-", base_name.lower()).strip("-")
    return {
        "ctx": ctx,
        "ngl": 99,
        "cpu_moe": 1 if is_moe else 0,
        "moe_cache_mib": moe_cache_mib,
        "port": port,
        "is_moe": is_moe,
        "model_id": slug,
    }


def format_size(num_bytes) -> str:
    try:
        value = float(num_bytes)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"
