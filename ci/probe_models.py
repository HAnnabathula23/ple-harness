"""Asks hosted open models three small made-up questions: do they work here?

For each model: does it stream, call a tool, go on from the tool's result and
see a picture, and how fast does it write? The practice tasks (tests/run_practice.py)
need the first three. No competition data is sent, and only the answers' sizes
and times are printed.

  LIVE_BASE_URL=https://.../v1 LIVE_API_KEY=... python ci/probe_models.py <model>...
"""

import base64
import concurrent.futures
import io
import json
import os
import sys
import time

import openai
from PIL import Image

TOOL = {"type": "function", "function": {
    "name": "read_file", "description": "Reads a file of the project.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}
SYSTEM = "You are an engineer. Work with the tools; answer briefly."
ASK = ("What is the allowable bearing pressure? It stands in /app/notes.txt."
       " Then explain in about 300 words how you would size a square footing"
       " for a 1250 kN column load with it.")


def picture(kind: str, scale: int) -> str:
  image = Image.new("RGB", (320 * scale, 200 * scale), "white")
  image.paste((200, 30, 30), (40 * scale, 40 * scale, 160 * scale, 160 * scale))
  out = io.BytesIO()
  image.save(out, kind)
  data = base64.b64encode(out.getvalue()).decode()
  return f"data:image/{kind.lower()};base64,{data}"


def ask(client, model, messages, **extra):
  """One streamed call: (text, thinking, tool calls, usage, first, seconds)."""
  began, first = time.time(), None
  text, thought, calls, usage = "", "", {}, None
  for chunk in client.chat.completions.create(
      model=model, messages=messages, stream=True, max_tokens=6000,
      stream_options={"include_usage": True}, **extra):
    usage = chunk.usage or usage
    if not chunk.choices:
      continue
    delta = chunk.choices[0].delta
    more = delta.model_dump()
    first = first or time.time() - began
    text += delta.content or ""
    thought += more.get("reasoning_content") or more.get("reasoning") or ""
    for c in delta.tool_calls or []:
      entry = calls.setdefault(c.index, {"id": "", "name": "", "arguments": ""})
      entry["id"] = c.id or entry["id"]
      entry["name"] += c.function.name or ""
      entry["arguments"] += c.function.arguments or ""
  return text, thought, list(calls.values()), usage, first, time.time() - began


def probe(model: str) -> dict:
  client = openai.OpenAI(base_url=os.environ["LIVE_BASE_URL"], max_retries=2,
                         api_key=os.environ["LIVE_API_KEY"], timeout=300)
  out = {"model": model}
  messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ASK}]
  try:
    text, thought, calls, _, first, took = ask(client, model, messages, tools=[TOOL])
    out |= {"tool_call": bool(calls), "first_s": round(first or 0, 1),
            "arguments_ok": bool(calls) and "path" in json.loads(
                calls[0]["arguments"] or "{}")}
    if calls:
      messages += [
          {"role": "assistant", "content": text or None, "tool_calls": [
              {"id": c["id"], "type": "function", "function": {
                  "name": c["name"], "arguments": c["arguments"]}} for c in calls]},
          *({"role": "tool", "tool_call_id": c["id"],
             "content": "Allowable bearing pressure: 140 kPa (gross)."}
            for c in calls)]
      text, thought, _, usage, first, took = ask(client, model, messages, tools=[TOOL])
      tokens = usage.completion_tokens if usage else None
      out |= {"answers": "140" in text, "thinks": len(thought), "text": len(text),
              "tokens": tokens, "seconds": round(took, 1),
              "tokens_per_s": round(tokens / took, 1) if tokens else None}
  except Exception as exc:  # pylint: disable=broad-exception-caught
    out["error"] = f"{type(exc).__name__}: {exc}"[:220]
    return out
  for kind, scale in (("PNG", 1), ("PNG", 4), ("JPEG", 4)):
    try:
      text, *_ = ask(client, model, [{"role": "user", "content": [
          {"type": "text", "text": "What colour is the square? One word."},
          {"type": "image_url", "image_url": {"url": picture(kind, scale)}}]}])
      out["sees"] = f"{'red' in text.lower()} ({kind}, {320 * scale} pixels wide)"
      break
    except Exception as exc:  # pylint: disable=broad-exception-caught
      out["sees"] = f"{type(exc).__name__}: {exc}"[:200]
  return out


if __name__ == "__main__":
  with concurrent.futures.ThreadPoolExecutor(4) as pool:
    for line in pool.map(probe, sys.argv[1:]):
      print(json.dumps(line), flush=True)
