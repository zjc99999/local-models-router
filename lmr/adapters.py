"""Declarative engine adapter registry.

An adapter describes how to *detect* an engine, how to *build* its launch
command, which *health endpoint* to poll, and what *API path prefix* the
OpenAI-compatible routes use. Users can add arbitrary engines via a custom
command template without touching code.
"""
import json
import os
import shlex
import shutil
import sys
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

    def _is_executable_file(self, path: Path) -> bool:
        """Check a file is runnable on this OS.

        On Windows os.access(X_OK) returns True for every existing file, so
        guard by the executable extensions declared in PATHEXT instead.
        """
        if not path.is_file():
            return False
        if os.name == "nt":
            suffixes = {
                s.lower().strip()
                for s in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
                if s.strip()
            }
            return path.suffix.lower() in suffixes
        return os.access(path, os.X_OK)

    def resolved_executable(self, explicit: str = "") -> Optional[str]:
        """Find the engine binary: explicit path > PATH > common locations."""
        if explicit:
            p = Path(explicit).expanduser()
            if self._is_executable_file(p):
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
                        if entry.name.lower().startswith(self.executable.lower()) and self._is_executable_file(entry):
                            return str(entry.resolve())
                elif self._is_executable_file(match):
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

    @staticmethod
    def _split_command(text: str) -> List[str]:
        """Split a rendered command line into argv.

        POSIX uses shlex.split (POSIX quote/backslash semantics). Windows must
        NOT use shlex: its backslash-as-escape rule mangles paths like
        ``D:\\models\\foo.gguf`` into ``D:modelsfoo.gguf``. Windows tokenizing
        keeps backslashes verbatim and only honours double quotes as grouping.
        """
        if os.name != "nt":
            return shlex.split(text)
        args: List[str] = []
        current: List[str] = []
        in_quotes = False
        # Only a token's leading quote is grouping; a quote inside a token
        # (e.g. C:\Program" Files"\ollama.exe) is literal.
        at_token_start = True
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == '"':
                if in_quotes:
                    # Closing a quoted group; the group was opened by a quote
                    # at token start, so this quote is not part of argv.
                    in_quotes = False
                elif at_token_start:
                    # Opening a quoted group.
                    in_quotes = True
                    at_token_start = False
                else:
                    # Quote inside an unquoted token is literal.
                    current.append(ch)
                i += 1
                continue
            if ch.isspace() and not in_quotes:
                if current:
                    args.append("".join(current))
                    current = []
                at_token_start = True
                i += 1
                continue
            current.append(ch)
            at_token_start = False
            i += 1
        if current:
            args.append("".join(current))
        return args

    def build_command(self, ctx: Dict[str, object]) -> List[str]:
        """Render start_template with ${var} placeholders into argv."""
        rendered = self.start_template
        for key, value in ctx.items():
            rendered = rendered.replace("${" + key + "}", str(value))
        args = self._split_command(rendered)
        # A stray ${var} (e.g. a route kept an old variable like ${size}/${drafting})
        # would be passed literally and confuse the engine. Drop those flags.
        import re as _re
        cleaned = []
        skip = False
        for arg in args:
            if skip:
                skip = False
                continue
            if _re.search(r"\$\{[^}]+\}", arg):
                # if the previous token is a flag like --model, drop it too
                if cleaned and cleaned[-1].startswith("-"):
                    cleaned.pop()
                skip = True
                continue
            cleaned.append(arg)
        return cleaned


BUILTIN_ADAPTERS: Dict[str, EngineAdapter] = {
    "llama.cpp": EngineAdapter(
        key="llama.cpp",
        name="llama.cpp",
        executable="llama-server",
        candidates=[
            "~/app/llama/bin/*/llama-server",
            "~/app/llama/bin/llama-b*/llama-server",
            "~/app/llama/bin/llama-b13071/llama-server",
            "~/llama.cpp/build/bin/llama-server",
            "~/.local/bin/llama-server",
            "/usr/local/bin/llama-server",
            "C:/llama/bin/llama-server.exe",
        ],
        start_template=(
            '"${exe}" -m "${model}" --port ${port} --host ${host} '
            "-c ${ctx} -ngl ${ngl} ${moe_flags}"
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
            '"${exe}" serve "${model}" --port ${port} --host ${host} '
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
        start_template='"${exe}" server --port ${port} --model "${model}"',
        description="LM Studio CLI (lms) local server.",
        docs_url="https://lmstudio.ai",
    ),
    "seppia": EngineAdapter(
        key="seppia",
        name="seppia",
        executable="seppia",
        candidates=["~/.local/bin/seppia", "/usr/local/bin/seppia"],
        version_args=["--version"],
        start_template=(
            '"${exe}" serve "${model}" --drafter ${drafter} --quant kv=seal2 '
            "--embed-host --vram-budget auto --ctx ${ctx} --port ${port} "
            "--host ${host} --no-vision"
        ),
        health_path="/v1/models",
        models_path="/v1/models",
        chat_path="/v1/chat/completions",
        description=(
            "seppia: inference server with DFlash2/Native MTP speculative decoding. "
            "Engine-specific flags (drafter, etc.) come from route.extra_vars."
        ),
        docs_url="https://github.com/DFlame-sep/seppia",
    ),
    "strata": EngineAdapter(
        key="strata",
        name="Strata",
        executable="strata",
        candidates=["~/.local/bin/strata", "/usr/local/bin/strata"],
        version_args=["--version"],
        start_template='"${exe}" serve --profile "${profile}" --port ${port} --host ${host}',
        health_path="/health",
        models_path="/v1/models",
        chat_path="/v1/chat/completions",
        description=(
            "Strata: MTP/DFlash2 speculative decoding server (Niko1221/Strata). "
            "Loads a prepared run config via route.extra_vars.profile. "
            "The default port 8080 conflicts with the LMR gateway — set route.port explicitly."
        ),
        docs_url="https://github.com/Niko1221/Strata",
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
