"""Tests how the agent keeps its conversation short and watches the clock.

A made-up model works through long tool results. The test counts the tokens an
endpoint with a prompt cache would have to read again after each trim: a trim
changes the start of the prompt, so everything behind the change is read anew.

  python tests/test_context.py
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys

os.environ.update(
    MODEL_NAME="mock", MODEL_API_KEY="none", COMPACT_AT_TOKENS="40000",
    COMPACT_TO="0.4", MAX_OUTPUT_TOKENS="8000", PROBE="0", SWEEP="0",
)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness  # noqa: E402

LIMIT = harness.COMPACT_AT_TOKENS
FAILED = []


def check(name: str, ok: bool, detail: object = "") -> None:
  print("PASS" if ok else "FAIL", name, detail if not ok else "")
  if not ok:
    FAILED.append(name)


class Session:
  """Stands in for the evaluator's session."""

  workdir, mcp_servers, final_message, limits = "/app", [], "", {}

  def __init__(self, instruction: str = "Write /app/output/a.json."):
    self.instruction, self.lines, self.left = instruction, [], None
    self.output = "MISSING /app/output/a.json\n@@CHANGED@@\n"

  def time_left(self):
    return self.left

  async def log(self, text):
    self.lines.append(text)

  async def usage(self, *args):
    pass

  async def exec(self, command, timeout=None):
    return {"output": self.output, "exit_code": 0}


def tokens(messages: list[dict], per_token: float) -> list[int]:
  """The prompt as an endpoint would see it: one number per few characters."""
  text = json.dumps(messages)
  step = max(1, int(per_token * 8))
  return [hash(text[i : i + step]) for i in range(0, len(text), step)]


class Server:
  """Counts what a prompt cache has to read again, call by call."""

  def __init__(self, per_token: float):
    self.per_token, self.last, self.fresh, self.asked = per_token, [], 0, []

  def read(self, messages: list[dict]) -> int:
    now = tokens(messages, self.per_token)
    same = 0
    for a, b in zip(self.last, now):
      if a != b:
        break
      same += 1
    self.last = now
    self.fresh += (len(now) - same) * 8
    return len(now) * 8


def agent(server: Server, notes: str | None = "Notes: F1 is 3.3 m wide."):
  """An agent whose model calls go to `server`; `notes` answers a notes call."""
  a = harness.Agent(Session())
  a.tools = []
  a.messages = [{"role": "system", "content": "s" * 8000},
                {"role": "user", "content": "t" * 8000}]

  async def stream(messages, tool_choice, reserve, head=None, tools=None,
                   brief=False):
    server.asked.append((tool_choice, messages))
    size = server.read(messages)
    reply = harness.Reply()
    reply.finish, reply.text = "stop", notes or ""
    reply.usage = harness.types.SimpleNamespace(
        prompt_tokens=size, completion_tokens=10, prompt_tokens_details=None)
    return reply

  a.stream = stream
  return a


async def turn(a, server: Server, result: str, thought: str = "ok") -> None:
  """One turn: the model reads the prompt and calls a tool, which answers."""
  reply = await a.stream(a.messages, "auto", 0)
  await a.record(reply)
  n = len(a.messages)
  a.messages += [
      {"role": "assistant", "content": thought, "tool_calls": [
          {"id": f"c{n}", "type": "function",
           "function": {"name": "bash", "arguments": "{}"}}]},
      {"role": "tool", "tool_call_id": f"c{n}", "content": result},
  ]
  a.prompt_tokens = a.prompt_size()
  if a.prompt_tokens > a.compact_at():
    await a.compact()


def valid(messages: list[dict]) -> bool:
  """Whether every tool result follows the turn that called the tool."""
  open_calls: set[str] = set()
  for m in messages:
    if m["role"] == "assistant":
      open_calls = {c["id"] for c in m.get("tool_calls") or []}
    elif m["role"] == "tool" and m["tool_call_id"] not in open_calls:
      return False
  return True


def text(rng: random.Random, size: int) -> str:
  return "".join(rng.choice("0123456789,.ABC ") for _ in range(size))


async def long_run() -> None:
  """120 turns of mixed results, in dense text: 2.5 characters per token."""
  rng, server = random.Random(1), Server(2.5)
  a = agent(server)
  added, peak, after = 0, 0, []
  for _ in range(120):
    result = text(rng, rng.choice((300, 900, 2500, 6000, 14000)))
    trims = len(a.session.lines)
    await turn(a, server, result, "I read the table and go on. " * 8)
    added += len(json.dumps(a.messages[-2:])) / 2.5
    peak = max(peak, len(server.last) * 8)
    if len(a.session.lines) > trims:
      after.append(a.prompt_tokens)
      check("the newest result is never cut",
            a.messages[-1]["content"] == result)
  check("120 turns need few trims", 4 <= len(after) <= 16, a.session.lines)
  check("each trim leaves room for many more turns",
        max(after) <= LIMIT * harness.NOTES_ABOVE, after)
  check("the prompt stays near the threshold", peak < LIMIT * 1.25, peak)
  check("reading after trims costs less than the new text itself",
        server.fresh < 2 * added, (server.fresh, int(added)))
  check("every result still has its call", valid(a.messages))
  check("the scale is learned from the endpoint's count",
        1.4 < a.scale < 1.9, a.scale)


async def keeps_recent() -> None:
  rng, server = random.Random(2), Server(4)
  a = agent(server)
  results = [text(rng, 9000) for _ in range(30)]
  for r in results:
    before = len(a.session.lines)
    await turn(a, server, r)
    if len(a.session.lines) > before:
      break
  kept = [m["content"] for m in a.messages if m["role"] == "tool"]
  whole = [k for k in kept if not k.endswith(harness.CUT_NOTE)]
  check("a trim cuts the oldest results first",
        whole == kept[-len(whole):] and len(whole) >= 4, len(whole))
  check("a cut result says how to get it back",
        kept[0].endswith("run the tool again if needed ...]"))


async def takes_notes() -> None:
  """Long thoughts and short results: cutting results cannot make room."""
  rng, server = random.Random(3), Server(4)
  a = agent(server)
  for _ in range(200):
    seen = list(a.messages)
    await turn(a, server, text(rng, 500), text(rng, 3000))
    if a.session.lines:
      break
  choice, asked = server.asked[-1]
  check("notes are asked for without tools", choice == "none")
  check("on top of the last prompt, unchanged",
        asked[:-1] == seen and asked[-1]["content"] == harness.SUMMARY_PROMPT)
  check("they replace the older turns",
        a.messages[2]["content"].endswith("Notes: F1 is 3.3 m wide.")
        and len(a.messages) < 12, [m["role"] for m in a.messages])
  check("the task and the newest turns stay", a.messages[:2] == seen[:2]
        and a.messages[3]["role"] == "assistant" and valid(a.messages))
  check("and leave plenty of room", a.prompt_tokens < LIMIT * 0.4,
        a.prompt_tokens)


async def notes_fail() -> None:
  rng, server = random.Random(4), Server(4)
  a = agent(server, notes=None)
  for _ in range(60):
    await turn(a, server, text(rng, 1200), text(rng, 2600))
  calls = sum(choice == "none" for choice, _ in server.asked)
  check("failed notes are not asked for every turn", 1 <= calls <= 12, calls)
  check("the results are cut instead", any(
      m["content"].endswith(harness.CUT_NOTE)
      for m in a.messages if m["role"] == "tool"), a.session.lines[:3])


async def context_full() -> None:
  rng, server = random.Random(5), Server(4)
  a = agent(server)
  a.context_window = None
  for n in range(8):
    a.messages += [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"x{n}", "type": "function",
             "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": f"x{n}", "content": text(rng, 5000)}]
  last = a.messages[-1]["content"]
  check("a full context of unknown size: a trim helps",
        await a.compact(force=True))
  check("all results the model has read are cut", all(
      m["content"].endswith(harness.CUT_NOTE)
      for m in a.messages[:-1] if m["role"] == "tool"))
  check("the unread one is not", a.messages[-1]["content"] == last)
  # the endpoint names its window: a lower threshold, and a goal below that
  a = agent(server)
  for n in range(12):
    await turn(a, server, text(rng, 9000))
  a.measured(26_000)
  a.context_window = 24_000
  check("a full context of known size: a trim helps",
        await a.compact(force=True))
  check("down to the goal for that window",
        a.prompt_tokens <= a.compact_at() * harness.COMPACT_TO + 700,
        (a.prompt_tokens, a.compact_at()))


async def clock() -> None:
  a = agent(Server(4))
  s = a.session
  a.epoch, a.total_sec = 1, 1000.0
  a.drafted = True  # the draft stage has tests of its own
  s.left = 780.0
  check("no reminder early on", await a.pace() == "")
  s.left = 740.0
  said = await a.pace()
  check("a reminder after a quarter of the time",
        "26% of the time is gone" in said and "/app/output/a.json" in said,
        said)
  check("only once", await a.pace() == "")
  s.left, s.output = 390.0, "120 changed /app/output/a.json\n@@CHANGED@@\n"
  check("none when the file exists", await a.pace() == "")
  s.left, s.output = 190.0, (
      "MISSING /app/output/a.json\n@@CHANGED@@\n/app/scratch.py\n")
  check("a scratch file is not a deliverable",
        "not written yet" in await a.pace())
  s.left = 120.0
  check("the last call comes once", "nearly used up" in await a.pace()
        and await a.pace() == "")

  a = agent(Server(4))
  s = a.session
  a.outputs = harness.named_outputs(
      "One script at `output/solution.py` that writes `output/model.ifc`, and"
      " see docs/notes.md or /data/output/x.csv.")
  check("relative output files are found",
        a.outputs == ["output/solution.py", "output/model.ifc"], a.outputs)
  a.epoch, a.turns = 1, 40
  s.output = "(the task names no absolute paths)\n@@CHANGED@@\n"
  said = await a.pace()
  check("they are asked for by turn 40, without a time limit",
        "output/solution.py" in said and "of the time" not in said, said)
  s.output += "/app/output/solution.py\n"
  check("until one is written", await a.pace() == "")

  a = agent(Server(4))
  a.outputs, a.epoch, a.turns = [], 1, 40
  a.session.output = "(the task names no absolute paths)\n@@CHANGED@@\n"
  check("a task that names no file still gets a reminder",
        "No file in the project folders" in await a.pace())
  a.turns = 80
  a.mcp_used.add("mail")
  check("unless the agent works in the task's own apps", await a.pace() == "")


def investigating(notes: str | None, clock: float = 610.0):
  """An agent some turns into a task of 1000 s without a file; its server."""
  server = Server(4)
  a = agent(server, notes)
  a.epoch, a.total_sec, a.turns, a.session.left = 1, 1000.0, 9, clock
  for n in range(9):
    a.messages += [
        {"role": "assistant", "content": f"thought {n}", "tool_calls": [
            {"id": f"d{n}", "type": "function",
             "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": f"d{n}", "content": f"result {n}"}]
  a.time_checks = []
  return a, server


async def drafts() -> None:
  notes = "Notes: span 3.3 m, assume 1.5 kPa of snow."
  a, server = investigating(notes)
  s = a.session
  first_two = a.messages[:2]
  check("no draft stage before its time", await a.pace() == ""
        and len(a.messages) == 20)
  s.left = 590.0
  a.note("add", "- S-101 governs")
  said = await a.pace()
  check("without a file, notes replace the conversation at 40%",
        a.messages == first_two and "41% of the time is gone" in said
        and notes in said and "S-101 governs" in said
        and "/app/output/a.json" in said, said)
  choice, asked = server.asked[-1]
  check("the notes are asked for without tools, at the end of the old one",
        choice == "none" and len(asked) == 21
        and "The investigation ends here" in asked[-1]["content"], choice)
  check("the notes last beyond the next trim", a.recap == notes)
  said = []
  for a.turns in range(10, 19):
    said.append(await a.pace())
  check("the order is repeated every four turns",
        [bool(t) for t in said] == [False] * 3 + [True] + [False] * 3
        + [True, False] and said[3].startswith("[harness] 4 steps")
        and len(server.asked) == 1, said)
  s.output = ("120 changed /app/output/a.json\nMISSING /app/output/b.json\n"
              "@@CHANGED@@\n/app/output/a.json\n")
  said = await a.pace()
  check("a first file ends the stage, and the missing ones are named",
        "A first version exists" in said and "/app/output/b.json" in said, said)
  s.output = "MISSING /app/output/a.json\n@@CHANGED@@\n"
  a.turns = 22
  check("there is only one draft stage", await a.pace() == "")

  a, server = investigating(None)
  a.recap, a.session.left = "Older notes: beam B4.", 500.0
  said = await a.pace()
  check("without new notes, the old ones and the last steps are used",
        "Older notes: beam B4." in said and "thought 8" in said
        and "result 8" in said and len(a.messages) == 2, said)

  a, server = investigating(notes)
  a.session.left, a.session.output = 500.0, (
      "9 changed /app/output/a.json\n@@CHANGED@@\n")
  check("no draft stage when a file exists", await a.pace() == ""
        and len(a.messages) == 20 and not server.asked)
  a, server = investigating(notes)
  a.session.left, a.verified = 500.0, 1
  check("nor in the check round", await a.pace() == ""
        and len(a.messages) == 20)
  a, server = investigating(notes)
  a.outputs, a.session.left = [], 500.0
  a.session.output = "(the task names no absolute paths)\n@@CHANGED@@\n"
  a.mcp_used.add("mail")
  check("nor for work inside the task's apps", await a.pace() == ""
        and len(a.messages) == 20)

  a, server = investigating(notes, 900.0)
  a.totals["input"] = int(harness.TASK_TOKEN_CAP * 0.41)
  said = await a.pace()
  check("used tokens count like used time", "41% of the time" in said, said)

  a, server = investigating(notes, 120.0)
  check("the last call comes first", "nearly used up" in await a.pace())
  a.draft_turn, a.turns = 5, 9
  check("a file still missing then is still asked for",
        "4 steps after" in await a.pace())
  a.session.output = "9 changed /app/output/a.json\n@@CHANGED@@\n"
  check("and once it exists there is nothing to add", await a.pace() == ""
        and a.draft_turn is None)


async def steps_left() -> None:
  a = agent(Server(4))
  check("no time limit, no time text", a.time_text() == "")
  a.session.left, a.finish_margin = 3780.0, 180
  check("minutes only, until some steps are timed",
        a.time_text() == "63 minutes left", a.time_text())
  a.step_times = [200.0, 180.0, 4000.0, 210.0, 190.0]
  check("then the steps that fit, whatever one long step took",
        a.time_text() == "63 minutes left, about 18 more steps at this pace",
        a.time_text())
  a.step_times = [20.0, 21.0, 19.0]
  check("many steps are not counted", a.time_text() == "63 minutes left",
        a.time_text())
  a.step_times, a.session.left = [200.0] * 3, 100.0
  check("nor fewer than none",
        a.time_text() == "1 minutes left, about 0 more steps at this pace",
        a.time_text())


async def cad_hints() -> None:
  a = agent(Server(4))
  a.inventory = [(9, "/app/in/model.ifc"), (9, "/app/in/s-101.dxf"),
                 (9, "/app/in/s-102.dxf"), (9, "/app/in/spec.pdf")]
  a.session.output = "ok"
  said = [await a.run_tool("bash", {"command": c}) for c in (
      "ls", "pdftotext in/spec.pdf -", "python3 parse.py in/model.ifc",
      "python3 parse.py in/model.ifc", "python3 parse.py in/*.dxf",
      "python3 parse.py in/s-102.dxf")]
  check("the tables tool is named once per type of CAD file",
        ["read_document(" in t for t in said]
        == [False, False, True, False, True, False]
        and "'/app/in/model.ifc'" in said[2], said)

  async def tables(*_args):
    return "tables"

  a = agent(Server(4))
  a.inventory, a.to_text, a.fetch = [(9, "/app/m.ifc")], tables, tables
  await a.run_tool("read_document", {"path": "/app/m.ifc"})
  check("and not once it has been used", "read_document(" not in
        await a.run_tool("bash", {"command": "grep IFCBEAM /app/m.ifc"}))


async def images() -> None:
  a = agent(Server(4))
  sizes = []
  for n in range(16):
    a.pending_images = [f"data:image/png;base64,{n}", "data:image/png;base64,x"]
    a.attach_images()
    sizes.append(sum(
        harness.image_parts(m["content"]) for m in a.messages))
  check("page images go in one batch, not one by one",
        sizes == [2, 4, 6, 8, 10, 12, 4, 6, 8, 10, 12, 4, 6, 8, 10, 12], sizes)


async def refused_images() -> None:
  refusal = "Unable to process input image"

  def left(a) -> list[int]:
    return [harness.image_parts(m["content"]) for m in a.messages
            if isinstance(m["content"], list)]

  a = agent(Server(4))
  a.pending_images = ["data:image/png;base64,x"]
  a.attach_images()
  check("an endpoint that takes no images gets none from then on",
        a.drop_images("no such model revision") is False and left(a) == [1]
        and a.drop_images(refusal) and left(a) == [0] and a.vision_off)
  a = agent(Server(4))
  for _ in range(3):
    a.pending_images = ["data:image/png;base64,x"]
    a.attach_images()
  check("one bad image does not end the use of images",
        a.drop_images(refusal) and left(a) == [1, 1, 0] and not a.vision_off)
  a.drop_images(refusal)
  a.drop_images(refusal)
  a.attach_images()
  check("no image left, nothing to remedy",
        left(a) == [0, 0, 0] and a.drop_images(refusal) is False)


async def main() -> None:
  for part in (long_run, keeps_recent, takes_notes, notes_fail, context_full,
               clock, drafts, steps_left, cad_hints, images,
               refused_images):
    print(f"-- {part.__name__}")
    await part()


if __name__ == "__main__":
  asyncio.run(main())
  sys.exit(1 if FAILED else 0)
