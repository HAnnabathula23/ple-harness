"""Tests for the practice tasks: right work gets full marks, wrong work does not.

  python tests/test_practice.py
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_audits  # noqa: E402
import run_practice  # noqa: E402
from practice import (  # noqa: E402
    anchors, cylinders, floor_plan, lift_permit, noise_wall, pipes, pump_station, rooftop_unit,
    ventilation, world)
from practice.recorder import spoken  # noqa: E402


def client(url: str):
  """A function that calls a tool of the made-up applications."""

  def call(tool: str, **arguments) -> dict:
    ask = urllib.request.Request(url, json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments}}).encode())
    with urllib.request.urlopen(ask) as answer:
      return json.loads(json.loads(answer.read())["result"]["content"][0]["text"])

  return call


def failed(task, *missed: str, extra=None) -> list[str]:
  """The checks that a delivery fails which missed these changes."""
  with tempfile.TemporaryDirectory() as app:
    task.make(app)
    if not hasattr(task, "state"):
      final, state = task.deliver(app, missed), {}
    else:
      apps = world.World(task.state())
      server, url = apps.serve()
      final, state = task.deliver(app, missed, client(url)), apps.state
      if extra:
        extra(client(url))
      server.shutdown()
    checks = run_practice.grade(task, app, final, state)[1]
    return [name for name, ok in checks.items() if not ok]


def test_right_work_gets_full_marks():
  for task in (anchors, pipes, floor_plan, cylinders, rooftop_unit, lift_permit, ventilation,
               noise_wall, pump_station):
    assert not failed(task), (task.__name__, failed(task))


def test_every_missed_change_costs_marks():
  for task in (anchors, pipes, floor_plan, cylinders, rooftop_unit, lift_permit, ventilation,
               noise_wall, pump_station):
    for change in getattr(task, "SIGNS", task.CHANGES):
      assert failed(task, change), (task.__name__, change)
  assert "!no anchor too small" in failed(anchors, "concrete")
  assert "!the plates in scope, and no others" in failed(anchors, "deleted")
  assert "!no pipe too small" in failed(pipes, "friction")
  assert "pump head within 2%" in failed(pipes, "future")
  assert "!no occupant load too low" in failed(floor_plan, "use")
  assert "memo gives the widths needed" in failed(floor_plan, "shared")
  assert failed(ventilation, "hood") == ["fume hoods in C106", "supply fan"]
  assert failed(ventilation, "markup") == ["box size 8 as marked", "all boxes"]
  assert "C207 as scheduled" in failed(ventilation, "withdrawn")
  for change in ("speed", "traffic", "night", "storey", "cable", "driveway", "step"):
    assert any(x.startswith("!") for x in failed(noise_wall, change)), change
  assert "cost within 4% of the best" in failed(noise_wall, "bought")
  assert failed(pump_station, "submergence") == ["found: submergence"]
  assert "found: inflow" in failed(pump_station, "inflow")
  assert "!the unit is not accepted" in failed(rooftop_unit, "breaker", "crane")
  assert "!one e-mail, to the contractor alone" in failed(
      rooftop_unit, extra=lambda call: call(
          "mail_send_email", to=["someone@else.example"], subject="Copy", body="Hello"))


class Idle(http.server.BaseHTTPRequestHandler):
  """A model that writes one file, or as the auditor finds one mistake."""

  def log_message(self, *args):
    pass

  def do_POST(self):  # noqa: N802
    asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    assert self.headers["Authorization"] == "Bearer the-key"
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream")
    self.end_headers()
    if "checking engineer" in asked["messages"][0]["content"]:
      # with AUDIT_BLIND it sees the work only after giving results of its own
      first, last = (json.dumps(asked["messages"][n]) for n in (1, -1))
      blind = "You will see what is in the engineer's files" in first
      assert blind != ("VR-15E is not accepted" in first), first
      if blind and len(asked["messages"]) == 2:
        assert "/app/output/RTU-3_review.xlsx" in first, first
        answer = {"text": "Breaker 50 A, crane day 10 February 2027."}
      else:
        assert "VR-15E is not accepted" in last and "mail_reply_to_email" in last, last
        answer = {"text": "1. The e-mail leaves out the crane day, 10 February 2027."}
    elif len(asked["messages"]) == 2:
      answer = {"tool_calls": [("bash", {
          "command": "echo '{\"rooms\": {}}' > /app/output/egress.json"})]}
    else:
      answer = {"text": "Done."}
    self.wfile.write(b"".join(spoken(answer)))


def test_a_greedy_script_fails_alone():
  box = run_practice.Box()
  if box.wrapper == "bwrap":  # Linux, where the practice runs take place
    greedy = box.exec({"command": "python3 -c 'print(len(bytearray(6 * 10**9)))'"})
    assert greedy["exit_code"] and "MemoryError" in greedy["output"], greedy
    normal = box.exec({"command": "python3 -c 'print(len(bytearray(10**9)))';"
                                  " cat /proc/self/oom_score_adj"})
    assert normal["output"].split() == ["1000000000", "1000"], normal
  box.remove()


def test_a_whole_run():
  model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Idle)
  threading.Thread(target=model.serve_forever, daemon=True).start()
  with tempfile.TemporaryDirectory() as out:
    recorder = run_practice.Recorder(
        f"http://127.0.0.1:{model.server_port}/v1", "the-key")
    server, address = recorder.serve()
    line = run_practice.play(recorder, address, out, "floor_plan", "some/model",
                             "base", 1, 120)
    assert line["end"] == "done" and line["score"] == 0, line
    assert "!json has the rooms that count, and no others" in line["failed"], line
    folder = f"{out}/some_model-base-floor_plan-1"
    with open(f"{folder}/calls.jsonl", encoding="utf-8") as f:
      calls = [json.loads(x) for x in f]
    assert [c["status"] for c in calls] == [200] * len(calls), calls
    assert calls[0]["tool_calls"][0]["name"] == "bash", calls[0]
    assert calls[1]["from"] == 2 and calls[-1]["text"] == "Done.", calls
    assert os.path.exists(f"{folder}/output/egress.json")
    assert "the-key" not in "".join(
        open(f"{folder}/{n}", encoding="utf-8").read()
        for n in ("calls.jsonl", "requests.jsonl", "result.json"))
    assert "| some/model | base | all tasks | 1 | 0.000 |" in run_practice.table([line])
    server.shutdown()
  model.shutdown()


def test_an_audit():
  model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Idle)
  threading.Thread(target=model.serve_forever, daemon=True).start()
  with tempfile.TemporaryDirectory() as out:
    recorder = run_practice.Recorder(
        f"http://127.0.0.1:{model.server_port}/v1", "the-key")
    server, address = recorder.serve()
    lines = [run_audits.audit(recorder, address, out, "rooftop_unit", planted, "some/model",
                              config, 1, 3600)
             for planted, config in (("crane", "full"), ("weight", "full"), ("", "full"),
                                     ("crane", "AUDIT_BLIND=1"), ("crane", "AUDITORS=2"))]
    assert [(r["audited"], r["found"], r["findings"]) for r in lines] == [
        (True, True, 1), (True, False, 1), (True, False, 1), (True, True, 1), (True, True, 2)], lines
    assert "| some/model | full | 1 of 2 | 1 in 1 audits |" in run_audits.table(lines)
    server.shutdown()
  model.shutdown()


if __name__ == "__main__":
  count = 0
  for name, test in list(globals().items()):
    if name.startswith("test_") and callable(test):
      test()
      print("ok", name)
      count += 1
  print(count, "tests passed")
