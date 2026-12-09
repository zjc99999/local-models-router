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


if __name__ == "__main__":
    unittest.main(verbosity=2)
