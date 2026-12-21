"""Image search over the vault — a thin bridge to ingest/image_index.py.

The index (Claude-written descriptions of every note image + paper_ink's annotated
pages, embedded locally) is built by `make index`. This module only queries it, via
the ingest venv, so the MCP server doesn't need fastembed/ONNX in its own venv.
"""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / "ingest" / ".venv" / "bin" / "python"
SCRIPT = ROOT / "ingest" / "image_index.py"


def search_images(query: str, k: int = 8, kind: str | None = None, source: str | None = None) -> dict:
    if not PY.exists():
        return {"error": "ingest venv missing — run `make ink-setup` then `make index` in the second-brain repo"}
    cmd = [str(PY), str(SCRIPT), "search", query, "-k", str(k), "--json"]
    if kind:
        cmd += ["--kind", kind]
    if source:
        cmd += ["--type", source]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=SCRIPT.parent)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        return {"error": msg[-1] if msg else "image_index search failed"}
    return {"results": json.loads(r.stdout)}
