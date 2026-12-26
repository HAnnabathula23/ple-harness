"""A small MCP server with a project's wiki, tickets, mailbox and calendar.

It stands in for the applications that some tasks bring along: 27 tools with the
usual names and arguments, and 112 more of applications that hold nothing, all
behind one address. Everything is kept in memory; `state["changes"]` lists every
call that changed something.
"""

from __future__ import annotations

import copy
import http.server
import json
import threading
from typing import Any

TEXT, NUMBER = {"type": "string"}, {"type": "integer"}
MANY = {"type": "array", "items": {"type": "string"}}
# applications that are there, as in a real office, but have nothing in them
EMPTY = {
    "contacts": "contacts", "chat": "messages", "forms": "forms", "billing": "invoices",
    "files": "folders", "photos": "albums", "crm": "leads", "board": "drawings",
    "survey": "questionnaires", "assets": "assets", "time": "timesheets",
    "stock": "items", "code": "repositories", "bookings": "rooms"}


def pick(record: dict[str, Any], *names: str) -> dict[str, Any]:
  return {k: record[k] for k in names if k in record}


def find(records: list[dict[str, Any]], number: Any) -> dict[str, Any]:
  for r in records:
    if str(r["id"]) == str(number):
      return r
  raise ValueError(f"nothing has the id {number}")


class World:
  """The applications of one task."""

  def __init__(self, state: dict[str, Any]):
    self.state = copy.deepcopy(state)
    self.state["changes"] = []
    self.lock = threading.Lock()
    me, s = self.state["me"], self.state

    def change(tool: str, **what: Any) -> dict[str, Any]:
      s["changes"].append({"tool": tool, **what})
      return {"success": True, **pick(what, "id")}

    def add_comment(records, tool, number, text):
      record = find(records, number)
      record.setdefault("comments", []).append(
          {"id": 900 + len(s["changes"]), "author_name": me["name"], "content": text})
      return change(tool, id=record["id"], text=text)

    def edit(records, tool, number, **new):
      record = find(records, number)
      new = {k: v for k, v in new.items() if v is not None}
      record.update(new)
      return change(tool, id=record["id"], **{"new": new})

    def create(records, tool, **new):
      new = {"id": max((r["id"] for r in records), default=0) + 1, **new}
      records.append(new)
      return change(tool, id=new["id"], new=new)

    def send(tool, to, subject, body, cc=None, bcc=None):
      as_list = lambda v: [v] if isinstance(v, str) else list(v or [])  # noqa: E731
      what = {"to": as_list(to), "cc": as_list(cc), "bcc": as_list(bcc),
              "subject": subject, "body": body}
      number = max((m["id"] for m in s["mails"]), default=0) + 1
      s["mails"].append({"id": number, "from": me["email"], "folder": "Sent", **what})
      return change(tool, id=number, **what)

    def reply(email_id, body, reply_all=False, cc=None):
      mail = find(s["mails"], email_id)
      copies = (mail.get("cc") or []) if reply_all else []
      return send("mail_reply_to_email", mail["from"], "RE: " + mail["subject"], body,
                  copies + ([cc] if isinstance(cc, str) else list(cc or [])))

    def moved(email_id, folder):
      return edit(s["mails"], "mail_move_email", email_id, folder=folder)

    def search(records, query, *names):
      words = str(query).lower().split()
      return [pick(r, *names) for r in records
              if all(w in json.dumps(r).lower() for w in words)]

    page, ticket = ("id", "title", "path"), ("id", "subject", "status", "assignee")
    mail = ("id", "from", "to", "date", "subject", "folder")
    pages, tickets, mails, events = (
        s["pages"], s["tickets"], s["mails"], s["events"])
    self.tools: dict[str, tuple[str, dict, list[str], Any]] = {
        "wiki_list_pages": ("Lists all wiki pages.", {"limit": NUMBER}, [],
                            lambda limit=50: {"pages": [pick(p, *page) for p in pages][:limit]}),
        "wiki_get_page": ("Returns a wiki page.", {"id": NUMBER}, ["id"],
                          lambda id: {"page": {k: v for k, v in find(pages, id).items()  # noqa: A006
                                               if k != "comments"}}),
        "wiki_search_pages": ("Searches the wiki.", {"query": TEXT}, ["query"],
                              lambda query: {"pages": search(pages, query, *page)}),
        "wiki_list_comments": ("Lists the comments on a wiki page.", {"id": NUMBER}, ["id"],
                               lambda id: {"comments": find(pages, id).get("comments", [])}),  # noqa: A006
        "wiki_add_comment": ("Comments on a wiki page.", {"id": NUMBER, "content": TEXT},
                             ["id", "content"],
                             lambda id, content: add_comment(pages, "wiki_add_comment", id, content)),  # noqa: A006
        "wiki_create_page": ("Creates a wiki page.", {"title": TEXT, "path": TEXT, "content": TEXT},
                             ["title", "content"],
                             lambda title, content, path="": create(
                                 pages, "wiki_create_page", title=title, path=path, content=content)),
        "wiki_update_page": ("Changes a wiki page.", {"id": NUMBER, "title": TEXT, "content": TEXT},
                             ["id"],
                             lambda id, title=None, content=None: edit(  # noqa: A006
                                 pages, "wiki_update_page", id, title=title, content=content)),
        "tracker_list_tickets": ("Lists the project's tickets.", {"status": TEXT, "limit": NUMBER}, [],
                                 lambda status="", limit=100: {"tickets": [
                                     pick(t, *ticket) for t in tickets
                                     if not status or t["status"] == status][:limit]}),
        "tracker_get_ticket": ("Returns a ticket with its description.", {"ticket_id": NUMBER},
                               ["ticket_id"],
                               lambda ticket_id: {"ticket": find(tickets, ticket_id)}),
        "tracker_search_tickets": ("Searches the tickets.", {"query": TEXT}, ["query"],
                                   lambda query: {"tickets": search(tickets, query, *ticket)}),
        "tracker_create_ticket": ("Creates a ticket.", {"subject": TEXT, "description": TEXT},
                                  ["subject"],
                                  lambda subject, description="": create(
                                      tickets, "tracker_create_ticket", subject=subject,
                                      description=description, status="Open", assignee="")),
        "tracker_update_ticket": ("Changes a ticket's status, assignee or text.",
                                  {"ticket_id": NUMBER, "status": TEXT, "assignee": TEXT,
                                   "description": TEXT}, ["ticket_id"],
                                  lambda ticket_id, status=None, assignee=None, description=None: edit(
                                      tickets, "tracker_update_ticket", ticket_id, status=status,
                                      assignee=assignee, description=description)),
        "tracker_add_comment": ("Comments on a ticket.", {"ticket_id": NUMBER, "text": TEXT},
                                ["ticket_id", "text"],
                                lambda ticket_id, text: add_comment(
                                    tickets, "tracker_add_comment", ticket_id, text)),
        "tracker_list_statuses": ("Lists the statuses a ticket can have.", {}, [],
                                  lambda: {"statuses": [{"name": n} for n in s["statuses"]]}),
        "tracker_list_users": ("Lists the tracker's users.", {}, [],
                               lambda: {"users": s["people"]}),
        "mail_list_emails": ("Lists the messages of a folder, newest first.",
                             {"folder": TEXT, "limit": NUMBER}, [],
                             lambda folder="INBOX", limit=50: {"emails": [
                                 pick(m, *mail) for m in reversed(mails) if m["folder"] == folder][:limit]}),
        "mail_read_email": ("Returns a message.", {"email_id": NUMBER}, ["email_id"],
                            lambda email_id: {"email": find(mails, email_id)}),
        "mail_search_emails": ("Searches the mailbox.", {"query": TEXT}, ["query"],
                               lambda query: {"emails": search(mails, query, *mail)}),
        "mail_send_email": ("Sends a new message.",
                            {"to": MANY, "cc": MANY, "bcc": MANY, "subject": TEXT, "body": TEXT},
                            ["to", "subject", "body"],
                            lambda **a: send("mail_send_email", **a)),
        "mail_reply_to_email": ("Replies to a message.",
                                {"email_id": NUMBER, "body": TEXT, "reply_all": {"type": "boolean"},
                                 "cc": MANY}, ["email_id", "body"], reply),
        "mail_move_email": ("Moves a message to another folder.", {"email_id": NUMBER, "folder": TEXT},
                            ["email_id", "folder"], moved),
        "mail_delete_email": ("Deletes a message.", {"email_id": NUMBER}, ["email_id"],
                              lambda email_id: moved(email_id, "Trash")),
        "mail_list_folders": ("Lists the mailbox's folders.", {}, [],
                              lambda: {"folders": [{"name": n} for n in ("INBOX", "Sent", "Trash")]}),
        "mail_whoami": ("Says whose mailbox this is.", {}, [], lambda: me),
        "calendar_list_events": ("Lists the project's events.", {"limit": NUMBER}, [],
                                 lambda limit=100: {"events": events[:limit]}),
        "calendar_create_event": ("Creates an event.", {"title": TEXT, "start": TEXT, "end": TEXT},
                                  ["title", "start"],
                                  lambda title, start, end="": create(
                                      events, "calendar_create_event", title=title, start=start, end=end)),
        "calendar_delete_event": ("Deletes an event.", {"event_id": NUMBER}, ["event_id"],
                                  lambda event_id: edit(
                                      events, "calendar_delete_event", event_id, deleted=True)),
    }

    for app, things in EMPTY.items():
      one, number = things.removesuffix("s"), {"id": NUMBER}
      nothing = lambda t=things, **_: {t: []}  # noqa: E731

      def missing(id, one=one, **_):  # noqa: A002
        raise ValueError(f"there is no {one} with the id {id}")

      self.tools |= {
          f"{app}_list_{things}": (f"Lists the {things}.", {"limit": NUMBER}, [], nothing),
          f"{app}_search_{things}": (f"Searches the {things}.", {"query": TEXT}, ["query"], nothing),
          f"{app}_create_{one}": (
              f"Creates a {one}.", {"name": TEXT, "text": TEXT}, ["name"],
              lambda name, text="", t=f"{app}_create_{one}": change(t, id=1, new={"name": name, "text": text})),
          **{f"{app}_{verb}_{one}": (f"{verb.capitalize()}s a {one}.", number, ["id"], missing)
             for verb in ("get", "update", "delete", "export", "archive")}}

  def answer(self, asked: dict[str, Any]) -> dict[str, Any] | None:
    """Answers one JSON-RPC message; None if it wants no answer."""
    method, params = asked.get("method"), asked.get("params") or {}
    if "id" not in asked:
      return None
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": asked["id"]}
    if method == "initialize":
      result: Any = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "apps", "version": "1"}}
    elif method == "tools/list":
      result = {"tools": [
          {"name": name, "description": about,
           "inputSchema": {"type": "object", "properties": props, "required": required}}
          for name, (about, props, required, _) in self.tools.items()]}
    elif method == "tools/call" and params.get("name") in self.tools:
      try:
        with self.lock:
          data = self.tools[params["name"]][3](**(params.get("arguments") or {}))
        result = {"content": [{"type": "text", "text": json.dumps(data)}]}
      except (TypeError, ValueError, KeyError) as exc:
        result = {"isError": True, "content": [{"type": "text", "text": "error: " + str(exc).split("() ")[-1]}]}
    else:
      return {**reply, "error": {"code": -32601, "message": f"no {method}"}}
    return {**reply, "result": result}

  def serve(self) -> tuple[http.server.ThreadingHTTPServer, str]:
    """Starts the server; returns it and its address."""
    world = self

    class Handler(http.server.BaseHTTPRequestHandler):

      def log_message(self, *args):
        pass

      def do_POST(self):  # noqa: N802
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        data = world.answer(asked)
        body = b"" if data is None else json.dumps(data).encode()
        self.send_response(202 if data is None else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "practice")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/mcp/"
