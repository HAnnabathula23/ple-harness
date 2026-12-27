"""Tests the task's own applications: how they are called, listed and read.

A made-up MCP gateway answers in place of a task's: a wiki, a tracker, a mailbox
and a document store, with the usual shapes of arguments and answers.

Run: python tests/test_apps.py (or python -m pytest tests).
"""

import base64
import io
import json
import os
import sys

os.environ.setdefault("VISION", "1")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

import apps  # noqa: E402
import harness  # noqa: E402
import taskbridge  # noqa: E402
from PIL import Image  # noqa: E402
from test_safety import (  # noqa: E402
    Session, in_folder, read, reply, scripted, write)

URL = "http://127.0.0.1:8000/mcp/"
NUMBER, TEXT = {"type": "integer"}, {"type": "string"}


def tool(name: str, required=(), request: bool = False, **props) -> dict:
  schema = {"type": "object", "properties": props, "required": list(required)}
  if request:
    schema = {"type": "object", "properties": {"request": schema},
              "required": ["request"]}
  return {"name": name, "description": name, "inputSchema": schema}


TOOLS = [
    tool("wiki_mcp_list_pages", request=True, limit={**NUMBER, "maximum": 200},
         offset=NUMBER),
    tool("wiki_mcp_get_page", ["id"], True, id=NUMBER),
    tool("wiki_mcp_delete_page", ["id"], True, id=NUMBER),
    tool("wiki_mcp_list_comments", ["path"], True, path=TEXT),
    tool("tracker_mcp_list_work_packages", request=True, project_id=NUMBER,
         page_size={**NUMBER, "maximum": 2}, offset=NUMBER),
    tool("tracker_mcp_get_work_package", ["work_package_id"], True,
         work_package_id=NUMBER),
    tool("tracker_mcp_create_work_package", ["project_id", "subject"], True,
         project_id=NUMBER, subject=TEXT),
    tool("tracker_mcp_list_types", request=True),
    tool("tracker_mcp_list_relations", ["work_package_id"], True,
         work_package_id=NUMBER),
    tool("list_emails", limit={**NUMBER, "maximum": 100}, offset=NUMBER),
    tool("read_email", ["mail_id"], mail_id=TEXT),
    tool("send_email", ["to", "body"], to=TEXT, body=TEXT),
    tool("store_list_files", ["path"], path=TEXT),
    tool("store_broken_list_logs"),
    tool("snapshot_get_image"),
    tool("code_execution_code_exec", ["code"], code=TEXT),
]
WPS = [{"id": n, "subject": s, "status": {"id": 1, "name": "Open"}, "type": t}
       for n, s, t in ((7, "Energize feeder 12", "Milestone"),
                       (8, "Order relay", "Task"), (9, "Close RFI-4", "Task"))]
MAILS = [{"mail_id": f"<m{n}@x>", "from": "pm@x.example", "to": ["me@x.example"],
          "subject": f"Note {n}", "timestamp": "Tue, 6 Jan 2026"}
         for n in range(1, 4)]


def picture() -> str:
  out = io.BytesIO()
  Image.new("RGB", (40, 30), "white").save(out, "PNG")
  return base64.b64encode(out.getvalue()).decode()


class Gateway(Session):
  """A session whose task has one MCP server with TOOLS."""

  mcp_servers = [{"name": "apps", "url": URL}]

  def __init__(self, folder: str, **kwargs):
    super().__init__(folder, **kwargs)
    self.called: list[tuple[str, dict]] = []
    self.refuse = 0  # how many of the next requests find nothing listening
    self.session_id, self.connects, self.tools = "s1", 0, TOOLS
    self.answers: dict = {}  # tool: its answer, or an exception

  async def write_file(self, path, data, append=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = data.encode() if isinstance(data, str) else data
    with open(path, "ab" if append else "wb") as f:
      f.write(data)
    return os.path.getsize(path)

  async def http(self, url, method, headers, body, timeout_sec=0):
    assert url == URL and method == "POST"
    if self.refuse:
      self.refuse -= 1
      raise taskbridge.TaskError(
          "http: URLError: <urlopen error [Errno 111] Connection refused>")
    asked = json.loads(body)
    out = {"status": 200, "headers": {}, "body": b"", "truncated": False}
    if asked["method"] == "initialize":
      self.connects += 1
      out["headers"] = {"mcp-session-id": self.session_id}
      result = {"protocolVersion": "2025-06-18"}
    elif "id" not in asked:
      return out
    elif headers.get("Mcp-Session-Id") != self.session_id:
      return {**out, "status": 404, "body": b"Session not found"}
    elif asked["method"] == "tools/list":
      result = {"tools": self.tools}
    else:
      name, args = asked["params"]["name"], asked["params"]["arguments"]
      self.called.append((name, args))
      result = self.answers.get(name) or self.answer(name, args)
      if isinstance(result, Exception):
        raise result
    out["body"] = json.dumps(
        {"jsonrpc": "2.0", "id": asked["id"], "result": result}).encode()
    return out

  def answer(self, name: str, args: dict) -> dict:
    args = args.get("request", args)
    if name.endswith("list_pages"):
      data = {"success": True, "pages": [
          {"id": 40 + n, "title": f"Page {n}", "path": f"site/p{n}",
           "is_private": False} for n in range(1, 4)]}
    elif name.endswith("get_page"):
      data = {"success": True, "error": "", "page": {
          "id": args["id"], "title": f"Page {args['id'] - 40}",
          "content": f"# Rules\nThe limit of page {args['id']} is 480 A.\n"
                     + ("This supersedes the drawing.\n" * (args["id"] == 42))}}
    elif name.endswith("list_comments"):
      data = {"comments": [{"id": 1, "content": "<p>Use <b>400 A</b> &amp; not"
                            " 480 A</p>", "author_name": "Rae"}]
              if args["path"] == "site/p3" else []}
    elif name.endswith("list_work_packages"):
      first = 2 * (args.get("offset", 1) - 1)
      data = {"work_packages": WPS[first : first + args.get("page_size", 2)],
              "total": 3, "has_more": first == 0,
              "next_offset": 2 if first == 0 else 0}
    elif name.endswith("get_work_package"):
      data = {"work_package": {**WPS[args["work_package_id"] - 7],
                               "description": "Hold point: witness test.",
                               "percent": 40}}
    elif name.endswith("list_types"):
      data = {"types": [{"id": 1, "name": "Task"}, {"id": 2, "name": "Milestone"}]}
    elif name == "list_emails":
      data = {"mails": MAILS[args["offset"] if "offset" in args else 0 :]}
    elif name == "read_email":
      return {"content": [{"type": "text", "text": "Subject: Note\nHold the pour."}]}
    elif name == "store_list_files":
      data = {"files": [{"name": "spec.pdf", "path": "/spec.pdf"}]}
    elif name == "store_broken_list_logs":
      data = {"success": False, "error": "no logs", "logs": [{"id": 1}]}
    else:
      data = {"success": True, "id": 77}
    return {"content": [{"type": "text", "text": json.dumps(data)}]}


async def connected(session: Gateway) -> harness.Agent:
  agent = harness.Agent(session)
  assert await agent.connect_mcp()
  session.called.clear()
  return agent


def quick(test):
  """Runs a test without the pauses between tries."""
  async def run(d):
    async def no_wait(_seconds):
      pass
    kept, harness.asyncio.sleep = harness.asyncio.sleep, no_wait
    try:
      await test(d)
    finally:
      harness.asyncio.sleep = kept
  run.__name__ = test.__name__
  return in_folder(run)


@quick
async def test_applications_that_start_late(d):
  session = Gateway(d)
  session.refuse = 7
  agent = await connected(session)
  assert len(agent.mcp) == len(TOOLS)
  # one that never answers, and one without tools, end the wait
  clock, kept = [0.0], (harness.time.monotonic, harness.APPS_START_SEC)
  harness.time.monotonic = lambda: clock.__setitem__(0, clock[0] + 9) or clock[0]
  try:
    session = Gateway(d)
    session.refuse = 10**6
    agent = harness.Agent(session)
    assert await agent.connect_mcp() == "" and not agent.mcp
    assert any("unavailable" in line for line in session.logs)
    session = Gateway(d)
    session.tools, clock[0] = [], 0.0
    assert await harness.Agent(session).connect_mcp() == ""
    assert clock[0] < 200, clock
  finally:
    harness.time.monotonic, harness.APPS_START_SEC = kept


@quick
async def test_arguments_written_as_text(d):
  """A stray bracket must not lead to trial e-mails."""
  session = Gateway(d)
  agent = await connected(session)
  for tail in ("", "]", "}\n", '"'):
    said = await agent.run_tool("mcp_call", {
        "tool": "apps__send_email",
        "arguments": '{"to": "a@x", "body": "two\nlines"}' + tail})
    assert '"id": 77' in said, (tail, said)
  assert len(session.called) == 4
  for bad in ('{"to": "a@x", "body": "A" * 500}', '{"to": "a@x"}, "body": "b"',
              '["a@x"]'):
    said = await agent.run_tool("mcp_call", {
        "tool": "apps__send_email", "arguments": bad})
    assert said.startswith("error: nothing was done"), said
  assert len(session.called) == 4
  call = {"arguments": '{"tool": "x"}]'}
  assert harness.parse_arguments(call) == {"tool": "x"}
  assert call["arguments"] == '{"tool": "x"}'
  call = {"arguments": '{"tool": NaN}'}
  assert harness.parse_arguments(call).startswith("error")


@quick
async def test_restarted_application(d):
  session = Gateway(d)
  agent = await connected(session)
  # it came back under a new session: the call is made once, in that one
  session.session_id = "s2"
  said = await agent.run_tool("mcp_call", {
      "tool": "apps__send_email", "arguments": {"to": "a@x", "body": "hi"}})
  assert '"id": 77' in said and len(session.called) == 1, said
  session.refuse = 3
  said = await agent.run_tool("apps__send_email", {"to": "a@x", "body": "hi"})
  assert '"id": 77' in said and len(session.called) == 2, said
  # it may have been done before the answer was lost: not called again
  session.answers["send_email"] = taskbridge.TaskError("http: timed out after 9 s")
  said = await agent.run_tool("apps__send_email", {"to": "a@x", "body": "hi"})
  assert said.startswith("error: http: timed out") and len(session.called) == 3
  # a server that forgets every session at once is not asked forever
  session.answers.clear()
  session.connects, session.session_id = 0, "s3"

  async def forget(*args, **kwargs):
    reply_ = await Gateway.http(session, *args, **kwargs)
    session.session_id += "x"
    return reply_

  session.http = forget
  said = await agent.run_tool("apps__send_email", {"to": "a@x", "body": "hi"})
  assert "Session not found" in said and session.connects == 2, said


@in_folder
async def test_names_and_answers(d):
  session = Gateway(d)
  agent = await connected(session)
  kept, harness.APP_RESULTS = harness.APP_RESULTS, f"{d}/results"
  try:
    said = await agent.run_tool("mcp_call", {
        "tool": "wiki_mcp_get_page", "arguments": '{"request": {"id": 41}}'})
    assert "480 A" in said, said
    said = await agent.run_tool("mcp_call", {"tool": "wiki_mcp_get_pages"})
    assert "similar names" in said and "wiki_mcp_get_page" in said, said
    # images follow as pictures, other files and long texts are kept
    session.answers["snapshot_get_image"] = {"content": [
        {"type": "image", "data": picture(), "mimeType": "image/png"},
        {"type": "resource", "resource": {
            "uri": "x", "mimeType": "application/pdf",
            "blob": base64.b64encode(b"%PDF-1").decode()}},
        {"type": "resource", "resource": {"uri": "y", "text": "plain words"}}]}
    said = await agent.run_tool("apps__snapshot_get_image", {})
    assert "1 image(s) follow" in said and "plain words" in said, said
    assert len(agent.pending_images) == 1
    assert read(f"{d}/results/001_snapshot_get_image.pdf") == "%PDF-1"
    # those the auditor asks for are its own
    own = []
    await agent.run_tool("apps__snapshot_get_image", {}, audit=True, images=own)
    assert len(own) == 1 and len(agent.pending_images) == 1
    agent.vision_off = True
    said = await agent.run_tool("apps__snapshot_get_image", {})
    assert "1 image(s) not shown" in said and len(agent.pending_images) == 1
    long = "line\n" * 20_000 + "the end"
    session.answers["read_email"] = {"content": [{"type": "text", "text": long}]}
    said = await agent.run_tool("apps__read_email", {"mail_id": "<m1@x>"})
    assert len(said) <= harness.TOOL_RESULT_CHARS and said.endswith("the end")
    assert read(f"{d}/results/004_read_email.txt") == long, said[:200]
  finally:
    harness.APP_RESULTS = kept


@in_folder
async def test_survey(d):
  session = Gateway(d, instruction="Say which limit governs.")
  session.answers["send_email"] = {"content": [{"type": "text", "text": "sent"}]}
  agent = harness.Agent(session)
  kept, harness.APP_RECORDS = harness.APP_RECORDS, f"{d}/records"
  sent = scripted(agent, [
      reply("", ("search_documents", {"query": "480 A|400 A|pour|witness"})),
      reply("", ("mcp_call", {"tool": "apps__send_email", "arguments": {
          "to": "pm@x", "body": "400 A"}})),
      reply("400 A governs."), reply("400 A governs."), reply("400 A governs.")])
  agent.verified, rounds = 0, harness.VERIFY_ROUNDS
  harness.VERIFY_ROUNDS, harness.REVIEWER = 1, False
  os.makedirs(f"{d}/in")
  with open(f"{d}/in/spec.pdf", "w", encoding="utf-8") as f:
    f.write("x")
  try:
    assert await agent.run() == "400 A governs."
  finally:
    harness.APP_RECORDS, harness.VERIFY_ROUNDS = kept, rounds
  first = sent[0][1]["content"]
  assert "<task_applications" in first, first
  lines = first.splitlines()
  assert f"apps__wiki_mcp_list_pages: 3 records, as text in {d}/records/" in first
  # with the start of each text, which the list itself did not have
  assert "n | id | title | path | text" in lines, first
  assert "3 | 43 | Page 3 | site/p3 | # Rules The limit of page 43 is 480 A." in lines
  # both pages of the tracker's list, with what is the same in all of them
  assert "n | id | subject | type | text (all: status Open)" in lines, first
  assert "3 | 9 | Close RFI-4 | Task | Hold point: witness test." in lines
  assert "1 | <m1@x> | Note 1 | Subject: Note Hold the pour." in " ".join(
      line.replace(" | pm@x.example | me@x.example", "") for line in lines), first
  assert "apps__tracker_mcp_list_types: 2 records: Task, Milestone" in lines
  assert "store_list_files: 1 records, files that the project folders" in first
  # what people wrote about a page stands in front, with the page's title
  told = lines.index("Page 3 | Rae | Use 400 A & not 480 A")
  assert lines[told - 2].startswith("apps__wiki_mcp_list_comments: 1 records")
  assert lines[told - 1] == "on | by | text"
  assert told < lines.index("n | id | title | path | text")
  assert "logs" not in first.split("<task_applications")[1]
  # only tools that list or read were called before the agent's own calls
  names = [n for n, _ in session.called]
  assert names[-1] == "send_email" and names.count("send_email") == 1
  assert not any(apps.changes({"name": n}) for n in names[:-1]), names
  assert "tracker_mcp_list_relations" not in names
  # the full records are files, and one search covers them
  page = read(f"{d}/records/wiki_mcp_list_pages/3.txt")
  assert "The limit of page 43 is 480 A." in page
  notes = read(f"{d}/records/wiki_mcp_list_comments/1.txt")
  assert notes == "Page 3 | Rae | Use 400 A & not 480 A\n", notes
  found = sent[1][-1]["content"]
  for text in ("Use 400 A & not", "Hold the pour.", "Hold point: witness"):
    assert text in found, (text, found)
  assert "This supersedes the drawing." in first.split("<possible_changes")[1]
  # the check round shows the calls that changed something, and only those
  check = sent[3][-1]["content"]
  assert '- send_email {"to": "pm@x", "body": "400 A"} -> sent' in check, check


@in_folder
async def test_survey_of_a_mailbox(d):
  mails = {"INBOX": [(1, "Kick-off")], "Sent": [(2, "Re: loads")], "Archive/2026": [(3, "Crane day moved")]}

  async def survey(required, by_id=False):
    session = Gateway(d)
    argument = "folder_id" if by_id else "folder"
    session.tools = [
        tool("mail_list_messages", required, **{argument: TEXT}, limit=NUMBER),
        tool("mail_get_message", ["message_id"], message_id=NUMBER),
        tool("mail_delete_folders"), tool("mail_list_folders"), tool("files_list_folders")]

    def answer(name, args):
      folders = [{"id": f"f{n}", "name": k} for n, k in enumerate(mails)]
      if name == "mail_list_folders":
        data = {"folders": folders if by_id else [*mails]}
      elif name == "files_list_folders":
        data = {"folders": []}
      elif name == "mail_get_message":
        data = {"message": {"id": args["message_id"], "body": f"The crane comes on day {args['message_id']}."}}
      else:
        asked = args.get(argument, None if required else "INBOX")
        if by_id:
          asked = next((f["name"] for f in folders if f["id"] == asked), asked)
        if asked not in mails:
          return {"isError": True, "content": [{"type": "text", "text": "no such folder"}]}
        data = {"messages": [{"id": n, "subject": s} for n, s in mails[asked]]}
      return {"content": [{"type": "text", "text": json.dumps(data)}]}

    session.answer = answer
    agent = await connected(session)
    said = await agent.survey_apps()
    return said, [n for n, _ in session.called], agent

  # a list that shows the inbox unless it is told otherwise: every folder is read
  for required, by_id in (((), False), ((), True), (["folder"], False), (["folder_id"], True)):
    said, called, agent = await survey(required, by_id)
    lines = said.splitlines()
    assert "apps__mail_list_messages: 3 records" in said, said
    for row in ("1 | 1 | Kick-off | INBOX | The crane comes on day 1.",
                "2 | 2 | Re: loads | Sent | The crane comes on day 2.",
                "3 | 3 | Crane day moved | Archive/2026 | The crane comes on day 3."):
      assert row in lines, (row, said)
    assert "mail_delete_folders" not in called
    assert agent.app_readers() == [
        "apps__mail_list_messages", "apps__mail_get_message", "apps__mail_list_folders"]


@in_folder
async def test_survey_of_a_database(d):
  session = Gateway(d)
  session.tools = [tool("mysql_execute_sql", ["command"], command=TEXT)]
  table = "TABLE_NAME\tCOLUMN_NAME\n" + "-" * 80 + "\n" + "\n".join(
      ("meters\tid", "meters\tserial", "outages\tid", "outages\tday"))
  session.answers["mysql_execute_sql"] = {"content": [{"type": "text", "text": table}]}
  agent = await connected(session)
  said = await agent.survey_apps()
  assert said == ("apps__mysql_execute_sql: a database with 2 tables and their columns\n"
                  "meters: id, serial\noutages: id, day"), said
  (_, asked), = session.called
  assert asked["command"].startswith("SELECT table_name, column_name FROM information_schema")
  # what the agent changes there is a call that the check round gets to see
  for statement in ("SELECT day FROM outages", "INSERT INTO outages VALUES (3, '2026-05-21')"):
    await agent.run_tool("apps__mysql_execute_sql", {"command": statement})
  assert len(agent.app_calls) == 1 and "INSERT" in agent.app_calls[0], agent.app_calls
  assert apps.tables([{"column_name": "id", "table_name": "t"}]) == {"t": ["id"]}
  # an empty database, or an answer that is none, adds nothing
  for text in ("Query executed successfully. No rows returned.", "Database error: no route"):
    session.answers["mysql_execute_sql"] = {"content": [{"type": "text", "text": text}]}
    assert await (await connected(session)).survey_apps() == "", text


@in_folder
async def test_auditor_looks_into_the_applications(d):
  session = Gateway(d)
  session.tools = TOOLS + [tool("db_execute_sql", ["query"], query=TEXT)]
  session.answers["db_execute_sql"] = {"content": [{"type": "text", "text": "a,b"}]}
  agent = await connected(session)
  agent.tools += harness.MCP_TOOLS
  await agent.survey_apps()
  await agent.run_tool("apps__send_email", {"to": "a@x", "body": "400 A"})
  used, session.called[:] = {*agent.mcp_used}, []
  agent.mcp_used.clear()
  ask = lambda tool, **args: ("mcp_call", {"tool": tool, "arguments": args})  # noqa: E731
  sent = scripted(agent, [
      reply("", ask("read_email", mail_id="<m1@x>"), ask("apps__send_email", to="b@x", body="x"),
            ask("code_execution_code_exec", code="1"), ("mcp_find", {"query": "email"}),
            ("apps__tracker_mcp_get_work_package", {"request": {"work_package_id": 7}})),
      reply("", ask("db_execute_sql", query="SELECT 1"), ask("db_execute_sql", query="DROP TABLE a"),
            ("apps__db_execute_sql", {"query": "DELETE FROM a"})),
      reply("1. The e-mail names 400 A, the limit is 480 A.")])
  found = await agent.review([], "Sent.")
  assert found.startswith("1. The e-mail names 400 A"), found
  system = sent[0][0]["content"]
  for name in ("apps__read_email", "apps__list_emails", "apps__wiki_mcp_get_page", "apps__db_execute_sql"):
    assert name in system, name
  for name in ("send_email", "delete_page", "code_exec", "snapshot"):
    assert name not in system, name
  answers = [m["content"] for m in sent[-1] if m["role"] == "tool"]
  assert "Hold the pour." in answers[0] and "witness test" in answers[4], answers
  assert all(a.startswith("error: you may only read") for a in (*answers[1:3], *answers[6:])), answers
  assert "read_email" in answers[3] and "send_email" not in answers[3], answers[3]
  assert answers[5] == "a,b" and len(answers) == 8, answers
  assert [n for n, _ in session.called] == ["read_email", "tracker_mcp_get_work_package", "db_execute_sql"]
  # what it reads is not the agent's work
  assert used and not agent.mcp_used and len(agent.app_calls) == 1


RULES = """Feeder protection rules, revision 3, effective 1 March 2026.
Every recloser at a point of interconnection trips within 0.16 s below 0.45 per
unit voltage and within 2.0 s below 0.70 per unit. The phase pickup is 480 A and
the ground pickup 120 A. Reclosing waits 300 s after voltage and frequency have
returned to normal. The site owner tests each setting before energization, and
the utility keeps the signed record with the settings sheet for ten years."""


@in_folder
async def test_survey_tells_copies_from_news(d):
  os.makedirs(f"{d}/in")
  write(f"{d}/in/Feeder_Rules.txt", RULES)
  write(f"{d}/in/Log.txt", "Site log. Nothing to report on Monday or Tuesday.")
  session = Gateway(d)
  titles = ["Feeder Rules", "Feeder Rules (field copy)", "Outage plan"]
  told = ["Governs all feeders", "", "Who switches what"]
  texts = [
      "# Feeder Rules\n\n" + RULES.replace("\n", "\n\n").replace("rules, ", "rules "),
      f"<p>{RULES.replace('480 A', '300 A')}</p><p>DRAFT</p>",
      "The crew opens switch 12 first.",
  ]
  session.tools = [t for t in TOOLS if t["name"].startswith("wiki")] + [
      tool("wiki_mcp_list_users"), tool("wiki_mcp_list_locales")]
  answers = {
      "wiki_mcp_list_pages": lambda a: {"pages": [
          {"id": n, "title": t, "path": f"p{n}", "description": told[n]}
          for n, t in enumerate(titles)]},
      "wiki_mcp_get_page": lambda a: {"page": {
          "id": a["id"], "title": titles[a["id"]], "content": texts[a["id"]]}},
      "wiki_mcp_list_comments": lambda a: {"comments": [
          {"id": 5, "author_name": "Rae", "created_at": "2026-04-01",
           "content": "The recloser was\nreplaced on site."}
      ] if a["path"] == "p0" else []},
      "wiki_mcp_list_users": lambda a: {
          "users": [{"id": n, "name": f"User {n}"} for n in range(90)]},
  }
  session.answer = lambda name, args: {
      "structuredContent": answers[name](args.get("request", args))}
  agent = await connected(session)
  agent.inventory = [(400, f"{d}/in/Feeder_Rules.txt"), (50, f"{d}/in/Log.txt")]
  kept, harness.APP_RECORDS = harness.APP_RECORDS, f"{d}/records"
  try:
    text = await agent.survey_apps()
  finally:
    harness.APP_RECORDS = kept
  blocks = [b.splitlines() for b in text.split("\n\n")]
  # first what no file says: the comment, then the page that is new
  assert blocks[0] == [
      "apps__wiki_mcp_list_comments: 1 records, in no project file, in full in"
      f" {d}/records/wiki_mcp_list_comments/1.txt", "on | by | date | text",
      "Feeder Rules | Rae | 2026-04-01 | The recloser was replaced on site."], text
  assert blocks[1] == [
      "apps__wiki_mcp_list_pages: 3 records, 2 of them with the text of a project"
      f" file, the others as text in {d}/records/wiki_mcp_list_pages/<n>.txt",
      "n | id | title | path | text", "3 | 2 | Outage plan | p2 | Who switches what"
  ], text
  assert blocks[2][0] == "People and settings, by name only:"
  assert blocks[2][1].startswith("apps__wiki_mcp_list_users: 90 records: User 0,")
  assert blocks[2][1].endswith("more") and len(blocks[2][1]) < 600, blocks[2]
  # a copy is named with what it adds, and one that differs says how, and first
  assert blocks[3] == [
      "apps__wiki_mcp_list_pages: 2 records have the text of a project file",
      f"Feeder Rules (field copy) | not in {d}/in/Feeder_Rules.txt: 300, draft",
      "Feeder Rules | Governs all feeders"], blocks[3]
  assert not any(n == "wiki_mcp_list_locales" for n, _ in session.called)
  # only what is new is kept as a file and searched beside the project's files
  assert os.listdir(f"{d}/records/wiki_mcp_list_pages") == ["3.txt"]
  assert len(agent.index.docs) == 4, list(agent.index.docs)
  found = agent.index.search("replaced|switch 12|480 A")
  assert found.count("480 A") == 1 and "Feeder Rules | Rae" in found, found
  assert "opens switch 12" in found


@in_folder
async def test_survey_of_folders(d):
  tree = {"": ["/Plans", "/Mail", "/notes.txt"], "/Plans": ["/Plans/Old", "/Plans/a.pdf"],
          "/Plans/Old": ["/Plans/Old/b.pdf", "/Plans"], "/Mail": []}

  names_only = False

  def listed(path):
    return {"structuredContent": {"files": [
        {"name": os.path.basename(p), "type": "folder" if p in tree else "file",
         **({} if names_only else {"path": p})} for p in tree[path]]}}

  async def survey(on_disk, limit=100):
    session = Gateway(d)
    session.tools = [tool("store_list_files", request=True, path=TEXT)]
    answer = session.answer
    session.answer = lambda name, args: (
        listed(args["request"].get("path", "")) if name == "store_list_files"
        else answer(name, args))
    agent = await connected(session)
    agent.inventory = [(1, f"{d}/in/{name}") for name in on_disk]
    kept, harness.SURVEY_FOLDERS = harness.SURVEY_FOLDERS, limit
    try:
      return await agent.survey_apps(), session.called
    finally:
      harness.SURVEY_FOLDERS = kept

  # every folder is looked into once, though one lists the folder above it
  said, called = await survey([])
  assert len(called) == 4 and "store_list_files: 4 records" in said, (said, called)
  for path in ("/Mail", "/notes.txt", "/Plans/a.pdf", "/Plans/Old/b.pdf"):
    assert path in said, said
  # what the project folders have too is not listed again
  said, _ = await survey(["Notes.txt", "a.pdf", "b.pdf"])
  assert "project folders have too, except these 1" in said, said
  assert "/Mail" in said and "a.pdf" not in said, said
  tree["/Mail"] = ["/Mail/a.pdf"]
  said, _ = await survey(["Notes.txt", "a.pdf", "b.pdf"])
  assert said.endswith("4 records, files that the project folders have too"), said
  # a store with too many folders is listed as far as it was looked into
  said, called = await survey([], 2)
  assert len(called) == 3 and "/Plans/Old" in said and "b.pdf" not in said, said
  # some tools answer with names only, but want the folders above them
  names_only = True
  tree = {"": ["Firm", "a.eml"], "Firm": ["Firm/QA"], "Firm/QA": ["Firm/QA/b.pdf"]}
  said, called = await survey([])
  assert [a["request"].get("path") for _, a in called] == [None, "Firm", "Firm/QA"]
  assert "Firm/QA/b.pdf" in said and "2 records" in said, said
  said, _ = await survey(["Firm/QA/B.pdf", "a.eml"])
  assert said.endswith("2 records, files that the project folders have too"), said


@in_folder
async def test_survey_under_trouble(d):
  kept = harness.APP_RECORDS, harness.SURVEY_SEC
  harness.APP_RECORDS = f"{d}/records"
  try:
    # pages are read four at a time, never more
    session, now, most = Gateway(d), 0, 0
    session.answers["wiki_mcp_list_pages"] = {"structuredContent": {"pages": [
        {"id": 40 + n, "title": f"P{n}", "path": "x"} for n in range(12)]}}
    agent = await connected(session)
    http = session.http

    async def slow(*args, **kwargs):
      nonlocal now, most
      now += 1
      most = max(most, now)
      await harness.asyncio.sleep(0.01)
      now -= 1
      return await http(*args, **kwargs)

    session.http = slow
    text = await agent.survey_apps()
    assert most == harness.SURVEY_AT_ONCE, most
    assert "12 records, as text in" in text and len(agent.app_records) == 18
    # the texts are in the order of the list
    assert "The limit of page 51" in read(
        f"{d}/records/wiki_mcp_list_pages/12.txt")
    # a disk that is full costs the files, not the lists
    agent = await connected(Gateway(d))
    await agent.survey_apps()
    kept_texts = [text for _, text in agent.app_records]
    agent = await connected(Gateway(d))

    async def full(*_args, **_kwargs):
      raise taskbridge.TaskError("no space left")

    agent.session.write_file = full
    text = await agent.survey_apps()
    assert "Page 3" in text and "as text in" not in text, text
    # and every record can still be found, under a name that is no path
    assert [text for _, text in agent.app_records] == kept_texts != []
    found = (await agent.build_index()).search("limit of page 4[12]")
    assert found.count("wiki_mcp_list_pages record ") == 2, found
    assert "/records/" not in found, found
    # when its time is over, the lists it has are shown, and it says so
    agent = await connected(Gateway(d))
    asked = agent.survey_call

    async def last(server, t, args, end):
      if t["name"].endswith("get_page"):
        harness.time.sleep(0.4)
      return await asked(server, t, args, end)

    agent.survey_call, harness.SURVEY_SEC = last, 0.3
    text = await agent.survey_apps()
    assert "time ran out" in text and "Page 3" in text, text
  finally:
    harness.APP_RECORDS, harness.SURVEY_SEC = kept


@in_folder
async def test_calls_that_change_nothing(d):
  session = Gateway(d)
  agent = await connected(session)
  assert "None of your calls has changed anything" in agent.calls_note()
  await agent.run_tool("apps__wiki_mcp_get_page", {"request": {"id": 41}})
  await agent.run_tool("apps__code_execution_code_exec", {"code": "1"})
  assert not agent.app_calls
  session.answers["wiki_mcp_delete_page"] = taskbridge.TaskError("http: broke")
  await agent.run_tool("apps__wiki_mcp_delete_page", {"request": {"id": 41}})
  assert agent.app_calls == [
      '- wiki_mcp_delete_page {"request": {"id": 41}} -> error: http: broke'
  ], agent.app_calls
  # a call with the wrong arguments is answered with the right ones
  session.answers["wiki_mcp_get_page"] = taskbridge.TaskError("unexpected 'id'")
  wrong = await agent.run_tool("apps__wiki_mcp_get_page", {"id": 41})
  assert "The parameters of apps__wiki_mcp_get_page: {" in wrong, wrong
  right = await agent.run_tool("apps__wiki_mcp_get_page", {"request": {"id": 41}})
  assert "The parameters of" not in right, right
  # a task without applications says nothing of them
  assert harness.Agent(Session(d)).calls_note() == ""


def test_tool_names():
  assert apps.split_name("wiki_js_mcp_list_pages") == (
      "wiki_js_mcp", "list", "pages")
  assert apps.split_name("mailbox.listEmails") == ("mailbox", "list", "emails")
  for name, changing in (
      ("wiki_get_page", False), ("wiki_update_page", True), ("reply_all", True),
      ("batch_create_events", True), ("calendar_check_availability", False),
      ("frobnicate", True), ("search_emails", False)):
    assert apps.changes({"name": name}) == changing, name
  assert not apps.changes({"name": "x", "annotations": {"readOnlyHint": True}})
  assert apps.runs_code({"name": "code_execution_code_exec"})
  assert apps.singular("categories") >= {"category"}
  # an argument object behind a reference, as pydantic writes it
  nested = {"name": "a_list_jobs", "inputSchema": {
      "$defs": {"In": {"type": "object", "properties": {"limit": {}}}},
      "properties": {"request": {"anyOf": [{"$ref": "#/$defs/In"},
                                           {"type": "null"}]}}}}
  assert apps.arguments(nested) == ({"limit": {}}, [], "request")
  assert apps.list_arguments(nested) == {"limit": 100}
  assert apps.list_arguments(tool("a_list_jobs", ["project"], project=TEXT)) is None
  assert apps.list_arguments(tool("a_get_jobs")) is None
  # a reader or a list of comments that says it changes something is left alone
  jobs, get = tool("a_list_jobs"), tool("a_get_job", ["id"], id=NUMBER)
  notes = tool("a_list_comments", ["id"], id=NUMBER)
  assert apps.reader(jobs, [get]) == (get, "id")
  assert apps.details(jobs, [notes]) == [(notes, "id")]
  marks = {"annotations": {"readOnlyHint": False}}
  assert apps.reader(jobs, [get | marks]) is None
  assert not apps.details(jobs, [notes | marks])


def test_pages_of_a_list():
  jobs = tool("list_jobs", limit=NUMBER, offset=NUMBER)
  after = apps.next_arguments
  args = {"limit": 50}
  assert after(jobs, args, {"total": 120}, 50, 50) == {"limit": 50, "offset": 50}
  assert after(jobs, args, {"total": 120}, 20, 120) is None
  assert after(jobs, args, {}, 50, 50) == {"limit": 50, "offset": 50}
  assert after(jobs, args, {}, 49, 49) is None
  assert after(jobs, args, [], 0, 0) is None
  # a server that names the same page again does not hold the harness up
  assert after(jobs, {"offset": 2}, {"next_offset": 2}, 9, 18) is None
  assert after(tool("list_jobs"), {}, {"total": 9}, 3, 3) is None


def test_copies_of_files():
  files = {"a": apps.words(RULES), "b": apps.words("nothing alike " * 9)}
  assert apps.words("1,200.50 0198 0.50 100.0") == apps.words("1200.5 198 .5 0.5 100"
                                                              ) - apps.words("5")
  assert apps.copy_of(apps.words(RULES.upper()), files) == "a"
  assert apps.copy_of(apps.words(RULES[:200]), files) is None  # an excerpt
  assert apps.copy_of(apps.words(RULES + " ".join(map(chr, range(97, 123)))), files
                      ) is None  # with a new section
  assert apps.copy_of(apps.words(""), files) is None
  # a value that the file has too, but elsewhere, and two words run together
  other = apps.words(RULES.replace("300 s", "120 s").replace("each setting",
                                                             "eachsetting"))
  assert apps.copy_of(other, files) == "a"
  assert apps.only_here(other, files["a"]) == ["120"]


def test_answers_as_text():
  wrap = lambda **k: {"structuredContent": k}  # noqa: E731
  assert apps.rows(apps.payload(wrap(result=["a", "b"]))) == [
      {"name": "a"}, {"name": "b"}]
  assert apps.rows({"data": {"items": [{"id": 1}], "tags": []}}) == [{"id": 1}]
  assert apps.rows("no list") == [] and apps.rows({}) == []
  assert apps.failure(wrap(success=False, error="no")) == "no"
  assert apps.failure({"isError": True, "content": []})
  assert apps.failure(wrap(success=True, error="")) == ""
  text = apps.record_text({"success": True, "page": {
      "id": 3, "ok": True, "note": "x" * 300,
      "html": "<table><tr><td>A</td><td>1</td></tr></table>", "empty": None}})
  assert text == "id: 3\nhtml: A | 1\n\nnote:\n" + "x" * 300, text
  assert apps.table([{"id": n, "login": f"u{n}", "admin": True, "color": "red"}
                     for n in range(3)])[0] == "id | login (all: color red)"


def test_long_lists_are_cut():
  short, long = ["short", "a", "1"], ["long", "a"] + ["x" * 50] * 200
  text = apps.fit([short, long, long], 5000)
  assert len(text) <= 5000 and text.startswith("short\na\n1\n\nlong\na\n")
  first, second = text.split("\n\n")[1:]
  assert first == second and first.endswith("more")
  kept = first.count("x" * 50)
  assert 30 < kept < 60 and first.endswith(f"... and {200 - kept} more")
  assert apps.fit([short], 5000) == "short\na\n1" and apps.fit([], 9) == ""


if __name__ == "__main__":
  for key, fn in list(globals().items()):
    if key.startswith("test_") and callable(fn):
      fn()
      print("ok", key)
