"""Tests the relay to hosted open models (ci/hosted.py) against a made-up service.

Run: python tests/test_hosted.py
"""

import http.server
import json
import os
import re
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "ci")]
os.environ |= {"BASETEN_API_KEY": "theirs", "MODEL_API_KEY": "ours", "MODEL_NAME": "mock"}

import harness  # noqa: E402
import hosted  # noqa: E402
import openai  # noqa: E402

FAILED = []
SEEN = []  # (headers, body) of every call that reached the service
PLAN = []  # what the service does with the next calls; then it answers
LIMITS = {"limit": 6_000_000, "remaining": 6_000_000}
USAGE = {"prompt_tokens": 2000, "completion_tokens": 100,
         "prompt_tokens_details": {"cached_tokens": 1500}}


def check(name: str, ok: bool, detail: object = "") -> None:
  print("PASS" if ok else "FAIL", name, "" if ok else detail)
  if not ok:
    FAILED.append(name)


class Service(http.server.BaseHTTPRequestHandler):
  """Answers like the service: a limit in every header, a count at the end."""

  protocol_version = "HTTP/1.1"

  def do_POST(self) -> None:  # noqa: N802
    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    SEEN.append((dict(self.headers), body))
    act = PLAN.pop(0) if PLAN else {}
    LIMITS.update(act.get("limits", {}))
    status = act.get("status", 200)
    if status != 200:
      self.answer(status, "application/json", b'{"error": {"message": "busy"}}',
                  {"Retry-After": "0"} if status == 429 else {})
      return
    if not body.get("stream"):
      self.answer(200, "application/json", json.dumps({
          "id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
          "choices": [{"index": 0, "finish_reason": "stop",
                       "message": {"role": "assistant", "content": "Judged."}}],
          "usage": USAGE}).encode(), {})
      return
    chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": body["model"]}
    events = [{**chunk, "choices": [{"index": 0, "delta": {"content": f"word{n} "},
                                     "finish_reason": None}]} for n in range(50)]
    if not act.get("cut"):
      events += [{**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                 {**chunk, "choices": [], "usage": USAGE}]
    text = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    self.answer(200, "text/event-stream",
                (text + ("" if act.get("cut") else "data: [DONE]\n\n")).encode(), {})

  def answer(self, status: int, kind: str, data: bytes, more: dict) -> None:
    self.send_response(status)
    for name, value in {"Content-Type": kind, "Content-Length": len(data), **more, **{
        f"x-ratelimit-{k}-tokens": v for k, v in LIMITS.items()}}.items():
      self.send_header(name, str(value))
    self.end_headers()
    self.wfile.write(data)

  def log_message(self, *args: object) -> None:
    pass


def serve(handler: type) -> int:
  server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
  threading.Thread(target=server.serve_forever, daemon=True).start()
  return server.server_address[1]


def ask(client: openai.OpenAI, messages: list[dict], model: str = "glm-5.4", **more) -> str:
  text, finish = "", None
  for chunk in client.chat.completions.create(
      model=model, messages=messages, stream=True,
      stream_options={"include_usage": True}, **more):
    for choice in chunk.choices:
      text += choice.delta.content or ""
      finish = choice.finish_reason or finish
  return text if finish else f"cut off after {text}"


def refused(action) -> openai.APIStatusError | None:
  try:
    action()
  except openai.APIStatusError as exc:
    return exc
  return None


def main() -> None:
  hosted.BASE = f"http://127.0.0.1:{serve(Service)}/v1"
  sleep = time.sleep
  hosted.time.sleep = lambda seconds: sleep(min(seconds, 0.05))
  relay = f"http://127.0.0.1:{serve(hosted.Relay)}/v1"
  client = openai.OpenAI(base_url=relay, api_key="ours", max_retries=0)
  whole = "".join(f"word{n} " for n in range(50))
  start = [{"role": "system", "content": "You are an engineer. " * 100},
           {"role": "user", "content": "Size the beam."}]

  check("an answer comes through", ask(client, start) == whole)
  headers, body = SEEN[-1]
  check("with the service's key and name", (headers["Authorization"], body["model"])
        == ("Bearer theirs", "zai-org/GLM-5.4"), SEEN[-1])
  check("the model is told to think", body["reasoning_effort"] == "high", body)
  spent = hosted.Relay.costs.spent
  cost = (500 * 1.40 + 1500 * 0.18 + 100 * 4.40) / 1e6
  check("the cost is counted", abs(spent["work"] - cost) < 1e-9, spent)
  check("tokens per letter are learned", abs(
      hosted.Relay.allowances["glm-5.4"].per_char - 2000 / len(json.dumps(body))) < 1e-9)

  more = [*start, {"role": "assistant", "content": "W310"}, {"role": "user", "content": "Go on."}]
  ask(client, more, reasoning_effort="low")
  check("a caller may ask for less thinking", SEEN[-1][1]["reasoning_effort"] == "low")
  ask(client, [start[0], {"role": "user", "content": "Check the beam."}])
  ids = [h["x-session-affinity"] for h, _ in SEEN]
  check("one id for each conversation", ids[0] == ids[1] != ids[2]
        and re.fullmatch(r"[0-9a-f-]{36}", ids[0]) is not None, ids)

  PLAN[:] = [{"status": 429, "limits": {"limit": 120_000, "remaining": 0}},
             {"limits": {"remaining": 100_000}}]
  began, calls = time.monotonic(), len(SEEN)
  text, took = ask(client, start), time.monotonic() - began
  check("a used-up minute is waited for", text == whole and len(SEEN) == calls + 2
        and 0.7 < took < 3, (text, took))  # 2,000 tokens at 2,000 a second
  PLAN[:] = [{"status": 529}, {"status": 500}]
  check("so is a busy service", ask(client, start) == whole and not PLAN)

  PLAN[:] = [{"status": 429, "limits": {"limit": 1000, "remaining": 1000}}] * 9
  error = refused(lambda: ask(client, start))
  said = str(error)
  check("a prompt longer than a minute's tokens counts as too long",
        error is not None and error.status_code == 400
        and all(r.search(said) for r in (
            harness.CONTEXT_FULL, harness.WINDOW_RE, harness.PROMPT_RE)), said)
  PLAN[:] = [{"limits": {"limit": 6_000_000, "remaining": 6_000_000}}]
  picture = {"type": "image_url", "image_url": {
      "url": "data:image/png;base64," + "A" * 4_000_000}}
  seen = hosted.Relay.allowances["glm-5.4"].tokens(json.dumps([picture]))
  check("a picture is not counted by its letters", 2000 < seen < 4000, seen)
  check("and passes", ask(client, [{"role": "user", "content": [picture]}]) == whole)

  PLAN[:] = [{"cut": True}]
  try:
    text = ask(client, start)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    text = f"cut off: {type(exc).__name__}"
  check("an answer that broke off is seen as such", text.startswith("cut off"), text)
  check("and its cost is estimated", spent["work"] > 0.0028, spent)

  hosted.SPEND_LIMIT = 0.001
  error = refused(lambda: ask(client, start))
  check("no more work beyond the limit", error is not None and error.status_code == 402, error)
  judged = client.chat.completions.create(model="glm-5.4-judge", messages=start)
  check("but the judge may still answer", judged.choices[0].message.content == "Judged."
        and spent["judge"] == cost, spent)
  error = refused(lambda: ask(client, start, model="other"))
  check("another model is refused", error is not None and error.status_code == 404, error)
  stranger = openai.OpenAI(base_url=relay, api_key="wrong", max_retries=0)
  error = refused(lambda: ask(stranger, start))
  check("a wrong key too", error is not None and error.status_code == 401, error)
  names = {m.id for m in client.models.list()}
  check("the models are listed", names == set(hosted.MODELS), names)

  print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
  sys.exit(bool(FAILED))


if __name__ == "__main__":
  main()
