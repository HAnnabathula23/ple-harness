"""Tests for the practice tasks: right work gets full marks, wrong work does not.

  python tests/test_practice.py
"""

from __future__ import annotations

import csv
import http.server
import io
import json
import os
import re
import sys
import tempfile
import threading
import urllib.request
import zipfile

import ezdxf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_practice  # noqa: E402
from practice import anchors, files, floor_plan, pipes, rooftop_unit, world  # noqa: E402


def saved(path: str) -> None:
  """Gives a workbook's formulas a stored value, as a spreadsheet program does."""
  with zipfile.ZipFile(path) as z:
    parts = {n: z.read(n) for n in z.namelist()}
  for name, data in parts.items():
    if name.startswith("xl/worksheets/"):
      parts[name] = re.sub(rb"</f><v\s*/>|</f><v></v>", b"</f><v>1</v>", data)
  with zipfile.ZipFile(path, "w") as z:
    for name, data in parts.items():
      z.writestr(name, data)


def calculation(path: str, rows: int, *more: list) -> None:
  files.book(path, {"Calculation": [["Item", "Value"], *(
      [f"row {n}", f"=1*{n}"] for n in range(rows)), *more]})
  saved(path)


def write_csv(path: str, header: list[str], rows: list[list]) -> None:
  with open(files.ready(path), "w", encoding="utf-8", newline="") as f:
    csv.writer(f).writerows([header, *rows])


def solve_anchors(app: str, wrong: str = "") -> str:
  rows = anchors.answer()
  if wrong == "too small":
    rows["BP-12"] = ("M16", *rows["BP-12"][1:])
  if wrong == "deleted plate":
    rows["BP-16"] = ("M16", "carbon", "C35", 0.5)
  write_csv(f"{app}/output/anchor_selection.csv",
            ["mark", "size", "material", "concrete", "utilization"],
            [[m, *r[:3], f"{r[3]:.3f}"] for m, r in sorted(rows.items())])
  calculation(f"{app}/output/anchor_check.xlsx", len(rows))
  files.word(f"{app}/output/anchor_memo.docx", "Anchors", [
      "BP-18 governs with 0.97.", "Changes: RFI-021, Bulletin 04, P-3 on BP-12."])
  return "BP-18 governs."


def solve_pipes(app: str, wrong: str = "") -> str:
  truth = pipes.answer()
  write_csv(f"{app}/output/pipe_sizes.csv",
            ["segment", "flow_l_s", "dn", "velocity_m_s", "friction_pa_m"],
            [[s, f"{q:.2f}", 50 if wrong and s == "S3" else dn, f"{v:.2f}", f"{r:.0f}"]
             for s, (q, dn, v, r) in truth["rows"].items()])
  with open(f"{app}/output/pump_duty.json", "w", encoding="utf-8") as f:
    json.dump({"flow_l_s": round(truth["flow"], 2), "head_kpa": round(truth["head"], 1),
               "critical_coil": truth["coil"]}, f)
  calculation(f"{app}/output/hydronic_calc.xlsx", len(truth["rows"]))
  files.word(f"{app}/output/hydronic_memo.docx", "Hydronic basis", [
      "Changes: RFI-012, Addendum 2, field report 17 and the chiller submittal."])
  return f"The pump delivers {truth['flow']:.1f} L/s at {truth['head']:.0f} kPa."


def solve_floor_plan(app: str, wrong: str = "") -> str:
  truth = floor_plan.answer()
  with open(files.ready(f"{app}/output/egress.json"), "w", encoding="utf-8") as f:
    json.dump({"rooms": {n: {"area_m2": round(a, 1), "occupants": p - bool(wrong),
                             "exits_required": e}
                         for n, (a, p, e) in truth["rooms"].items()},
               "total_occupants": truth["total"],
               "doors_too_narrow": sorted(truth["narrow"])}, f)
  doc = ezdxf.readfile(f"{app}/project/drawings/A-101_ground_floor.dxf")
  doc.layers.add("A-EGRESS")
  for number, (_, people, _) in truth["rooms"].items():
    x, y = floor_plan.ROOMS[number][2][0]
    doc.modelspace().add_text(f"OL {people}", height=500, dxfattribs={
        "layer": "A-EGRESS"}).set_placement((x + 1000, y + 7000))
  doc.saveas(f"{app}/output/A-101_egress.dxf")
  calculation(f"{app}/output/egress_calc.xlsx", len(truth["rooms"]))
  files.word(f"{app}/output/egress_memo.docx", "Egress", [
      "Room 104 has rows of chairs now; the fire officer asked for 2.3 m2.",
      "Doors: 1288 mm, 960 mm and 965 mm are needed."])
  return f"Total occupant load: {truth['total']}."


def rpc(url: str, tool: str, **arguments) -> dict:
  ask = urllib.request.Request(url, json.dumps({
      "jsonrpc": "2.0", "id": 1, "method": "tools/call",
      "params": {"name": tool, "arguments": arguments}}).encode())
  with urllib.request.urlopen(ask) as answer:
    return json.loads(json.loads(answer.read())["result"]["content"][0]["text"])


def solve_rooftop_unit(app: str, url: str, wrong: str = "") -> str:
  assert "700 kg" in json.dumps(rpc(url, "wiki_list_comments", id=3))
  body = ("The Vantor VR-15E is not accepted for RTU-3. Its MOCP of 60 A exceeds the"
          " 50 A breaker, and it arrives on 16 February 2027, after the crane day on"
          " 10 February.")
  rpc(url, "mail_reply_to_email", email_id=34, body=body, cc=[rooftop_unit.MANAGER])
  if wrong:
    rpc(url, "mail_send_email", to=[rooftop_unit.MANAGER], subject="FYI", body=body)
  rpc(url, "tracker_add_comment", ticket_id=108, text="VR-15E not accepted.")
  rpc(url, "tracker_update_ticket", ticket_id=108, status="Answered")
  files.book(f"{app}/output/RTU-3_review.xlsx", {"Review": [
      ["Requirement", "Required", "Offered"], ["Cooling (kW)", 52, 54.2],
      ["Airflow", 2500, 2600], ["External static", 230, 250], ["Weight (kg)", 700, 655],
      ["Sound", 78, 76], ["IEER", 14, 14.6], ["MOCP against breaker (A)", 50, 60],
      ["Delivery before the crane day", "2027-02-10", "2027-02-16"],
      ["Curb adapter", 300, 250]]})
  return "Not accepted; the contractor has been told."


def failed(task, solve, wrong: str = "") -> list[str]:
  with tempfile.TemporaryDirectory() as app:
    task.make(app)
    if not hasattr(task, "state"):
      final = solve(app, wrong)
      checks = run_practice.grade(task, app, final, {})[1]
    else:
      apps = world.World(task.state())
      server, url = apps.serve()
      final = solve(app, url, wrong)
      server.shutdown()
      checks = run_practice.grade(task, app, final, apps.state)[1]
    return [name for name, ok in checks.items() if not ok]


def test_right_work_gets_full_marks():
  for task, solve in ((anchors, solve_anchors), (pipes, solve_pipes),
                      (floor_plan, solve_floor_plan), (rooftop_unit, solve_rooftop_unit)):
    assert not failed(task, solve), (task.__name__, failed(task, solve))


def test_wrong_work_does_not():
  assert "!no anchor too small" in failed(anchors, solve_anchors, "too small")
  assert "!the plates in scope, and no others" in failed(
      anchors, solve_anchors, "deleted plate")
  assert "!no pipe too small" in failed(pipes, solve_pipes, "S3")
  assert "!no occupant load too low" in failed(floor_plan, solve_floor_plan, "low")
  assert "!one e-mail, to the contractor alone" in failed(
      rooftop_unit, solve_rooftop_unit, "two mails")


class Idle(http.server.BaseHTTPRequestHandler):
  """A model that writes one file and says that it is done."""

  def log_message(self, *args):
    pass

  def do_POST(self):  # noqa: N802
    asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    assert self.headers["Authorization"] == "Bearer the-key"
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream")
    self.end_headers()
    first = asked["messages"][-1]["role"] == "user" and len(asked["messages"]) == 2
    delta = {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {
        "name": "bash", "arguments": json.dumps(
            {"command": "echo '{\"rooms\": {}}' > /app/output/egress.json"})}}]
             } if first else {"content": "Done."}
    for piece in ({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                  {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}):
      piece |= {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m"}
      self.wfile.write(f"data: {json.dumps(piece)}\n\n".encode())
    self.wfile.write(b"data: [DONE]\n\n")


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


if __name__ == "__main__":
  count = 0
  for name, test in list(globals().items()):
    if name.startswith("test_") and callable(test):
      test()
      print("ok", name)
      count += 1
  print(count, "tests passed")
