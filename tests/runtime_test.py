"""Runtime detection tests: engine classification and API shape."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lmr import runtime


class RuntimeTests(unittest.TestCase):
    def test_classify_seppia(self):
        self.assertEqual(
            runtime.classify("/home/zhan/.local/bin/seppia serve /models/qwen.gguf --drafter dflash2"),
            "seppia",
        )

    def test_classify_strata(self):
        self.assertEqual(
            runtime.classify("/home/zhan/.local/share/strata/terminal/0.1.78/python/bin/python3 strata.py launch --family qwen4-35b-a3b --model ud-q4_k_xl --no-tui --yes"),
            "strata",
        )

    def test_classify_other_engines(self):
        self.assertEqual(runtime.classify("/usr/bin/llama-server -m model.gguf"), "llama.cpp")
        self.assertEqual(runtime.classify("ollama serve"), "ollama")
        self.assertEqual(runtime.classify("python -m vllm.entrypoints.openai.api_server"), "vllm")

    def test_classify_excludes_self(self):
        self.assertIsNone(runtime.classify("python3 -m lmr.cli serve-headless"))
        self.assertIsNone(runtime.classify("bash -c python3 -m lmr.gateway"))
        self.assertIsNone(runtime.classify("/usr/bin/nautilus"))

    def test_snapshot_shape(self):
        snap = runtime.snapshot(
            [{"name": "r1", "pid": 999999, "running": False, "log_path": None}],
            None,
            [{"id": "r1", "name": "demo", "engine": "seppia", "port": 8003, "model_path": "/m.gguf"}],
        )
        self.assertIn("processes", snap)
        self.assertIn("routes", snap)
        self.assertTrue(any(r["id"] == "r1" for r in snap["routes"]))


class AdapterWindowsPathTests(unittest.TestCase):
    """Regression: shlex.split() mangles Windows backslash paths."""

    def test_windows_tokenizer_preserves_backslashes_and_quotes(self):
        import os
        from lmr.adapters import EngineAdapter

        real = os.name
        os.name = "nt"
        try:
            cases = {
                r'C:\Program Files\Ollama\ollama.exe -m C:\models\foo.gguf':
                    [r'C:\Program', r'Files\Ollama\ollama.exe', '-m', r'C:\models\foo.gguf'],
                r'D:\models\Qwen4-35B\model.gguf --ngl 99':
                    [r'D:\models\Qwen4-35B\model.gguf', '--ngl', '99'],
                r'"C:\Program Files\My Engine\engine.exe" --model "D:\my models\a.gguf"':
                    [r'C:\Program Files\My Engine\engine.exe', '--model', r'D:\my models\a.gguf'],
            }
            for text, expected in cases.items():
                self.assertEqual(EngineAdapter._split_command(text), expected, text)
        finally:
            os.name = real

    def test_builtin_template_quotes_paths(self):
        from lmr.adapters import BUILTIN_ADAPTERS

        ctx = {"exe": "/x/llama-server", "model": "/x/my model.gguf",
               "port": 5199, "host": "127.0.0.1", "ctx": 8192,
               "ngl": 99, "moe_flags": "", "gpu_mem": "0.9"}
        for key in ("llama.cpp", "vllm", "lmstudio"):
            args = BUILTIN_ADAPTERS[key].build_command(ctx)
            self.assertIn("/x/my model.gguf", args, key)


if __name__ == "__main__":
    unittest.main()
