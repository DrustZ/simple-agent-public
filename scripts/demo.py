#!/usr/bin/env python3
"""Walkthrough demo: run the showcase queries and print answers + tool traces.

Usage:
    uv run python scripts/demo.py            # all demo queries (sonnet-5)
    uv run python scripts/demo.py 2          # just query #2
    uv run python scripts/demo.py --model anthropic:claude-opus-4-8
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from dotenv import load_dotenv

load_dotenv()

DEMOS = [
    "Find the Bill of Materials for the MX1 system.",
    "How many engineering change requests are in the system?",
    "What verification test protocols do we have for the MX1?",
    "What changed between Rev C and Rev D of the risk analysis?",
    "Trace the requirement for electrical leakage testing from the risk file "
    "through to the verification report.",
    "Does our Design History File include everything required by FDA 21 CFR "
    "820.30?",
]


def run(agent, q: str) -> None:
    print("=" * 78)
    print("Q:", q)
    print("-" * 78)
    res = agent.invoke({"messages": [{"role": "user", "content": q}]},
                       config={"recursion_limit": 60})
    for msg in res["messages"]:
        for tc in getattr(msg, "tool_calls", None) or []:
            print(f"  [tool] {tc['name']}({ {k: v for k, v in tc['args'].items() if v is not None} })")
    content = res["messages"][-1].content
    if isinstance(content, list):
        content = " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    print("-" * 78)
    print(content)
    print()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pick", nargs="?", type=int, help="demo # (1-based)")
    ap.add_argument("--model", default="anthropic:claude-sonnet-5")
    args = ap.parse_args()

    from agent.core import make_agent
    agent = make_agent(args.model)
    queries = [DEMOS[args.pick - 1]] if args.pick else DEMOS
    for q in queries:
        run(agent, q)


if __name__ == "__main__":
    main()
