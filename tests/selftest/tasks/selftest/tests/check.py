"""Prints 1.0 if the self-test's answer file holds the right total, else 0.0."""

import json

try:
  with open("/app/output/answer.json", encoding="utf-8") as f:
    ok = abs(json.load(f)["total_kN"] - 100.0) < 1e-6
except (OSError, ValueError, KeyError, TypeError):
  ok = False
print(1.0 if ok else 0.0)
