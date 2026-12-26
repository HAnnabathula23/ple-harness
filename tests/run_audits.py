"""Measures the checking engineer: does it find a mistake planted for it?

The practice tasks can write their own deliverables, right or with one change
missed. Everything in them then agrees with the mistake, as in the work of an
engineer who never saw the e-mail. A script hands these files in through the
harness, and the auditor that looks at them is a real model. A mistake counts as
found if the findings name it. On right work every finding is a false alarm.

  LIVE_BASE_URL=https://.../v1 LIVE_API_KEY=... python tests/run_audits.py \
      --models "a b" --configs "full AUDIT_TURNS=8" --out ../audits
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
import tempfile
import time
import traceback
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_practice  # noqa: E402
from evaluator import Box  # noqa: E402
from practice.recorder import Recorder  # noqa: E402
from practice.world import World  # noqa: E402


class Engineer:
  """Plays the agent: puts the finished files in place and reports.

  Attributes:
    review: The auditor's findings, "" if it had none, None if it never ran.
  """

  def __init__(self, final: str, app_calls: list[tuple[str, dict]]):
    self.final, self.review = final, None
    self.steps = [[("bash", {"command": "cp -r /tmp/planted/. /app/output/ && ls /app/output"})]]
    self.steps += [[("mcp_call", {"tool": f"apps__{tool}", "arguments": arguments})]
                   for tool, arguments in app_calls]

  def __call__(self, asked: dict[str, Any]) -> dict[str, Any] | None:
    system, last = asked["messages"][0]["content"], asked["messages"][-1]
    if "independent checking engineer" in system:
      return None  # the real model
    text = last["content"] if isinstance(last["content"], str) else ""
    if "Before you finish, check your work" in text:
      found = re.search(r"<review>\n(.*?)\n</review>", text, re.S)
      self.review = found[1] if found else ""
    if self.steps:
      return {"tool_calls": self.steps.pop(0)}
    return {"text": self.final}


def audit(recorder: Recorder, address: str, folder: str, name: str, planted: str,
          model: str, config: str, repeat: int, limit: int) -> dict[str, Any]:
  """One audit of one set of deliverables."""
  run = f"{model}-{config}-{name}-{planted or 'right'}-{repeat}"
  key = re.sub(r"[^\w.-]+", "_", run.replace("=", ""))
  out = os.path.join(folder, key)
  os.makedirs(out, exist_ok=True)
  recorder.folders[key] = out
  task, box, calls = importlib.import_module(f"practice.{name}"), Box(), []
  world = World(task.state()) if hasattr(task, "state") else None
  missed = (planted,) if planted else ()
  with tempfile.TemporaryDirectory() as desk:
    task.make(desk)
    final = task.deliver(desk, missed, *(
        [lambda tool, **arguments: calls.append((tool, arguments))] if world else []))
    shutil.copytree(f"{desk}/output", box.local("/tmp/planted"))
  task.make(box.local("/app"))
  engineer = recorder.actors[key] = Engineer(final, calls)
  server, servers = None, []
  if world:
    server, url = world.serve()
    servers = [{"name": "apps", "url": url, "transport": "streamable-http"}]
  env = {k: v for k, v in os.environ.items()
         if not k.startswith("LIVE_") and k != "RESULTS_PASSPHRASE"}
  env |= {"MODEL_NAME": model, "MODEL_API": f"openai-compatible/{model}",
          "MODEL_BASE_URL": f"{address}/{key}/v1", "MODEL_API_KEY": "practice",
          **run_practice.settings(config), "VERIFY_ROUNDS": "1", "FILE_CHECKS": "0"}
  began = time.time()
  try:
    with open(f"{out}/harness.log", "wb") as errors:
      result = box.run(env, task.INSTRUCTION, limit, servers, errors=errors)
  finally:
    if server:
      server.shutdown()
  said = engineer.review or ""
  signs = task.SIGNS.get(planted, ())
  line = {
      "task": name, "model": model, "config": config, "planted": planted, "repeat": repeat,
      "audited": engineer.review is not None and any(
          x.startswith("audit: ") and "turn(s)" in x for x in result["log"]),
      "found": bool(signs) and all(re.search(s, said, re.I) for s in signs),
      "findings": len(re.findall(r"^\s*(?:\d+[.)]|[-*])\s", said, re.M)) or int(bool(said)),
      "minutes": round((time.time() - began) / 60, 1),
      "input_tokens": sum(u["input_tokens"] for u in result["usage"]),
      "output_tokens": sum(u["output_tokens"] for u in result["usage"])}
  with open(f"{out}/result.json", "w", encoding="utf-8") as f:
    json.dump({**line, "review": engineer.review, "log": result["log"],
               "end": result["end"]}, f, indent=1)
  box.remove()
  return line


def table(lines: list[dict[str, Any]]) -> str:
  groups = collections.defaultdict(list)
  for r in lines:
    if r["audited"]:
      groups[r["model"], r["config"]].append(r)
  rows = ["| Model | Auditor | Planted mistakes found | Findings on right work | Input tokens |"
          " Output tokens | Minutes |", "|---|---|---|---|---|---|---|"]
  for (model, config), rs in sorted(groups.items()):
    planted, right = [r for r in rs if r["planted"]], [r for r in rs if not r["planted"]]
    mean = lambda key: statistics.mean(r[key] for r in rs)  # noqa: E731, B023
    rows.append(
        f"| {model} | {config} | {sum(r['found'] for r in planted)} of {len(planted)} |"
        f" {sum(r['findings'] for r in right)} in {len(right)} audits |"
        f" {mean('input_tokens'):,.0f} | {mean('output_tokens'):,.0f} | {mean('minutes'):.1f} |")
  failed = sum(not r["audited"] for r in lines)
  return "\n".join(rows) + (f"\n\nWithout an answer from the auditor: {failed}" if failed else "")


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--models", required=True)
  ap.add_argument("--tasks", default=" ".join(run_practice.TASKS))
  ap.add_argument("--configs", default="full")
  ap.add_argument("--repeats", type=int, default=1)
  ap.add_argument("--parallel", type=int, default=6)
  ap.add_argument("--limit", type=int, default=3600, help="seconds for one audit")
  ap.add_argument("--stop-after", type=int, default=0,
                  help="seconds after which no further audit starts")
  ap.add_argument("--out", required=True)
  a = ap.parse_args()
  if not Box().wrapper:
    raise SystemExit("models' commands need sandbox-exec (macOS) or bwrap (Linux)")
  os.makedirs(a.out, exist_ok=True)
  recorder = Recorder(os.environ["LIVE_BASE_URL"], os.environ["LIVE_API_KEY"])
  server, address = recorder.serve()
  began, lines = time.time(), []

  def job(*what: Any) -> dict[str, Any] | None:
    if a.stop_after and time.time() - began > a.stop_after:
      return None
    return audit(recorder, address, a.out, *what, a.limit)

  jobs = [(t, planted, m, c, n) for n in range(1, a.repeats + 1) for t in a.tasks.split()
          for planted in ("", *importlib.import_module(f"practice.{t}").SIGNS)
          for c in a.configs.split() for m in a.models.split()]
  with concurrent.futures.ThreadPoolExecutor(a.parallel) as pool:
    waiting = {pool.submit(job, *j): j for j in jobs}
    for done in concurrent.futures.as_completed(waiting):
      try:
        line = done.result()
      except Exception:  # pylint: disable=broad-exception-caught
        with open(f"{a.out}/errors.txt", "a", encoding="utf-8") as f:
          f.write(f"{waiting[done]}\n{traceback.format_exc()}\n")
        print(json.dumps({"run": waiting[done], "error": "see errors.txt"}), flush=True)
        continue
      if line:
        lines.append(line)
        print(json.dumps(line), flush=True)
  server.shutdown()
  with open(f"{a.out}/results.json", "w", encoding="utf-8") as f:
    json.dump({"runs": lines, "tasks": [{
        "id": f"{r['task']} {r['planted'] or 'right'} {r['model']} {r['config']} {r['repeat']}",
        "score": float(r["found"]), "status": f"{r['findings']} findings",
        "seconds": 60 * r["minutes"], "tokens": {
            "input": r["input_tokens"], "output": r["output_tokens"]}}
                                        for r in lines]}, f, indent=1)
  if lines:
    print(table(lines))
  return 0 if lines else 1


if __name__ == "__main__":
  sys.exit(main())
