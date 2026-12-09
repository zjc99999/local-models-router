"""Declarative engine adapter registry.

An adapter describes how to *detect* an engine, how to *build* its launch
command, which *health endpoint* to poll, and what *API path prefix* the
OpenAI-compatible routes use. Users can add arbitrary engines via a custom
command template without touching code.
"""
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import config as cfg


@dataclass
class EngineAdapter:
    key: str
    name: str
    executable: str
    candidates: List[str] = field(default_factory=list)
    version_args: List[str] = field(default_factory=lambda: ["--version"])
    start_template: str = ""
    health_path: str = "/health"
    models_path: str = "/v1/models"
    chat_path: str = "/v1/chat/completions"
    api_base_override: str = ""
    builtin: bool = True
    description: str = ""
    docs_url: str = ""

    def resolved_executable(self, explicit: str = "") -> Optional[str]:
        """Find the engine binary: explicit path > PATH > common locations."""
        if explicit:
            p = Path(explicit).expanduser()
            if p.is_file() and os.access(p, os.X_OK):
                return str(p.resolve())
            return None
        found = shutil.which(self.executable)
        if found:
            return found
        import glob as glob_mod

        for candidate in self.candidates:
            expanded = Path(candidate).expanduser()
            matches = [expanded] if not any(c in candidate for c in ("*", "?", "[")) else [Path(p) for p in glob_mod.glob(str(expanded))]
            for match in matches:
                if match.is_dir():
                    for entry in sorted(match.iterdir()):
                        if entry.is_file() and entry.name.lower().startswith(self.executable.lower()) and os.access(entry, os.X_OK):
                            return str(entry.resolve())
                elif match.is_file() and os.access(match, os.X_OK):
                    return str(match.resolve())
        return None

    def version(self, executable: str) -> str:
        if not executable:
            return ""
        try:
            import subprocess

            result = subprocess.run(
                [executable] + self.version_args,
                capture_output=True,
                text=True,
                timeout=10,
            )
            output = (result.stdout or result.stderr).strip()
            return output.splitlines()[0][:200] if output else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def build_command(self, ctx: Dict[str, object]) -> List[str]:
        """Render start_template with ${var} placeholders into argv."""
        import shlex

        rendered = self.start_template
        for key, value in ctx.items():
            rendered = rendered.replace("${" + key + "}", str(value))
        try:
            return shlex.split(rendered)
        except ValueError as exc:
            raise ValueError(f"invalid start template for {self.key}: {exc}") from exc


BUILTIN_ADAPTERS: Dict[str, EngineAdapter] = {
    "llama.cpp": EngineAdapter(
        key="llama.cpp",
        name="llama.cpp",
        executable="llama-server",
        candidates=[
            "~/app/llama/bin/*/llama-server",
            "~/llama.cpp/build/bin/llama-server",
            "~/.local/bin/llama-server",
            "/usr/local/bin/llama-server",
            "C:/llama/bin/llama-server.exe",
        ],
        start_template=(
            "${exe} -m ${model} --port ${port} --host ${host} "
            "-c ${ctx} -ngl ${ngl}"
        ),
        description="llama.cpp server, the most widely used GGUF engine.",
        docs_url="https://github.com/ggml-org/llama.cpp",
    ),
    "ollama": EngineAdapter(
        key="ollama",
        name="Ollama",
        executable="ollama",
        candidates=["/usr/local/bin/ollama", "/usr/bin/ollama", "~/.ollama/bin/ollama", "C:/Program Files/Ollama/ollama.exe"],
        version_args=["--version"],
        start_template="${exe} serve",
        health_path="/api/tags",
        models_path="/api/tags",
        chat_path="/api/chat",
        description="Ollama user-friendly model runtime; LMR starts its server and proxies its API.",
        docs_url="https://ollama.com",
    ),
    "vllm": EngineAdapter(
        key="vllm",
        name="vLLM",
        executable="vllm",
        candidates=["~/.local/bin/vllm", "/usr/local/bin/vllm"],
        version_args=["--version"],
        start_template=(
            "${exe} serve ${model} --port ${port} --host ${host} "
            "--max-model-len ${ctx} --gpu-memory-utilization ${gpu_mem}"
        ),
        description="High-throughput GPU inference server (Python entry point).",
        docs_url="https://docs.vllm.ai",
    ),
    "lmstudio": EngineAdapter(
        key="lmstudio",
        name="LM Studio",
        executable="lms",
        candidates=["~/.lmstudio/bin/lms", "/usr/local/bin/lms", "C:/Users/*/AppData/Local/Programs/LM Studio/lms.exe"],
        version_args=["version"],
        start_template="${exe} server --port ${port} --model ${model}",
        description="LM Studio CLI (lms) local server.",
        docs_url="https://lmstudio.ai",
    ),
}


def get_adapter(key: str, custom: Optional[List[dict]] = None) -> Optional[EngineAdapter]:
    """Look up a built-in or user-defined adapter by key."""
    if key in BUILTIN_ADAPTERS:
        return BUILTIN_ADAPTERS[key]
    for item in custom or []:
        if item.get("key") == key:
            return adapter_from_dict(item, builtin=False)
    return None


def adapter_from_dict(data: dict, builtin: bool = True) -> EngineAdapter:
    return EngineAdapter(
        key=data["key"],
        name=data.get("name", data["key"]),
        executable=data.get("executable", ""),
        candidates=list(data.get("candidates", [])),
        version_args=list(data.get("version_args", ["--version"])),
        start_template=data.get("start_template", ""),
        health_path=data.get("health_path", "/health"),
        models_path=data.get("models_path", "/v1/models"),
        chat_path=data.get("chat_path", "/v1/chat/completions"),
        api_base_override=data.get("api_base_override", ""),
        builtin=builtin,
        description=data.get("description", ""),
        docs_url=data.get("docs_url", ""),
    )


def all_adapters(config: Optional[dict] = None) -> Dict[str, EngineAdapter]:
    config = config or cfg.load_config()
    result = dict(BUILTIN_ADAPTERS)
    for item in config.get("engines", []):
        if item.get("key") and item["key"] not in result:
            result[item["key"]] = adapter_from_dict(item, builtin=False)
    return result


def adapter_to_dict(adapter: EngineAdapter) -> dict:
    return {
        "key": adapter.key,
        "name": adapter.name,
        "executable": adapter.executable,
        "candidates": adapter.candidates,
        "version_args": adapter.version_args,
        "start_template": adapter.start_template,
        "health_path": adapter.health_path,
        "models_path": adapter.models_path,
        "chat_path": adapter.chat_path,
        "builtin": adapter.builtin,
        "description": adapter.description,
        "docs_url": adapter.docs_url,
    }


def detect_engines(config: Optional[dict] = None) -> List[dict]:
    """Probe all known adapters and report which binaries are installed."""
    config = config or cfg.load_config()
    results = []
    for adapter in all_adapters(config).values():
        explicit = next(
            (e.get("executable_path", "") for e in config.get("engines", []) if e.get("key") == adapter.key),
            "",
        )
        exe = adapter.resolved_executable(explicit)
        results.append(
            {
                "key": adapter.key,
                "name": adapter.name,
                "builtin": adapter.builtin,
                "found": bool(exe),
                "executable": exe or "",
                "version": adapter.version(exe) if exe else "",
                "description": adapter.description,
                "docs_url": adapter.docs_url,
            }
        )
    return results
