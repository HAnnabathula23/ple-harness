#!/usr/bin/env python3
"""Prepares the run folder of an earlier workflow run to be graded again.

`eval/run.py --regrade` replays what a harness delivered, but only for tasks that
results.json calls a failed judge grading. This marks the task's grading as failed,
and writes results.json if the run was stopped before it could (GitHub ends a job
after six hours). The judge need not be the model that did the work: the entry names
the judge's, the run's own settings.json the other.

Usage: ci/regrade.py <run dir> <entry dir> <task id> <judge's model>
"""

import datetime
import json
import pathlib
import re
import sys

from dev_config import SPONSORED


def seconds(span: dict) -> float:
  start, end = (
      datetime.datetime.fromisoformat(span[k].replace("Z", "+00:00"))
      for k in ("started_at", "finished_at")
  )
  return (end - start).total_seconds()


def route(model: str) -> str:
  return "google-cloud" if model in SPONSORED else "openai-compatible"


def newest_trial(run: pathlib.Path, task: str) -> pathlib.Path:
  """The folder of the harness's last attempt at a task that left something."""
  trials = [
      t
      for t in sorted(run.glob(f"attempt*/jobs/dev/{task}__*"))
      if re.fullmatch(r"attempt\d+", t.parts[-4])
      and (t / "deliverables").is_dir()
  ]
  if not trials:
    sys.exit(f"{run} holds no deliverables of {task}")
  return trials[-1]


def main(run: pathlib.Path, entry: str, task: str, model: str) -> None:
  trial = newest_trial(run, task)
  try:
    saved = json.loads((run / "results.json").read_text())
  except FileNotFoundError:
    log = (run / "console.log").read_text(errors="replace")
    revision = re.search(r"/tasks/([0-9a-f]{40})\b", log)
    worker = json.loads((run / "settings.json").read_text())["model"]
    saved = {
        "submission": "eor-harness",
        "model": f"{route(worker)}/{worker}",
        "judge_model": model,
        "no_export": False,
        "tasks_repo": "google/physical-engineerings-last-exam",
        "tasks_revision": revision[1] if revision else "",
        "tasks": [],
    }
  result = json.loads((trial / "result.json").read_text())
  agent = result.get("agent_result") or {}
  # the kit takes no address for a model of the competition's list
  local = route(model) == "openai-compatible"
  saved.update(submission_dir=entry,
               model_base_url="http://localhost:8080/v1" if local else None)
  saved["tasks"] = [{
      "id": task,
      "score": 0.0,
      "reward": None,
      "measured": False,
      "status": "grader failed: to be graded again",
      "kind": "grader failed",
      "seconds": round(seconds(result["agent_execution"])),
      "trial": str(trial.relative_to(run)),
      "tokens": {
          name: agent.get(f"n_{field}_tokens")
          for name, field in (
              ("input", "input"), ("cache", "cache"), ("output", "output"))
      },
      "graded_by": "",
      "artifact": "",
      "claimed": None,
  }]
  (run / "results.json").write_text(json.dumps(saved, indent=2))


if __name__ == "__main__":
  main(pathlib.Path(sys.argv[1]).resolve(), *sys.argv[2:5])
