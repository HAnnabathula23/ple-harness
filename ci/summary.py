"""Prints a score table from eval/run.py results.json files.

It shows only task ids, scores, statuses, times and token counts, never task
content, so it is safe for a public CI log. Usage:
python ci/summary.py <run>/results.json [...]
"""

from __future__ import annotations

import json
import sys


def main(paths: list[str]) -> None:
  rows = []
  for path in paths:
    try:
      with open(path, encoding="utf-8") as f:
        rows += json.load(f).get("tasks", [])
    except (OSError, ValueError) as exc:
      print(f"| (no results: {path}: {type(exc).__name__}) | | | | |")
  print("| Task | Score | Status | Minutes | Tokens in / cached / out |")
  print("|---|---|---|---|---|")
  for r in sorted(rows, key=lambda r: r.get("id", "")):
    tok = r.get("tokens") or {}
    vals = [tok.get(k) for k in ("input", "cache", "output")]
    tokens = " / ".join("-" if v is None else f"{v:,}" for v in vals)
    minutes = f"{r['seconds'] / 60:.0f}" if r.get("seconds") else "-"
    status = str(r.get("status", ""))[:60].replace("|", "/")
    print(f"| {r.get('id')} | {r.get('score', 0):.3f} | {status} | {minutes}"
          f" | {tokens} |")
  if rows:
    mean = sum(r.get("score", 0) for r in rows) / len(rows)
    print(f"\nMean over {len(rows)} task(s): {mean:.3f}")


if __name__ == "__main__":
  main(sys.argv[1:])
