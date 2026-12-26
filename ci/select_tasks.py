"""Prints the dev tasks to run as a JSON list, for the dev-eval workflow.

Usage: python ci/select_tasks.py <ple>/eval/dev_set.yaml SPEC

SPEC is `all`, a grading kind (`checks`, `checks-judge`, `rubric`), or task ids
separated by commas or spaces.
"""

from __future__ import annotations

import json
import re
import sys


def tasks(path: str) -> dict[str, str]:
  """Returns {task id: grading kind} from dev_set.yaml."""
  found, current = {}, None
  with open(path, encoding="utf-8") as f:
    for line in f:
      m = re.match(r"- id:\s*(\S+)", line)
      if m:
        current = m.group(1)
        found[current] = ""
        continue
      m = re.match(r"\s+grading:\s*(\S+)", line)
      if m and current:
        found[current] = m.group(1)
  return found


def select(path: str, spec: str) -> list[str]:
  known = tasks(path)
  spec = spec.strip()
  if spec == "all":
    return list(known)
  if spec in set(known.values()):
    return [t for t, kind in known.items() if kind == spec]
  wanted = [t for t in re.split(r"[,\s]+", spec) if t]
  unknown = [t for t in wanted if t not in known]
  if unknown or not wanted:
    raise SystemExit(f"unknown task ids: {unknown or spec!r}")
  return wanted


if __name__ == "__main__":
  print(json.dumps(select(sys.argv[1], sys.argv[2])))
