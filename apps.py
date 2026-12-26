# Copyright 2026 The ple-harness authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Finds out what a task's own applications hold, for harness.py.

Part of a project's record can exist only inside its applications (MCP servers):
wiki pages, work packages, e-mails, calendar entries. No file shows that they
exist. These functions pick the tools that list and read such records from the
tool definitions alone, by the usual naming (list_pages, get_page), and turn the
answers into text. They know no application by name.
"""

from __future__ import annotations

import html
import json
import posixpath
import re
from typing import Any

# The first of these words in a tool's name says what it does.
READS = frozenset(
    "list get read search find count show view fetch query describe check"
    " lookup browse preview inspect compare".split()
)
CHANGES = frozenset(
    "create add new update edit modify change delete remove send reply forward"
    " move copy rename upload save write set close reopen open assign post put"
    " append insert import export restore duplicate batch share unshare mark"
    " archive comment submit approve reject cancel schedule run exec execute"
    " apply merge convert replace flush make lock unlock log record book"
    " register invite respond accept decline start stop toggle enable disable"
    " generate build download render".split()
)
READERS = ("get", "read", "fetch", "show", "view")
# lists that belong to one record, such as the comments on a page
DETAILS = frozenset(
    "comments comment notes replies activities activity journals messages"
    " discussion".split()
)
# lists of settings, which their table shows in full
SETTINGS = frozenset(
    "users user groups roles members statuses types priorities categories"
    " versions locales tags calendars permissions".split()
)
# arguments that say how many records a list tool returns
SIZES = ("limit", "page_size", "per_page", "pagesize", "max_results", "top")
# arguments that say which folder a list tool looks into
FOLDERS = (
    "path", "folder", "directory", "dir", "folder_path", "directory_path",
)
# how an answer says how many records there are in all
TOTALS = ("total", "total_count", "total_available")
# fields worth a column in a list of records, in this order
COLUMNS = (
    "id", "uid", "key", "number", "code", "subject", "title", "name",
    "summary", "display_name", "displayname", "path", "folder", "location",
    "status", "state", "type", "priority", "assignee", "author", "from",
    "from_email", "sender", "to", "date", "timestamp", "start", "start_date",
    "end", "due", "due_date", "login", "email",
)
TITLES = ("subject", "title", "name", "summary", "display_name", "displayname")


def split_name(name: str) -> tuple[str, str, str]:
  """Splits a tool's name at its verb: ("wiki_mcp", "list", "pages")."""
  words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
  words = [w for w in re.split(r"[^a-z0-9]+", words) if w]
  for n, word in enumerate(words):
    if word in READS or word in CHANGES:
      return "_".join(words[:n]), word, "_".join(words[n + 1 :])
  return "", "", "_".join(words)


def changes(tool: dict[str, Any]) -> bool:
  """Whether a tool may change something, as far as its definition says."""
  hint = (tool.get("annotations") or {}).get("readOnlyHint")
  if isinstance(hint, bool):
    return not hint
  return split_name(tool["name"])[1] not in READS


def runs_code(tool: dict[str, Any]) -> bool:
  """Whether a tool runs code, as bash does."""
  return split_name(tool["name"])[1] in ("run", "exec", "execute")


def settings(tool: dict[str, Any]) -> bool:
  """Whether a list tool lists settings, whose records need no reading."""
  return split_name(tool["name"])[2] in SETTINGS


def singular(noun: str) -> set[str]:
  """The forms under which another tool may name one record of a list."""
  forms = {noun}
  if noun.endswith("ies"):
    forms.add(noun[:-3] + "y")
  if noun.endswith("es"):
    forms.add(noun[:-2])
  if noun.endswith("s"):
    forms.add(noun[:-1])
  return forms


def arguments(
    tool: dict[str, Any],
) -> tuple[dict[str, Any], list[str], str | None]:
  """Reads a tool's arguments from its schema.

  Returns:
    (the arguments' schemas, the names of the required ones, the name of the
    single object that holds them all, or None if they stand alone).
  """
  schema = tool.get("inputSchema") or {}
  defs = {**(schema.get("definitions") or {}), **(schema.get("$defs") or {})}

  def resolve(node: Any, depth: int = 0) -> dict[str, Any]:
    if not isinstance(node, dict) or depth > 5:
      return {}
    if isinstance(node.get("$ref"), str):
      return resolve(defs.get(node["$ref"].split("/")[-1]), depth + 1)
    for key in ("anyOf", "oneOf", "allOf"):
      for option in node.get(key) or []:
        found = resolve(option, depth + 1)
        if isinstance(found.get("properties"), dict):
          return found
    return node

  props = schema.get("properties")
  props = props if isinstance(props, dict) else {}
  if len(props) == 1:
    name, node = next(iter(props.items()))
    inner = resolve(node)
    if isinstance(inner.get("properties"), dict):
      return inner["properties"], list(inner.get("required") or []), name
  return props, list(schema.get("required") or []), None


def wrapped(args: dict[str, Any], wrapper: str | None) -> dict[str, Any]:
  """Puts arguments into the object that a tool expects them in, if any."""
  return {wrapper: args} if wrapper else args


def list_arguments(tool: dict[str, Any]) -> dict[str, Any] | None:
  """The arguments that make a list tool list everything it can in one call.

  Returns:
    The arguments, not wrapped, or None if the tool lists nothing or needs to
    be told what to list.
  """
  _, verb, noun = split_name(tool["name"])
  props, required, _ = arguments(tool)
  if verb not in ("list", "browse") or noun in DETAILS or changes(tool):
    return None
  if required == ["path"]:
    return {"path": "/"}
  if required:
    return None
  for name in SIZES:
    if name in props:
      most = (props[name] or {}).get("maximum")
      return {name: min(int(most), 200) if _number(most) else 100}
  return {}


def next_arguments(
    tool: dict[str, Any], args: dict[str, Any], data: Any, page: int, seen: int
) -> dict[str, Any] | None:
  """The arguments for the next page of a list, or None after the last one.

  Args:
    tool: The list tool.
    args: What the last call was given.
    data: What it answered (payload()).
    page: How many records that had.
    seen: How many there have been in all.
  """
  if not page or "offset" not in arguments(tool)[0]:
    return None
  data = data if isinstance(data, dict) else {}
  if "next_offset" in data:  # it may count pages rather than records
    more = data.get("has_more", True) and _number(data["next_offset"])
    after = data["next_offset"] if more else 0
    return {**args, "offset": after} if after > args.get("offset", 0) else None
  total = next((data[k] for k in TOTALS if _number(data.get(k))), None)
  if total is None:  # it does not say: a full page may have another after it
    asked = next((args[k] for k in SIZES if k in args), 0)
    return {**args, "offset": seen} if asked and page >= asked else None
  return {**args, "offset": seen} if seen < total else None


def payload(result: dict[str, Any]) -> Any:
  """Returns the data in an MCP tool's result, or its text if it is no JSON."""
  data = result.get("structuredContent")
  if data is None:
    texts = [
        str(item.get("text") or "")
        for item in result.get("content") or []
        if isinstance(item, dict) and item.get("type") == "text"
    ]
    parsed = []
    for text in texts:
      try:
        parsed.append(json.loads(text))
      except ValueError:
        return "\n".join(texts)
    data = parsed[0] if len(parsed) == 1 else parsed
  if isinstance(data, dict) and set(data) == {"result"}:
    data = data["result"]  # how FastMCP wraps an answer that is no object
    if isinstance(data, str):
      try:
        return json.loads(data)
      except ValueError:
        return data
  return data


def failure(result: dict[str, Any]) -> str:
  """What an MCP tool's result says went wrong, or ""."""
  data = payload(result)
  if result.get("isError"):
    return str(data)[:200] or "error"
  if isinstance(data, dict):
    if data.get("success") is False or data.get("ok") is False:
      return str(data.get("error") or data.get("message") or "failed")[:200]
  return ""


def rows(data: Any, depth: int = 0) -> list[dict[str, Any]]:
  """Returns the records in a list tool's answer: its longest list of them."""
  if isinstance(data, list):
    if all(isinstance(r, dict) for r in data):
      return data
    return [{"name": str(r)} for r in data if isinstance(r, (str, int, float))]
  if not isinstance(data, dict) or depth > 2:
    return []
  return max((rows(v, depth + 1) for v in data.values()), key=len, default=[])


def _number(value: Any) -> bool:
  return isinstance(value, (int, float)) and not isinstance(value, bool)


def short(value: Any, width: int = 90) -> str:
  """Writes a field on one line, or "" if it holds nothing worth a column."""
  if isinstance(value, dict):
    value = next(
        (value[k] for k in (*TITLES, "value", "email") if value.get(k)), ""
    )
  if isinstance(value, list):
    value = ", ".join(filter(None, (short(v, 40) for v in value[:6])))
  if value is None or isinstance(value, (bool, dict)):
    return ""
  text = " ".join(str(value).split())
  return text if len(text) <= width else text[: width - 3] + "..."


def table(
    records: list[dict[str, Any]], numbered: bool = False, first: str = ""
) -> list[str]:
  """Lists records one per line, after a line that names the columns.

  Args:
    records: The records, all of one kind.
    numbered: Whether to put a running number in front.
    first: A field that must have a column, such as the one a tool asks for.

  Returns:
    The lines. Fields that are the same in all of several records stand in the
    first line instead.
  """
  keys: dict[str, str] = {}  # lower case: as the records have it
  for r in records:
    for k in r:
      keys.setdefault(str(k).lower(), k)
  names = [k for k in COLUMNS if k in keys]
  if first.lower() in keys and first.lower() not in names:
    names.insert(0, first.lower())
  if not set(names) & set(TITLES):
    names += [
        k
        for k in keys
        if k not in names
        and all(len(str(r.get(keys[k]) or "")) <= 90 for r in records)
    ]
  columns, same = [], []
  for k in names:
    cells = {short(r.get(keys[k])) for r in records}
    if cells == {""}:
      continue
    if len(records) > 2 and len(cells) == 1:
      same.append(f"{k} {cells.pop()}")
    else:
      columns.append(k)
  columns = columns[:7]
  head = " | ".join((["n"] if numbered else []) + columns)
  if same:
    head += f" (all: {', '.join(same[:4])})"
  return [head] + [
      " | ".join(
          ([str(n)] if numbered else []) + [short(r.get(keys[k])) for k in columns]
      )
      for n, r in enumerate(records, 1)
  ]


def untagged(text: str) -> str:
  """Removes the tags of a text that is HTML; any other stays as it is."""
  if not re.search(r"</(?:p|div|td|li|h\d|span|table)>", text, re.I):
    return text
  text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", text)
  text = re.sub(r"(?i)</t[dh]>\s*<t[dh][^>]*>", " | ", text)
  text = re.sub(r"(?i)<br\s*/?>|</(?:p|div|tr|li|h\d|table)>", "\n", text)
  text = html.unescape(re.sub(r"<[^>]+>", "", text))
  return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


def record_text(record: Any) -> str:
  """Writes one record as text: its short fields first, then the long ones."""
  if not isinstance(record, dict):
    return untagged(str(record))
  # an answer such as {"success": true, "page": {...}} holds one record
  inner = [v for v in record.values() if isinstance(v, dict) and len(v) > 2]
  if len(inner) == 1 and len(inner[0]) >= len(record) - 1:
    record = inner[0]
  brief, long, seen = [], [], set()
  for key, value in record.items():
    if value in (None, "", [], {}) or isinstance(value, bool):
      continue
    text = (
        untagged(value)
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, default=str)
    )
    if text in seen and len(text) > 20:  # the same content, rendered
      continue
    seen.add(text)
    if len(text) > 200 or "\n" in text:
      long.append(f"{key}:\n{text}")
    else:
      brief.append(f"{key}: {text}")
  return "\n".join(brief) + "".join(f"\n\n{t}" for t in long)


def reader(
    lister: dict[str, Any], tools: list[dict[str, Any]]
) -> tuple[dict[str, Any], str] | None:
  """Finds the tool that reads one record of a list: get_page for list_pages.

  Returns:
    (the tool, its only required argument), or None.
  """
  prefix, _, noun = split_name(lister["name"])
  forms = singular(noun)
  for verb in READERS:
    for tool in tools:
      if changes(tool):  # reading marks something, or so it says
        continue
      if split_name(tool["name"]) in {(prefix, verb, f) for f in forms}:
        _, required, _ = arguments(tool)
        if len(required) == 1:
          return tool, required[0]
  return None


def details(
    lister: dict[str, Any], tools: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], str]]:
  """Finds the tools that list what belongs to one record, such as comments."""
  prefix, _, _ = split_name(lister["name"])
  found = []
  for tool in tools:
    other, verb, noun = split_name(tool["name"])
    if changes(tool) or other != prefix:
      continue
    if verb in ("list", "get") and noun in DETAILS:
      _, required, _ = arguments(tool)
      if len(required) == 1:
        found.append((tool, required[0]))
  return found


def value_for(
    argument: str, lister: dict[str, Any], record: dict[str, Any]
) -> Any:
  """Returns what a tool's `argument` means for a listed record, or None."""
  if record.get(argument) not in (None, ""):
    return record[argument]
  forms = singular(split_name(lister["name"])[2])
  ids = {"id", "uid", "key", "identifier"} | {
      f"{f}{end}" for f in forms for end in ("_id", "_uid", "_key", "id")
  }
  if argument.lower() not in ids:
    return None
  return next(
      (v for k, v in record.items()
       if str(k).lower() in ids and v not in (None, "")),
      None,
  )


def folder_argument(tool: dict[str, Any]) -> str | None:
  """The argument that tells a list tool which folder to list, or None."""
  props, _, _ = arguments(tool)
  return next((name for name in FOLDERS if name in props), None)


def is_folder(record: dict[str, Any]) -> bool:
  """Whether a listed record is a folder, whose own list says what it holds."""
  kind = str(record.get("type") or record.get("kind") or "").lower()
  return kind in ("folder", "directory", "dir") or any(
      record.get(k) is True for k in ("is_folder", "is_directory", "is_dir")
  )


def not_on_disk(
    records: list[dict[str, Any]], names: set[str]
) -> list[dict[str, Any]] | None:
  """Of a list of files, those that the project folders do not have.

  Args:
    records: What a list tool listed.
    names: The names of the files in the project folders, in lower case.

  Returns:
    The files, or None if most of the records are no files there: then it is a
    list of something else.
  """
  other = [
      r
      for r in records
      if posixpath.basename(
          str(r.get("path") or r.get("name") or "").rstrip("/")
      ).lower()
      not in names
  ]
  return other if records and len(other) * 2 < len(records) else None


def fit(blocks: list[list[str]], limit: int) -> str:
  """Joins lists of lines within `limit` characters, cutting the longest.

  Args:
    blocks: The lists. The first two lines of each always stay.
    limit: Most characters in all.
  """
  sizes = [sum(len(line) + 1 for line in block) + 1 for block in blocks]
  share, room, left = limit, limit, len(sizes)
  for size in sorted(sizes):  # what each may have if the short ones stay whole
    share = room // left
    if size > share:
      break
    room, left = room - size, left - 1
  out = []
  for block, size in zip(blocks, sizes):
    if size > share:
      kept = block[:2]
      used = sum(len(line) + 1 for line in kept) + 60
      for line in block[2:]:
        used += len(line) + 1
        if used > share:
          break
        kept.append(line)
      block = kept + [f"... and {len(block) - len(kept)} more"]
    out.append("\n".join(block))
  return "\n\n".join(out)
