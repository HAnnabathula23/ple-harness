"""End-to-end smoke test of serve.py without Docker.

It starts serve.py and a mock evaluator that runs the harness's requests in a
local sandbox folder (paths under /app and /tmp are mapped into it).

Scripted mode (default) also starts a scripted OpenAI-compatible model server
and checks the flow the harness adds on top of custom-openai: workspace probe,
the sweep for superseded requirements, document tools and search, page images,
the verification round with its file checks, the auditor, the final file gate
and a rate-limit retry. A second, 16-second task has a model that stops
answering during its repairs: the answer it had finished must still arrive.

Live mode (--live) points the harness at a real OpenAI-compatible endpoint (a
free API tier works) and gives it a small synthetic footing check, written for
this test and unrelated to the competition data, whose answer depends on
noticing a superseding addendum. It checks the deliverables and the answer.

  python tests/mock_eval.py
  LIVE_BASE_URL=https://.../v1 LIVE_MODEL=<model> LIVE_API_KEY=... \
      python tests/mock_eval.py --live

Commands the model runs go through macOS sandbox-exec (or bubblewrap on Linux)
with no network and no writes outside the sandbox folder.

Needs the packages in requirements.txt and reportlab.
"""

from __future__ import annotations

import asyncio
import base64
import email.message
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import websockets

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from test_engtools import make_pdf  # noqa: E402

SB = os.path.realpath(tempfile.mkdtemp(prefix="ple-mock-"))
SEEN: list[dict] = []  # requests the fake model received
RATE_LIMITED: list[bool] = []  # set once the fake model has answered 429
MAP = re.compile(r"(?<![\w./-])/(app|tmp)(?=/|\b)")
LIVE = "--live" in sys.argv
STALL_TASK = "Size footing F1 and write its width to /app/output/width.json."
STALL_ANSWER = "The footing is 3.3 m wide: see /app/output/width.json."
OVER = threading.Event()  # set at the end, so that stalled replies stop


def local(path: str) -> str:
  """Maps a container path into the sandbox; never resolves outside it."""
  return SB + os.path.normpath(os.path.join("/app", path))


def inside(data: bytes, path: str) -> bytes:
  """Points a script's /app and /tmp paths into the sandbox, as in commands."""
  if not path.endswith((".py", ".sh")):
    return data
  text = data.decode("utf-8", "surrogateescape")
  text = MAP.sub(lambda m: SB + m.group(0), text)
  return text.encode("utf-8", "surrogateescape")


def sandboxed(cmd: str) -> list[str]:
  """Wraps a bash command so it cannot write outside SB or use the network."""
  if sys.platform == "darwin" and shutil.which("sandbox-exec"):
    profile = (
        "(version 1)(allow default)(deny network*)(deny file-write*)"
        f'(allow file-write* (subpath "{SB}") (subpath "/dev"))'
    )
    return ["sandbox-exec", "-p", profile, "bash", "-c", cmd]
  if shutil.which("bwrap"):
    return ["bwrap", "--ro-bind", "/", "/", "--bind", SB, SB, "--dev", "/dev",
            "--proc", "/proc", "--unshare-net", "--die-with-parent",
            "bash", "-c", cmd]
  if LIVE:
    raise SystemExit("live mode needs sandbox-exec (macOS) or bwrap (Linux)")
  return ["bash", "-c", cmd]


def free_port() -> int:
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


# --- the scripted model ----------------------------------------------------------


def call(name, **args):
  return {"name": name, "arguments": json.dumps(args)}


def script(req: dict) -> tuple[str, list[dict]]:
  """Returns (text, tool calls) for one request."""
  messages = req["messages"]
  if "independent checking engineer" in messages[0]["content"]:
    names = {t["function"]["name"] for t in req["tools"]}
    assert names == {"read_file", "read_document", "search_documents",
                     "bash"}, names
    if messages[-1]["role"] == "user":
      # it may calculate, and what it does to the deliverables is undone
      return "", [call("search_documents", query="allowable"),
                  call("write_file", path="/app/output/x.txt", content="x"),
                  call("bash", command=(
                      "pwd; echo $((6*7)) > mine.txt; cat mine.txt;"
                      " echo tampered > /app/output/memo.docx;"
                      " rm /app/output/result.json;"
                      " echo left > /app/output/audit-was-here"))]
    tail = json.dumps(messages[-3:])
    assert "addendum.txt: Addendum 1 supersedes" in tail, tail[:800]
    assert "there is no tool named write_file" in tail, tail[:800]
    assert "/tmp/audit\\n42" in tail, tail[:1200]
    return "1. The memo gives no basis for the 1.0 in allowable settlement.", []
  if req.get("tool_choice") == "none":
    return "Final summary (forced).", []
  k = sum(1 for m in messages if m["role"] == "assistant")
  last_user = next(m for m in reversed(messages) if m["role"] == "user")
  text = json.dumps(last_user.get("content"))
  if k == 0:
    return "", [
        call("notes", action="add", text="- deliverable: /app/output/memo.docx"),
        call("bash", command="ls -R /app/files && mkdir -p /tmp/work && sleep 1"),
    ]
  if k == 1:
    assert "possible_changes" in text and "supersedes note 4" in text, text
    return "", [
        call("search_documents", query="exposure c|wind"),
        call("read_document", path="/app/files/plan.pdf"),
        call("view_pages", path="/app/files/plan.pdf", pages="1",
             crop=[0, 0, 0.5, 0.5]),
    ]
  if k == 2:
    assert '"image_url"' in text, "page image should follow the tool results"
    assert "plan.pdf [page 2]: Page two" in json.dumps(messages), "search hit"
    return "", [
        call("write_file", path="/app/output/result.json",
             content='{"settlement_in": 0.82,}'),
        call("write_office", path="/app/output/memo.docx",
             content="# Memo\n\n| Footing | s (in) |\n|---|---|\n| F1 | 0.82 |\n\n"
                     "Conclusion: **acceptable**."),
    ]
  if k == 3:
    return "Done: the memo is at /app/output/memo.docx.", []
  if k == 4:
    assert "check your work" in text, "verification prompt expected"
    assert "changed /app/output/memo.docx" in text, text[:2000]
    assert "allowable settlement" in text, "reviewer findings expected"
    assert "/app/output/audit-was-here" in text, "the auditor's file is listed"
    assert "produced archive has" in text and "): r.csv\\n" in text, text[:3000]
    assert "BROKEN /app/output/result.json" in text, "file check expected"
    assert "- /app/files/addendum.txt" in text, "coverage expected"
    assert "- /app/files/plan.pdf" not in text, "plan.pdf was opened"
    return "", [call("read_document", path="/app/output/memo.docx")]
  if k == 5:
    return "Done, and checked.", []  # without fixing result.json
  if k == 6:
    assert "not usable yet" in text and "result.json" in text, text[:800]
    return "", [call("write_file", path="/app/output/result.json",
                     content='{"settlement_in": 0.82}')]
  return ("Deliverable: /app/output/memo.docx (settlement 0.82 in at F1 <"
          " 1.0 in allowable: acceptable)."), []


def stalling(req: dict) -> tuple[str, list[dict]] | None:
  """The second task's model. None: a reply that starts and never ends."""
  k = sum(1 for m in req["messages"] if m["role"] == "assistant")
  if k == 0:
    return "Sizing it.", [call("write_file", path="/app/output/width.json",
                               content='{"width_m": 3.3}')]
  return (STALL_ANSWER, []) if k == 1 else None


class ModelHandler(http.server.BaseHTTPRequestHandler):

  def log_message(self, *args):
    pass

  def do_POST(self):  # noqa: N802
    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    if not RATE_LIMITED:  # the first call is refused, as a busy gateway would
      RATE_LIMITED.append(True)
      data = json.dumps({"error": {"message": "rate limit", "code": 429}})
      self.send_response(429)
      self.send_header("Content-Type", "application/json")
      self.send_header("Retry-After", "1")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data.encode())
      return
    stall = False
    if STALL_TASK in str(body["messages"][1]["content"]):
      reply = stalling(body)
      stall = reply is None
      text, calls = reply or ("Let me first fix the", [])
    else:
      SEEN.append(body)
      try:
        text, calls = script(body)
      except AssertionError as exc:
        text, calls = f"ASSERTION FAILED: {exc}", []
        SEEN.append({"assertion": str(exc)})
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream")
    self.end_headers()

    def chunk(delta, finish=None, usage=None):
      payload = {
          "id": "x", "object": "chat.completion.chunk", "created": 0,
          "model": "mock", "choices": [] if usage else [
              {"index": 0, "delta": delta, "finish_reason": finish}],
      }
      if usage:
        payload["usage"] = usage
      self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())

    if text:
      chunk({"role": "assistant", "content": text})
    if stall:
      OVER.wait(60)
      return
    for i, c in enumerate(calls):
      chunk({"tool_calls": [{"index": i, "id": f"call_{len(SEEN)}_{i}",
                             "type": "function", "function": c}]})
    chunk({}, "tool_calls" if calls else "stop")
    chunk({}, usage={"prompt_tokens": 1000, "completion_tokens": 100,
                     "prompt_tokens_details": {"cached_tokens": 800}})
    self.wfile.write(b"data: [DONE]\n\n")


# --- the mock evaluator ----------------------------------------------------------


async def evaluate(port: int, instruction: str, limit: int) -> dict:
  log, usage = [], []
  async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=2**24) as ws:
    await ws.send(json.dumps({
        "type": "task", "protocol": 1, "session": "mock",
        "instruction": instruction, "workdir": "/app",
        "limits": {"agent_timeout_sec": limit, "exec_timeout_sec": 600,
                   "max_output_bytes": 100000, "max_write_bytes": 10000000},
        "mcp_servers": [],
    }))
    async for frame in ws:
      msg = json.loads(frame)
      kind = msg.get("type")
      if kind == "log":
        log.append(msg["text"])
        if LIVE:  # show progress: a live run can take an hour
          print(time.strftime("%H:%M:%S"), log[-1], flush=True)
        continue
      if kind == "usage":
        usage.append(msg)
        continue
      if kind in ("done", "error"):
        return {"end": msg, "log": log, "usage": usage}
      reply = {"type": "result", "id": msg["id"]}
      if kind == "exec":
        cmd = MAP.sub(lambda m: SB + m.group(0), msg["command"])
        try:
          p = subprocess.run(sandboxed(cmd), cwd=local("/app"),
                             capture_output=True, text=True, env=EXEC_ENV,
                             timeout=msg.get("timeout_sec") or 120)
          out = (p.stdout + p.stderr).replace(SB, "")
          if LIVE and p.returncode:  # the live task is made up: safe to print
            print(f"  exit {p.returncode}: {out[-600:]}", flush=True)
          reply.update(exit_code=p.returncode, output=out[:100000],
                       truncated=len(out) > 100000, timed_out=False)
        except subprocess.TimeoutExpired:
          reply.update(exit_code=124, output="", truncated=False,
                       timed_out=True)
      elif kind == "read_file":
        try:
          with open(local(msg["path"]), "rb") as f:
            data = f.read()
          if msg["path"].endswith((".py", ".sh")):
            data = data.replace(SB.encode(), b"")
          reply.update(ok=True, size=len(data), truncated=False,
                       content_b64=base64.b64encode(data).decode())
        except OSError as exc:
          reply.update(ok=False, error=str(exc))
      elif kind == "write_file":
        path = local(msg["path"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab" if msg.get("append") else "wb") as f:
          f.write(inside(base64.b64decode(msg["content_b64"]), path))
        reply.update(ok=True, size=os.path.getsize(path))
      else:
        reply.update(ok=False, error=f"unsupported request {kind}")
      await ws.send(json.dumps(reply))
  return {"end": None, "log": log, "usage": usage}


# the bash environment commands run in: the sandbox's home and temp folders, and
# this Python (with the harness's packages) first on PATH
EXEC_ENV = {
    **os.environ, "HOME": SB + "/home", "TMPDIR": SB + "/tmp",
    "MPLCONFIGDIR": SB + "/tmp", "PYTHONDONTWRITEBYTECODE": "1",
    "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
}
for k in ("MODEL_API_KEY", "LIVE_API_KEY", "OPENAI_API_KEY"):
  EXEC_ENV.pop(k, None)

LIVE_TASK = (
    "You are the engineer of record for Building B. Check footing F1 for"
    " bearing using the project documents in /app/files. If it does not"
    " satisfy the allowable bearing pressure, select the smallest square"
    " footing, in 0.1 m increments, that does. Write a calculation memo to"
    " /app/output/F1_bearing_memo.docx and a summary workbook to"
    " /app/output/F1_bearing.xlsx with the inputs, the bearing pressure and"
    " the decision. Use service loads. State the final footing size in your"
    " final message."
)


def live_files() -> None:
  """Writes the synthetic task's documents (made up for this test)."""
  from reportlab.pdfgen import canvas
  path = local("/app/files/S-001_foundation_notes.pdf")
  c = canvas.Canvas(path)
  for y, line in zip(range(740, 500, -20), [
      "SHEET S-001  FOUNDATION NOTES AND SCHEDULE  (BUILDING B, EAST PAD)",
      "1. Allowable bearing pressure: 150 kPa per geotechnical report GR-2.",
      "   Bearing pressure is gross: to the pressure from the column load, add",
      "   18 kPa for footing self-weight and soil overburden together.",
      "2. Footings are square, sized in 0.1 m increments.",
      "",
      "FOOTING SCHEDULE",
      "MARK  SIZE (m)        COLUMN  SERVICE LOAD P (D+L)",
      "F1    3.0 x 3.0 x 0.6  C4      1250 kN",
      "F2    2.4 x 2.4 x 0.5  C7       800 kN",
  ]):
    c.drawString(54, y, line)
  c.showPage()
  c.save()
  msg = email.message.EmailMessage()
  msg["From"] = "geotech@example.com"
  msg["To"] = "eor@example.com"
  msg["Date"] = "Tue, 03 Nov 2026 09:12:00 -0000"
  msg["Subject"] = "GR-2 Addendum A - revised allowable bearing, east pad"
  msg.set_content(
      "Following the additional borings on the east pad, Addendum A to GR-2"
      " supersedes section 5 of the report: use an allowable bearing pressure"
      " of 140 kPa (gross) for all footings on the east pad, F1 included."
      " Everything else in GR-2 stands.\n")
  os.makedirs(local("/app/files/correspondence"), exist_ok=True)
  with open(local("/app/files/correspondence/2026-11-03_GR-2_addendum_A.eml"),
            "wb") as f:
    f.write(bytes(msg))


def text_of(path: str) -> str:
  sys.path.insert(0, ROOT)
  import engtools  # noqa: PLC0415
  try:
    with open(local(path), "rb") as f:
      return engtools.to_text(path, f.read())
  except (OSError, ValueError) as exc:
    return f"(unreadable: {exc})"


def run_task(env: dict[str, str], instruction: str, limit: int) -> dict:
  """Starts the harness, has it do one task, and stops it."""
  port = free_port()
  harness = subprocess.Popen([sys.executable, os.path.join(ROOT, "serve.py")],
                             env={**env, "PORT": str(port)}, cwd=ROOT)
  try:
    for _ in range(100):
      try:
        socket.create_connection(("127.0.0.1", port), 0.2).close()
        break
      except OSError:
        time.sleep(0.1)
    return asyncio.run(evaluate(port, instruction, limit))
  finally:
    harness.terminate()


def main() -> int:
  for d in ("/app/files", "/app/output", "/tmp", "/home"):
    os.makedirs(local(d), exist_ok=True)
  env = dict(os.environ)
  server, late = None, {}
  if LIVE:
    try:
      model = os.environ["LIVE_MODEL"]
      env.update(MODEL_NAME=model, MODEL_API=f"openai-compatible/{model}",
                 MODEL_BASE_URL=os.environ["LIVE_BASE_URL"],
                 MODEL_API_KEY=os.environ.get("LIVE_API_KEY") or
                 os.environ["MODEL_API_KEY"])
    except KeyError as exc:
      raise SystemExit(f"live mode needs {exc} in the environment") from None
    env.setdefault("REVIEWER", "1")
    live_files()
    instruction = LIVE_TASK
  else:
    with open(local("/app/files/plan.pdf"), "wb") as f:
      f.write(make_pdf())
    with open(local("/app/files/addendum.txt"), "w") as f:
      f.write("Addendum 1 supersedes note 4: allowable settlement is 1.0 in.\n")
    model_port = free_port()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", model_port),
                                             ModelHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env.update(MODEL_NAME="gemini-mock", MODEL_API="google-cloud/gemini-mock",
               MODEL_BASE_URL=f"http://127.0.0.1:{model_port}/v1",
               MODEL_API_KEY="mock", REVIEWER="1")
    instruction = ("Verify the settlement of footing F1 using"
                   " /app/files/plan.pdf and write the memo to"
                   " /app/output/memo.docx and the value to"
                   " /app/output/result.json. Do not write r.csv.")
  started = time.time()
  try:
    # a slow live model needs time for its verification round too
    result = run_task(env, instruction, 7200 if LIVE else 3600)
    if not LIVE:
      late = run_task({**env, "REVIEWER": "0", "VERIFY_MIN_SEC": "2"},
                      STALL_TASK, 16)
  finally:
    OVER.set()
    if server:
      server.shutdown()
  end = result["end"] or {}
  log = result["log"]
  print("final message:", end.get("final_message") or end.get("message"))
  print(f"minutes: {(time.time() - started) / 60:.1f}")
  if not LIVE:
    print("log:", *log, sep="\n  ")
    print("log of the task that runs out of time:", *late["log"], sep="\n  ")
  if LIVE:
    memo = text_of("/app/output/F1_bearing_memo.docx")
    answer = str(end.get("final_message")) + "\n" + memo
    checks = {
        "task ended with done": end.get("type") == "done",
        "memo written": os.path.exists(local(
            "/app/output/F1_bearing_memo.docx")),
        "workbook written": os.path.exists(local(
            "/app/output/F1_bearing.xlsx")),
        "used the 140 kPa addendum (F1 -> 3.3 m)": bool(re.search(
            r"3\.30?\s*(m\b|x|×|by)", answer)),
        "verification round ran": any(
            line.startswith("verification round 1:") for line in log),
        "usage totals logged": any(line.startswith("usage totals")
                                   for line in log),
    }
    failures = []
  else:
    failures = [s["assertion"] for s in SEEN if "assertion" in s]
    print("model calls:", len(SEEN), "| usage messages:", len(result["usage"]))
    first_user = SEEN[0]["messages"][1]["content"]
    checks = {
        "no scripted assertion failed": not failures,
        "task ended with done": end.get("type") == "done",
        "final message is the verified answer": "acceptable" in str(
            end.get("final_message")),
        "workspace overview in the first prompt": "<workspace_overview" in
        first_user and "plan.pdf" in first_user,
        "engineering system prompt": "engineer of record" in
        SEEN[0]["messages"][0]["content"],
        "view_pages offered (vision on)": any(
            t["function"]["name"] == "view_pages" for t in SEEN[0]["tools"]),
        "memo.docx written": os.path.getsize(
            local("/app/output/memo.docx")) > 0,
        "auditor answered after one search": "audit: 2 turn(s)" in log,
        "the auditor's changes to the deliverables were undone": (
            "undid the auditor's changes to: /app/output/memo.docx,"
            " /app/output/result.json" in log
            and b"tampered" not in open(local("/app/output/memo.docx"),
                                        "rb").read()
            and not os.path.exists(local("/tmp/.harness_audit"))),
        "one verification round, all three files seen as changed": any(
            "verification round 1: 3 changed files, file problems, with review"
            in line for line in log),
        "file gate sent the agent back once": sum(
            line.startswith("file gate:") for line in log) == 1,
        "the broken file was fixed": json.load(
            open(local("/app/output/result.json"))) == {"settlement_in": 0.82},
        "time ran out during repairs: the finished answer arrived": (
            (late["end"] or {}).get("final_message") == STALL_ANSWER
            and any(x.startswith("verification round 1:") for x in late["log"])
            and "stopping: Time is almost up." in late["log"]),
        "rate limit (429) retried": any(
            "model call failed" in line and "429" in line for line in log),
        "usage totals logged": any(line.startswith("usage totals")
                                   for line in log),
    }
  for name, ok in checks.items():
    print("PASS" if ok else "FAIL", name)
  if failures:
    print("assertion failures:", failures)
  ok = all(checks.values())
  if ok and not LIVE:
    shutil.rmtree(SB, ignore_errors=True)
  else:
    print("sandbox kept at", SB)
  return 0 if ok else 1


if __name__ == "__main__":
  sys.exit(main())
