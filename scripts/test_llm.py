"""Smoke test: send a trivial prompt through the configured LLM provider and print the reply.

Usage:
    python scripts/test_llm.py              # provider from config.json
    python scripts/test_llm.py gemini       # force the gemini provider
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.llm import get_provider  # noqa: E402


def main() -> None:
    config = json.loads((ROOT / "config.json").read_text())
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("provider", nargs="?", default=None, help="mock, anthropic, or a name under providers in config.json (e.g. gemini)")
    args = parser.parse_args()
    if args.provider:
        config["llm_provider"] = args.provider

    provider = get_provider(config)
    print(f"provider={type(provider).__name__}")
    print(provider.generate("", "Reply with the single word: ready", max_tokens=10))


if __name__ == "__main__":
    main()
