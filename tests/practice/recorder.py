"""Stands between the harness and a model API: adds the key, records each call.

The harness talks to http://127.0.0.1:<port>/<run>/v1 and never sees the real
key. An actor can answer some of a run's calls in the model's place. Each call becomes one line in <folder of the run>/calls.jsonl: the messages
that are new since the run's previous call, the answer, the tokens and the time.
"""

from __future__ import annotations

import http.client
import http.server
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

IMAGE = re.compile(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]+")


def heard(lines: list[bytes]) -> dict[str, Any]:
  """Puts the pieces of a streamed answer together."""
  text, thought, calls, out = "", "", {}, {"usage": None, "finish": None}
  for line in lines:
    if not line.startswith(b"data: {"):
      continue
    try:
      piece = json.loads(line[6:])
    except ValueError:
      continue
    out["usage"] = piece.get("usage") or out["usage"]
    out["error"] = piece.get("error") or out.get("error")
    for choice in piece.get("choices") or []:
      delta = choice.get("delta") or {}
      out["finish"] = choice.get("finish_reason") or out["finish"]
      text += delta.get("content") or ""
      thought += delta.get("reasoning_content") or delta.get("reasoning") or ""
      for c in delta.get("tool_calls") or []:
        call = calls.setdefault(c.get("index", 0), {"name": "", "arguments": ""})
        call["name"] += (c.get("function") or {}).get("name") or ""
        call["arguments"] += (c.get("function") or {}).get("arguments") or ""
  return {**out, "text": text, "thinking": thought, "tool_calls": list(calls.values())}


def spoken(answer: dict[str, Any]) -> list[bytes]:
  """An actor's answer (text, tool_calls) in the form of a streamed one."""
  calls = [{"index": n, "id": f"call_{time.time_ns()}_{n}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}
           for n, (name, arguments) in enumerate(answer.get("tool_calls") or [])]
  delta = {"role": "assistant", "content": answer.get("text") or None,
           **({"tool_calls": calls} if calls else {})}
  form = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "actor"}
  pieces = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {},
                          "finish_reason": "tool_calls" if calls else "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 0, "completion_tokens": 0}}]
  return [b"data: " + json.dumps({**form, **p}).encode() + b"\n\n" for p in pieces] + [
      b"data: [DONE]\n\n"]


class Recorder:
  """The proxy. `folders` maps a run's name to the folder of its records.

  `actors` maps it to a function that gets each request and returns an answer, or
  None to let the model answer.
  """

  def __init__(self, base_url: str, key: str):
    self.base_url, self.key = base_url.rstrip("/"), key
    self.folders: dict[str, str] = {}
    self.actors: dict[str, Callable[[dict[str, Any]], dict[str, Any] | None]] = {}
    self.before: dict[tuple[str, str], list[str]] = {}
    self.lock = threading.Lock()

  def record(self, run: str, asked: dict[str, Any], entry: dict[str, Any]) -> None:
    messages = [IMAGE.sub("(image)", json.dumps(m)) for m in asked.get("messages") or []]
    with self.lock:
      # the auditor's conversation has another system prompt than the agent's
      talk = (run, messages[0] if messages else "")
      old, self.before[talk] = self.before.get(talk, []), messages
      same = next((n for n, (a, b) in enumerate(zip(old, messages)) if a != b),
                  min(len(old), len(messages)))
      entry = {"conversation": abs(hash(talk)) % 10000, "messages": len(messages),
               "from": same, "new": [json.loads(m) for m in messages[same:]], **entry}
      with open(os.path.join(self.folders[run], "calls.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")

  def ask(self, path: str, body: bytes) -> Any:
    """Opens the call; an error status is an answer like any other."""
    try:
      return urllib.request.urlopen(urllib.request.Request(
          f"{self.base_url}/{path}", body, {
              "Authorization": f"Bearer {self.key}", "Accept": "text/event-stream",
              "Content-Type": "application/json", "User-Agent": "ple-harness"}), timeout=900)
    except urllib.error.HTTPError as exc:
      return exc

  def serve(self) -> tuple[http.server.ThreadingHTTPServer, str]:
    recorder = self

    class Handler(http.server.BaseHTTPRequestHandler):

      def log_message(self, *args):
        pass

      def do_POST(self):  # noqa: N802
        _, run, _, path = self.path.split("/", 3)
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if run in recorder.actors:
          answer = recorder.actors[run](json.loads(body))
          if answer is not None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"".join(spoken(answer)))
            return
        began, first, lines, rest = time.time(), None, [], b""
        entry: dict[str, Any] = {"at": round(began, 1)}
        try:
          with recorder.ask(path, body) as answer:
            entry["status"] = answer.status
            self.send_response(answer.status)
            for name in ("Content-Type", "Retry-After"):
              if answer.headers.get(name):
                self.send_header(name, answer.headers[name])
            self.end_headers()
            while data := answer.read1(65536):
              first = first or time.time() - began
              self.wfile.write(data)
              self.wfile.flush()
              *whole, rest = (rest + data).split(b"\n")
              lines += whole
          lines.append(rest)
          entry |= heard(lines)
          if entry["status"] != 200:
            entry["body"] = b"\n".join(lines).decode("utf-8", "replace")[:3000]
        except (http.client.HTTPException, OSError) as exc:
          entry |= {**heard(lines), "cut": f"{type(exc).__name__}: {exc}"[:300]}
        entry |= {"first_s": round(first or 0, 1), "seconds": round(time.time() - began, 1)}
        recorder.record(run, json.loads(body), entry)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"
