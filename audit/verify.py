"""Verify the audit hash chain.

    python -m audit.verify [--path FILE]

Prints "OK: N events" and exits 0 when the chain is intact (a missing or empty log is
OK with 0 events), or prints "BROKEN at seq N: <reason>" and exits 1. Without --path
it checks <audit_dir>/audit.jsonl from load_config(os.environ.get("AMLCP_CONFIG")).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .log import LOG_NAME, read_log, verify_chain


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m audit.verify", description="Verify the audit hash chain.")
    parser.add_argument("--path", help="audit log file (default: <audit_dir>/audit.jsonl from the config)")
    args = parser.parse_args(argv)
    events = read_log(Path(args.path) if args.path else _default_path())
    ok, bad_seq, reason = verify_chain(events)
    if ok:
        print(f"OK: {len(events)} events")
        return 0
    print(f"BROKEN at seq {bad_seq}: {reason}")
    return 1


def _default_path() -> Path:
    from agent.config import load_config  # lazy, so --path needs nothing from agent/

    return Path(load_config(os.environ.get("AMLCP_CONFIG"))["audit_dir"]) / LOG_NAME


if __name__ == "__main__":
    sys.exit(main())
