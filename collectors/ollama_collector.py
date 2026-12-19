#!/usr/bin/env python3
"""Ollama local collector. Writes JSON status to collectors/out/ollama.json."""

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

# Defaults
DEFAULT_URL = "http://localhost:11434"
DEFAULT_OUT_DIR = "collectors/out"
OUT_FILE = DEFAULT_OUT_DIR + "/ollama.json"

def main():
    parser = argparse.ArgumentParser(description="Ollama model status collector")
    parser.add_argument("--url", default=DEFAULT_URL, help="Ollama endpoint (default: localhost:11434)")
    parser.add_argument("--out", default=OUT_FILE, help="Output JSON file path")
    args = parser.parse_args()

    out_dir = os.path.dirname(args.out)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    data = {
        "collector": "ollama",
        "model": None,
        "endpoint": args.url,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "data": {},
        "error": None
    }

    try:
        # Get running models from /api/ps first
        req_ps = urllib.request.Request(f"{args.url}/api/ps", method="GET")
        with urllib.request.urlopen(req_ps, timeout=5) as resp_ps:
            ps_data = json.loads(resp_ps.read().decode())
            running_models = [m.get("name", "") for m in ps_data.get("models", [])]
            
        # Get available models from /api/tags
        req = urllib.request.Request(f"{args.url}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            tags_data = json.loads(resp.read().decode())
        
        # qwen3.5_9b_loaded means model appears in RUNNING /api/ps list
        data["data"]["running"] = running_models
        data["model"] = "qwen3.5:9b" if "qwen3.5:9b" in running_models else None
        data["data"]["tags"] = tags_data
        
        # qwen3.5_9b_loaded is true if model appears in /api/ps running models (not installed list)
        data["data"]["qwen3.5_9b_loaded"] = "qwen3.5:9b" in running_models

    except urllib.error.URLError as e:
        data["error"] = f"Endpoint unreachable: {e.reason if hasattr(e, 'reason') else str(e)}"
    except Exception as e:
        data["error"] = str(e)

    # Write output
    with open(args.out, "w") as f:
        json.dump(data, f, indent=2)

    return 0 if not data["error"] else 2

if __name__ == "__main__":
    sys.exit(main())
