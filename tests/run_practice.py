"""Plays the practice tasks with real models and scores what they deliver.

The tasks in tests/practice are made up for this repository. Each resembles a
real one in form only: a folder of project documents, some of them outdated or
beside the point, strict deliverables, and an answer that can be checked by
calculation. A score is the share of its checks that pass, or 0 if a check
marked "!" fails (an unsafe result, or a deliverable that nobody could use).

  LIVE_BASE_URL=https://.../v1 LIVE_API_KEY=... python tests/run_practice.py \
      --models "a b" --tasks "anchors pipes" --configs "full base" --out ../practice

One line per run goes to the screen: scores, tokens, times and the names of the
failed checks. What the models wrote goes to the --out folder only.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import importlib
import json
import os
import re
import shutil
import statistics
import sys
import time
import traceback
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from evaluator import ROOT, Box  # noqa: E402
from practice.recorder import Recorder  # noqa: E402
from practice.world import World  # noqa: E402

TASKS = ("lift_permit", "rooftop_unit", "anchors", "cylinders", "pipes", "floor_plan",
         "ventilation", "noise_wall", "pump_station")
# the harness's own features off: what is left is the kit's sample agent with
# our budgets and retries
BASE = "ENG_PROMPT=0,PROBE=0,DOC_TOOLS=0,VERIFY_ROUNDS=0,REVIEWER=0,FILE_CHECKS=0,SWEEP=0,APP_SURVEY=0,DRAFT_AT=0"
CONFIGS = {
    "full": "", "base": BASE, "no-review": "REVIEWER=0", "no-sweep": "SWEEP=0",
    "no-checks": "FILE_CHECKS=0", "no-survey": "APP_SURVEY=0",
    "no-verify": "VERIFY_ROUNDS=0,REVIEWER=0,FILE_CHECKS=0", "no-draft": "DRAFT_AT=0",
    "blind": "AUDIT_BLIND=1", "two-auditors": "AUDITORS=2",
    "two-engineers": "ENGINEERS=2"}
# the hosted models take less context than the one of Stage 2
LIMITS = os.environ.get("LIVE_LIMITS", "COMPACT_AT_TOKENS=110000,MAX_OUTPUT_TOKENS=16000")


def settings(config: str) -> dict[str, str]:
  """The env block of submission.yaml, changed as the configuration says."""
  with open(os.path.join(ROOT, "submission.yaml"), encoding="utf-8") as f:
    block = f.read().split("\nenv:\n", 1)[1]
  env = dict(re.findall(r'^  ([A-Z_]+): "(.*)"$', block, re.M))
  for text in (LIMITS, CONFIGS.get(config, config)):
    env |= dict(item.split("=", 1) for item in text.split(",") if item)
  return env


def grade(task: Any, app: str, final: str, state: dict[str, Any]) -> tuple[float, dict]:
  """The score, and each check's result."""
  final = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", final)  # 1,291 is 1291
  checks = {name: bool(ok) for name, ok in task.grade(app, final, state).items()}
  hard = all(ok for name, ok in checks.items() if name.startswith("!"))
  return (sum(checks.values()) / len(checks) if hard else 0.0), checks


def play(recorder: Recorder, address: str, folder: str, name: str, model: str,
         config: str, repeat: int, limit: int) -> dict[str, Any]:
  """One run: makes the task, has the harness do it, and scores it."""
  run = f"{model}-{config}-{name}-{repeat}".replace("/", "_").replace("=", "")
  out = os.path.join(folder, re.sub(r"[^\w.-]+", "_", run))
  os.makedirs(out, exist_ok=True)
  key = os.path.basename(out)
  recorder.folders[key] = out
  task, box = importlib.import_module(f"practice.{name}"), Box()
  world = World(task.state()) if hasattr(task, "state") else None
  server, servers = None, []
  task.make(box.local("/app"))
  if world:
    server, url = world.serve()
    servers = [{"name": "apps", "url": url, "transport": "streamable-http"}]
  began = time.time()

  def seen(kind: str, what: Any, seconds: float) -> None:
    with open(f"{out}/requests.jsonl", "a", encoding="utf-8") as f:
      if kind in ("read_file", "write_file"):  # their content is in calls.jsonl
        what = {k: {a: b for a, b in v.items() if a != "content_b64"}
                for k, v in what.items()}
      f.write(json.dumps({"at": round(time.time() - began, 1), "kind": kind,
                          "seconds": round(seconds, 1), "what": what}) + "\n")

  env = {k: v for k, v in os.environ.items()
         if not k.startswith("LIVE_") and k != "RESULTS_PASSPHRASE"}
  env |= {"MODEL_NAME": model, "MODEL_API": f"openai-compatible/{model}",
          "MODEL_BASE_URL": f"{address}/{key}/v1", "MODEL_API_KEY": "practice",
          **settings(config)}
  try:
    with open(f"{out}/harness.log", "wb") as errors:
      result = box.run(env, task.INSTRUCTION, limit, servers, seen, errors)
  finally:
    if server:
      server.shutdown()
  end = result["end"] or {}
  final = str(end.get("final_message") or "")
  score, checks = grade(task, box.local("/app"), final, world.state if world else {})
  tokens = {k: sum(u[k] for u in result["usage"]) for k in (
      "input_tokens", "cache_read_tokens", "output_tokens")}
  line = {"task": name, "model": model, "config": config, "repeat": repeat,
          "score": round(score, 3), "minutes": round((time.time() - began) / 60, 1),
          "calls": len(result["usage"]), **tokens, "end": end.get("type"),
          "failed": [n for n, ok in checks.items() if not ok]}
  shutil.copytree(box.local("/app/output"), f"{out}/output", dirs_exist_ok=True)
  with open(f"{out}/result.json", "w", encoding="utf-8") as f:
    json.dump({**line, "checks": checks, "final_message": final, "log": result["log"],
               "error": end.get("message"), "changes": world and world.state["changes"],
               "settings": settings(config)}, f, indent=1)
  box.remove()
  return line


def table(lines: list[dict[str, Any]]) -> str:
  """Mean score, tokens and minutes for each model, configuration and task."""
  groups = collections.defaultdict(list)
  for r in lines:
    groups[r["model"], r["config"], r["task"]].append(r)
    groups[r["model"], r["config"], "all tasks"].append(r)
  rows = ["| Model | Configuration | Task | Runs | Score | Input tokens | Output tokens | Minutes |",
          "|---|---|---|---|---|---|---|---|"]
  for (model, config, task), rs in sorted(groups.items()):
    mean = lambda key: statistics.mean(r[key] for r in rs)  # noqa: E731, B023
    rows.append(f"| {model} | {config} | {task} | {len(rs)} | {mean('score'):.3f} |"
                f" {mean('input_tokens'):,.0f} | {mean('output_tokens'):,.0f} |"
                f" {mean('minutes'):.1f} |")
  return "\n".join(rows)


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--models", required=True)
  ap.add_argument("--tasks", default=" ".join(TASKS))
  ap.add_argument("--configs", default="full")
  ap.add_argument("--repeats", type=int, default=1)
  ap.add_argument("--parallel", type=int, default=4)
  ap.add_argument("--limit", type=int, default=6000, help="seconds for one run")
  ap.add_argument("--stop-after", type=int, default=0,
                  help="seconds after which no further run starts")
  ap.add_argument("--out", required=True)
  a = ap.parse_args()
  words = lambda text: re.split(r"[\s]+", text.strip())  # noqa: E731
  if not Box().wrapper:
    raise SystemExit("models' commands need sandbox-exec (macOS) or bwrap (Linux)")
  os.makedirs(a.out, exist_ok=True)
  recorder = Recorder(os.environ["LIVE_BASE_URL"], os.environ["LIVE_API_KEY"])
  server, address = recorder.serve()
  began, lines = time.time(), []

  def job(repeat: int, config: str, name: str, model: str) -> dict[str, Any] | None:
    if a.stop_after and time.time() - began > a.stop_after:
      return None
    return play(recorder, address, a.out, name, model, config, repeat, a.limit)

  # by repeat first: if time runs out, every configuration has as many runs
  jobs = [(n, c, t, m) for n in range(1, a.repeats + 1) for c in words(a.configs)
          for t in words(a.tasks) for m in words(a.models)]
  with concurrent.futures.ThreadPoolExecutor(a.parallel) as pool:
    waiting = {pool.submit(job, *j): j for j in jobs}
    for done in concurrent.futures.as_completed(waiting):
      try:
        line = done.result()
      except Exception:  # pylint: disable=broad-exception-caught
        # not on the screen: a traceback may quote what a model wrote
        with open(f"{a.out}/errors.txt", "a", encoding="utf-8") as f:
          f.write(f"{waiting[done]}\n{traceback.format_exc()}\n")
        print(json.dumps({"run": waiting[done], "error": "see errors.txt"}), flush=True)
        continue
      if line:
        lines.append(line)
        print(json.dumps(line), flush=True)
  server.shutdown()
  with open(f"{a.out}/results.json", "w", encoding="utf-8") as f:
    # "tasks" has the form of the kit's results, for ci/summary.py
    json.dump({"runs": lines, "tasks": [{
        "id": f"{r['task']} {r['model']} {r['config']} {r['repeat']}",
        "score": r["score"], "status": r["end"], "seconds": 60 * r["minutes"],
        "tokens": {"input": r["input_tokens"], "cache": r["cache_read_tokens"],
                   "output": r["output_tokens"]}} for r in lines]}, f, indent=1)
  if lines:
    print(table(lines))
  return 0 if lines else 1


if __name__ == "__main__":
  sys.exit(main())
