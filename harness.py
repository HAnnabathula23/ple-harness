# Copyright 2026 Google LLC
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

"""Tool-calling harness for any OpenAI-compatible model endpoint.

`serve.py` starts it: `solve` runs once for each task connection.

Connects to `MODEL_BASE_URL` using `MODEL_API_KEY` and `MODEL_NAME`. The model
works in the task container through four built-in tools (`bash`, `read_file`,
`write_file`, `edit_file`) plus the task's own MCP tools, and finishes when it
provides a complete answer without calling a tool. That answer becomes the final
message. Calls go to the Chat Completions API, or to the Responses API for
OpenAI's GPT-6 models (`RESPONSES_MODELS`).

Optional environment variables: `MAX_OUTPUT_TOKENS` (default `32000`),
`COMPACT_AT_TOKENS` (default `150000`), and `REASONING_EFFORT` (default `max`
for Claude, GLM, GPT-6 and DeepSeek-V4, `high` for other models).

ple-harness additions (each can be switched off for ablations):

- `ENG_PROMPT` (default `1`): the engineer-of-record system prompt instead of
  the generic one.
- `PROBE` (default `1`): before the first model call, survey the workspace
  (file inventory, installed tools and Python modules) and add it to the task.
- `DOC_TOOLS` (default `1`): `read_document`, `write_office` and `notes`
  tools; `view_pages` too when `VISION` is on (default: Claude and Gemini).
- `VERIFY_ROUNDS` (default `1`): when the model first says it is done, the
  harness checks the paths the task names and asks it to verify and fix its
  work. With `2`, the reviewer then looks at its corrections once, if it had
  found something. The harness skips a round with less than `VERIFY_MIN_SEC`
  (default `600`) to spare.
- `REVIEWER` (default `0`): in the first verification round, a fresh model
  conversation that sees the task and the produced files lists defects. With
  `AUDIT_TURNS` (default `12`, `0` for a single call) it can also read and
  search the project's documents and, with `AUDIT_BASH`, run calculations in a
  scratch folder. With `AUDIT_BLIND` (default `0`) it is shown the files only
  after it has worked out the values and results for itself. With `AUDITORS=2`
  one of each kind checks at the same time.
- `ENGINEERS` (default `1`): with `2`, a second engineer does the whole task
  too, alone, in a copy of the project folders. The auditor then gets both sets
  of files and settles each difference from the documents. It starts when the
  first engineer says it is done, or after `SECOND_AT` (default `0.3`) of the
  time.
- `FILE_CHECKS` (default `1`): the harness opens the produced files itself and
  reports the ones that are broken, stale or unfinished. It keeps a copy of
  the deliverables that open, and puts one back if a later step breaks it.
- `SWEEP` (default `1`): before the first model call, list the lines by which
  one project document changes what another requires.
- `APP_SURVEY` (default `1`): before the first model call, list what the
  task's own applications hold, and make the text of every record that no
  project file repeats searchable.
- `DRAFT_AT` (default `0.4`, `0` for never): the share of the time after which
  an agent without any deliverable has to write a first version, in a new
  conversation that holds only the task and its notes. `LAST_CALL` (default
  `0.87`) is the share after which it is told to finish.
- `TOOL_RESULT_CHARS` (default `30000`): the longest tool result it sees.
- `TOKEN_BUDGET`, `MAX_TURNS` (default `0`, no limit): soft budgets after
  which the agent is asked to finalize, for score-vs-cost studies.
- `TASK_TOKEN_CAP` (default `92000000`): the same, for the competition's limit
  of 100M tokens a task.
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import functools
import io
import json
import math
import mimetypes
import os
import posixpath
import re
import shlex
import statistics
import sys
import tempfile
import time
import types
from typing import Any
import zipfile

import apps
import cadtools
import checks
import engtools
import openai
import reader
import taskbridge

MODEL = os.environ.get("MODEL_NAME", "")


def _flag(name: str, default: bool) -> bool:
  value = os.environ.get(name, "").strip().lower()
  if not value:
    return default
  return value not in ("0", "false", "no", "off")


ENG_PROMPT = _flag("ENG_PROMPT", True)
PROBE = _flag("PROBE", True)
DOC_TOOLS = _flag("DOC_TOOLS", True)
# Vision is on for model families whose sponsored endpoints accept images.
VISION = DOC_TOOLS and _flag(
    "VISION", any(m in MODEL.lower() for m in ("claude", "gemini"))
)
VERIFY_ROUNDS = int(os.environ.get("VERIFY_ROUNDS", "1") or 0)
REVIEWER = _flag("REVIEWER", False)
TOKEN_BUDGET = int(os.environ.get("TOKEN_BUDGET", "0") or 0)
MAX_TURNS = int(os.environ.get("MAX_TURNS", "0") or 0)
# Stage 2 stops a task at 100M tokens, input and output combined. Whether
# cached input counts is not documented, so it is counted here.
TASK_TOKEN_CAP = int(os.environ.get("TASK_TOKEN_CAP", "92000000") or 0)
AUDIT_TURNS = int(os.environ.get("AUDIT_TURNS", "12") or 0)
# whether the auditor may run code. It works in AUDIT_DIR; the produced files
# are copied to AUDIT_KEEP first and put back if it changes them.
AUDIT_BASH = _flag("AUDIT_BASH", True)
# whether it works out its own results before it is shown the files
AUDIT_BLIND = _flag("AUDIT_BLIND", False)
# with 2, a second one checks at the same time as the first, and only it is blind
AUDITORS = int(os.environ.get("AUDITORS", "1") or 1)
# With 2, a second engineer does the task too, in a copy of the project folders
# as they were at the start, and the auditor compares the two. It starts when
# the first one is done, or after SECOND_AT of the time if that comes first, and
# has to end by SECOND_END of it, so that time is left to compare and repair. It
# gets twice the time that the first one took, but at least SECOND_SEC.
ENGINEERS = int(os.environ.get("ENGINEERS", "1") or 1)
SECOND_AT = float(os.environ.get("SECOND_AT", "0.3") or 0)
SECOND_END = 0.72
SECOND_SEC = 1800
SECOND_GRACE = 60  # seconds it may take beyond its deadline
SECOND_DIR = "/tmp/second"
SECOND_BYTES = 2_000_000_000  # a larger project is not copied
SECOND_LIST = 40  # of its files, how many the agent is told of
AUDIT_DIR = "/tmp/audit"
AUDIT_KEEP = "/tmp/.harness_audit"
AUDIT_KEEP_BYTES = 500_000_000  # with more than that it gets no shell
FILE_CHECKS = _flag("FILE_CHECKS", True)
SWEEP = DOC_TOOLS and PROBE and _flag("SWEEP", True)
APP_SURVEY = DOC_TOOLS and _flag("APP_SURVEY", True)
# turns allowed to finalize after a soft budget runs out
WRAP_TURNS = 12
# verification is skipped when less than this much time is left beyond the
# finish margin
VERIFY_MIN_SEC = int(os.environ.get("VERIFY_MIN_SEC", "600") or 0)
# page images the conversation may hold. One more turns all but the latest
# into a note at once: removing them one by one would change the start of the
# prompt every time, and the endpoint would read (and bill) the rest again.
IMAGE_MAX = 12
# a rough token cost of one page image, for context accounting
IMAGE_TOKENS = 1600
# A task with no file scores 0, so the harness checks that a first version of
# the deliverables exists. After DRAFT_AT of the task's time (or tokens) without
# one, the investigation ends: the agent goes on from its notes in a new
# conversation whose only order is to write the files (start_draft()). 0 turns
# that off. Before and after it there are reminders, at these turns and shares
# of the time, and every DRAFT_TURNS turns while the files are still missing.
DRAFT_AT = float(os.environ.get("DRAFT_AT", "0.4") or 0)
DRAFT_TURNS = 4
DELIVERABLE_CHECK_TURNS = (40, 80)
DELIVERABLE_CHECK_TIMES = (0.6 * (DRAFT_AT or 0.6), 0.6, 0.8)
# share of the task's time after which the agent is told to finish
LAST_CALL = float(os.environ.get("LAST_CALL", "0.87") or 0.87)
# largest file the document tools fetch from the task container
MAX_FETCH_BYTES = 80_000_000
# documents search_documents covers, and its limits
INDEX_EXT = {
    ".pdf", ".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".eml", ".txt",
    ".md", ".html", ".htm", ".csv", ".dxf", ".fcstd",
}
# how engtools.to_text shows comments, markups, tracked and struck-out text
MARKED = re.compile(r"^\[(?:markup|comment|tracked changes|~~text~~)")
INDEX_FILES = 250
INDEX_FILE_BYTES = 30_000_000
INDEX_SEC = 240
# project files worth telling the agent it never opened
PROJECT_EXT = INDEX_EXT | {
    ".doc", ".xls", ".ppt", ".msg", ".dwg", ".ifc", ".json", ".xml",
    ".png", ".jpg", ".jpeg", ".tif", ".tiff",
}
# produced files the harness checks, and the largest it opens
CHECK_FILES = 40
CHECK_FILE_BYTES = 30_000_000
CHECK_SEC = 150
KEEP_DIR = "/tmp/.harness_keep"
# "@file_base64:/path" or "@file_text:/path" as an argument of a task tool
FILE_ARG = re.compile(r"^@file_(base64|text):(/\S.*)$")
# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
LESS_THINKING = "low"  # the level after a reply that was all thinking
EFFORT_REFUSED = re.compile(r"reasoning[._]effort")
# OpenAI's GPT-6 models only support function tools combined with
# reasoning_effort on the Responses API. Other models also switch to
# /v1/responses if /v1/chat/completions returns a 400 directing them there.
RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions"
)
# Claude reuses a cached prompt prefix only where a request marks one
# (marked()); other models cache on their own.
CACHE_MARK = "claude" in MODEL.lower()
COMPACT_AT_TOKENS = int(os.environ.get("COMPACT_AT_TOKENS", "150000"))
# ple-harness: one deep trim instead of many shallow ones, since after each the
# endpoint reads everything behind the first change again, uncached. A trim cuts
# old tool results until the prompt is at COMPACT_TO of the threshold. If that
# would still leave more than NOTES_ABOVE of it, the model writes notes, which
# replace the older turns.
COMPACT_TO = float(os.environ.get("COMPACT_TO", "0.5") or 0.5)
NOTES_ABOVE = max(0.65, COMPACT_TO)
# characters of produced files the reviewer gets, and of tool results it may
# collect: about half of the context the agent itself may use
REVIEW_CHARS = min(60_000, COMPACT_AT_TOKENS)
AUDIT_CHARS = min(400_000, COMPACT_AT_TOKENS * 2)
# characters shown of one tool result: about a tenth of the context at most. A
# slow model needs minutes to read a long one, so dev runs set less.
TOOL_RESULT_CHARS = int(
    os.environ.get("TOOL_RESULT_CHARS") or 0
) or min(30_000, COMPACT_AT_TOKENS * 2 // 5)
# MCP tools are offered as functions up to this many characters of JSON in all
DIRECT_MCP_CHARS = 40_000
# how long the task's applications may take to start, or to come back, and how
# long the harness waits for one that answers but offers no tools
APPS_START_SEC = 300
NO_TOOLS_SEC = 60
# longest call of an application: the most that the evaluator allows
APP_CALL_SEC = 600
# limits of the survey of what the applications hold: its time, that of one
# call, the lists asked for, the records of one list and of all that are read,
# and the characters of the lists that the agent is shown
SURVEY_SEC = 360
SURVEY_CALL_SEC = 30
SURVEY_AT_ONCE = 6  # calls that run together; the evaluator allows 8
SURVEY_LISTS = 40
SURVEY_ROWS = 200
SURVEY_FOLDERS = 100
SURVEY_RECORDS = 400
SURVEY_CHARS = min(20_000, COMPACT_AT_TOKENS // 5)
SURVEY_COMMENT_CHARS = 400  # shown of each comment
APP_RECORDS = "/tmp/app_records"  # one text file per record goes there
# where answers of the applications go that are no text or too long to show
APP_RESULTS = "/tmp/app_results"
# images shown of one application's answer
APP_IMAGES = 4
# functions one request may offer (OpenAI's limit), the built-in four included
MAX_TOOLS = 128
# the newest tool results stay whole while cutting older ones makes enough room
KEEP_RECENT_RESULTS = 4
# a cut tool result keeps CUT_TO characters; shorter ones than CUT_ABOVE stay
CUT_ABOVE = 600
CUT_TO = 400
CUT_NOTE = (
    "\n[... removed to save context; run the tool again if needed ...]"
)
FINISH_MARGIN_SEC = 180
RETRY_WAITS = (5, 15, 30, 60, 120)
# ple-harness: after RETRY_WAITS, keep retrying rate limits, overloads and
# dropped connections every RETRY_WAITS[-1] seconds (or the server's
# Retry-After, up to RETRY_AFTER_MAX), so that a busy shared gateway does not
# end the task. The evaluator runs a task again only if it failed before the
# model wrote anything: until then the harness gives up after 30 minutes of
# waiting, and later not before the task's time ends. RETRY_PATIENCE_SEC sets
# one limit for both.
RETRY_PATIENCE_SEC = os.environ.get("RETRY_PATIENCE_SEC", "")
RETRY_AFTER_MAX = 600
# time without an answer after which a short question shows whether the
# endpoint is down or only fails on this conversation, which then goes on in a
# new one; both this and the next count the failed calls too
STUCK_SEC = 600
STUCK_CALLS = 3
# time after which a failing reviewer's or notes call is given up
ASK_PATIENCE_SEC = 1800
# empty replies in a row that end a task without an answer
EMPTY_TURNS = 5
# new conversations a task may start after the endpoint refused the old one
RESTARTS = 2
# ple-harness: an optional cap, in seconds, on the task's own time limit, for
# dev runs on machines that stop a job sooner (GitHub Actions: 6 hours a job,
# image builds and grading included). 0 keeps the task's limit.
TIME_LIMIT_SEC = int(os.environ.get("TIME_LIMIT_SEC", "0") or 0)
# How endpoints word an error saying the conversation no longer fits (xAI's:
# "maximum prompt length is N but the request contains M tokens"). OpenAI's
# error for too many tools ("'tools': array too long") does not match.
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
# The context window and the prompt's share of it, as vLLM, OpenAI, Anthropic,
# Gemini and xAI word them in such an error.
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens",
    re.I,
)
MIN_OUTPUT = 1024  # the fewest output tokens to ask for
# characters an unread tool result keeps, however full the context
UNREAD_KEEP = 600
# tokens left free in the window, since tokenizers count a little differently
CONTEXT_MARGIN = 1024
# How endpoints word an error refusing a parameter or value outright, unlike one
# that names a smaller maximum.
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)"
    r"|extra (inputs|fields)|unexpected",
    re.I,
)
# The standard fields of a streamed tool call, of its function, and of a reply's
# delta. Any other field an endpoint sends goes back with the message: Gemini
# refuses a tool call without its thought signature, which comes in the call's
# extra_content.
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

client = openai.AsyncOpenAI(
    base_url=os.environ.get("MODEL_BASE_URL"),
    api_key=os.environ.get("MODEL_API_KEY") or "none",
    max_retries=0,
    # a model that hides its thinking may send nothing while it thinks
    timeout=1200,
)

SYSTEM = """You are an expert engineer working on a task in a Linux container. Your tools act inside it: bash (it \
starts in {workdir}), read_file, write_file and edit_file. The container has no internet access.{mcp}

How to work:
- Read the whole task, then look at the files you were given before choosing an approach.
- Work in small, verified steps. Compute numbers with code rather than by hand, and check units.
- When the task says how the result is checked (a time limit, a format, a test), check it that way yourself.
- Write each deliverable exactly where, under the name and in the format the task asks for. Write it early, then \
improve it.
- Produce office and binary formats (docx, xlsx, pdf, ...) with code, such as python3 and the libraries in the \
container, so they are real files of that format.
- Before you finish, open every deliverable again and check that it is complete and readable.
- You have about {minutes} minutes in total; the time left is shown after the results of your tools.

When the work is done, answer without calling a tool: a short summary of what you delivered (the path of each file) \
and the key results. That answer is graded together with your files."""

ENG_SYSTEM = """You are a senior licensed engineer (structural, civil, electrical and mechanical) doing a real \
project task in a Linux container. Your tools act inside it: bash (it starts in {workdir}), read_file, write_file and \
edit_file{doc_tools}. The container has no internet access.{mcp}

Work the way a careful engineer of record would:
1. Scope. Read the whole task. Record in your notes every deliverable it asks for (exact path, file name, format) \
and every question, decision, constraint and number it asks for. If it says how the work is judged, add each of those \
rules, first of all what forfeits credit. This list is your checklist.
2. Investigate. Survey the project files before deciding anything, and read the governing documents (specifications, \
standards, approval conditions, review comments, drawings, schedules, correspondence) that bear on each checklist \
item. The project's own documents override general knowledge and generic code values. Watch for revisions and \
supersessions (Rev A vs Rev B, superseded folders, later e-mails or addenda that change an earlier requirement) and \
use the governing one. Drawings carry information in callouts, notes, schedules and title blocks: look at the sheet \
itself when its text layer is thin.
3. Calculate. Do every calculation in code (python3), never in your head. Carry units explicitly and convert with \
care (kip/kN, psf/kPa, ft/m, kcmil/mm2, degF/degC, gpm/L/s). Note the document, clause or table each input comes \
from. Use every load, factor, allowance and limit the governing documents give for that calculation, or say why one \
does not apply: an input that is listed but never enters the arithmetic is a common mistake. Work out each value for \
the case it is defined for (a load combination, a stage, what is there now and what comes later), and use the inputs of \
that case in every step of the calculation, not only in the last one. Where the documents are silent, state the \
assumption and choose the conservative one.
4. Check hard constraints. Safety and feasibility limits (capacities, clearances, clashes, code minimums, ampacity, \
voltage drop, drift, settlement, setbacks, required counts) are pass/fail: a design that breaks one is worth far \
less than a plainer design that meets them all. Write one script that checks every item against every limit, and run \
it on the files you deliver, not on values in memory. Then, if the task asks for the cheapest, lightest, shortest or \
smallest design, optimize for real: a design that merely complies is not the answer. Search the options with code \
(enumerate the discrete choices, or use a solver), keep every limit in the search, and stop when nothing cheaper is \
feasible or you can show how close you are to a lower bound.
5. Deliver. Write each deliverable exactly where, under the name and in the format the task asks for. Write a \
first complete version early, then improve it. Give definite answers and decisions (approve or reject, pass or fail, \
the number, the option chosen) with the basis for each: reviewers grade conclusions, not hedges. Produce Office files \
(docx, xlsx, pptx) and PDFs as real files of that format. Do not make up names, signatures, stamps or licence \
numbers: leave a signature line blank unless the documents say who signs. If the task asks you to send an e-mail, update a tracker, \
open a work package or file a record, do it with the task's own tools: a file describing it does not count. An action \
that reported success is done, even if no list shows it: do not send or create anything twice, and never send or create a test: it reaches real people.
6. Keep the project clean. Put scratch scripts and intermediate files in /tmp/work, not in the project folders: \
whatever you leave in the project and output folders is handed to the reviewer.
7. Verify before you finish: reopen every deliverable, check it against your checklist, recompute the key numbers \
a second way, and fix what is wrong. If the task says how the result is checked (a test, a program that is run, a time \
limit, a format), check it that way yourself.

You have about {minutes} minutes in total; the time left is shown after the results of your tools. Do not stop \
early: a complete, checked deliverable is worth much more than a fast one.

When the work is done, answer without calling a tool: a short report a reviewer can read on its own: each \
deliverable's path, the key results and decisions with their basis, and any assumptions or open items. That answer \
is graded together with your files."""

DOC_TOOLS_NOTE = """, read_document (PDF, Word, Excel, PowerPoint and e-mail files as text; DXF drawings and IFC \
models as tables, so try it before you write a parser), search_documents (find a word, tag, clause or value across all \
project documents), write_office (real .docx and .xlsx files from Markdown or rows) and notes (your checklist and \
findings, kept when old turns are removed){vision}"""

VISION_NOTE = """, and view_pages, which shows PDF pages or images as pictures (crop to zoom into part of a \
drawing)"""

OVERVIEW = """

<workspace_overview note="gathered by the harness before you started">
{overview}
</workspace_overview>"""

APPS_NOTE = """

<task_applications note="what the task's own applications held at the start, listed by the harness. This is part of \
the project's record: a comment or an entry here may change what a project file says. Where a list names a folder, each \
record's full text is there; search_documents covers these texts too. To change a record, use the application's own \
tools">
{lists}
</task_applications>"""

VERIFY_PROMPT = """Before you finish, check your work as the engineer who has to sign it would.

The harness looked at the paths the task names (size in bytes, and whether the file changed during this task):
{paths}

Files created or changed in the project folders during this task:
{changed}
{calls}{checks}{coverage}{review}
1. Go through the task statement (repeated below) and your checklist. For each deliverable: is it at the exact path, \
with the exact name and format? Open it (read_document for Office and PDF files) and confirm it is complete: no \
placeholders or TODOs, no missing sections, every question answered with a definite value or decision and its basis.
2. Recompute the key numbers a second way (an independent method, a hand check of one case, units and orders of \
magnitude) and check every hard constraint with code. Go down the inputs the governing documents give and confirm \
that each one entered the calculation.
3. Remove scratch files you left in the project or output folders.
4. Fix every problem you find. Then reply with your final report (no tool call).

Task statement:
<task>
{instruction}
</task>"""

CALLS_NOTE = """
Your calls that may have changed something in the task's own applications, in order:
{calls}
Check that every action the task asks for there (send, reply, log, open, close, file, update) is among them, succeeded, \
and has the right content. To correct one, change the record you made rather than adding a second, and remove a \
duplicate.
"""

NO_CALLS_NOTE = """
None of your calls has changed anything in the task's own applications. If the task asks for an action there (send, \
reply, log, open, close, file, update), it has not been done.
"""

CHECKS_NOTE = """
The harness opened the produced files itself and found:
{problems}
"""

ABSENT_NOTE = """
File names in the task statement that no produced file and no file inside a produced archive has (skip any that is only \
an example or an input): {names}
"""

COVERAGE_NOTE = """
Never opened by name during this task (open the ones that could change a requirement or a result; ignore the rest):
{items}
"""

GATE_PROMPT = """The harness opened the deliverables and they are not usable yet:
{problems}
Fix this, open each file again to confirm, and then repeat your final report (no tool call)."""

SWEEP_NOTE = """

<possible_changes note="lines found by a word search of the project documents, before you started; some are irrelevant \
and some changes are worded differently, so read them in context and search for more">
{lines}
</possible_changes>"""

REVIEW_NOTE = """
An independent checking engineer who saw the task statement, the text of your files and {seen} reported:
<review>
{review}
</review>
Weigh each point against the documents; fix the ones that are right.
{second}"""

# what the reviewer's first message says when it looks at the corrections
BACKCHECK_NOTE = """

This is the second check. The first one listed the defects below, and the engineer has revised the files since. Check \
first that each of them is resolved in the files, or was not a defect, and that the changes broke nothing else. Report \
only what is wrong now.
<first_check>
{findings}
</first_check>"""

BACKCHECK_PROMPT = """The checking engineer looked at your revised files once more and reported:
<review>
{review}
</review>
Weigh each point against the documents and fix the ones that are right, without disturbing what is already right. Open \
every file you change again to confirm it. Then reply with your final report (no tool call)."""

REVIEWER_SYSTEM = """You are a meticulous checking engineer. A colleague produced the files below for the task \
below; you see the task statement, the text of their files and their summary, but not the project's source \
documents. List concrete defects only: missing deliverables or sections, a wrong file name, format or location, \
questions left unanswered or answered without a definite value or decision, numbers that look wrong (say why), unit \
errors, violated constraints, internal inconsistencies between files, placeholders. Be specific (file, section, \
value). Do not praise and do not restate the task. If nothing is wrong, answer "No defects found." and nothing else. \
Stay under 400 words."""

AUDITOR_SYSTEM = """You are the independent checking engineer for a project deliverable. A colleague did the task \
below. You see the task statement, the text of their files and their summary, and you can open and search the \
project's documents{eyes}{code}.{apps} Do not trust the summary. Work from the requirements to the files:
1. List what the task and the governing documents require of each deliverable: contents, format, limits, the \
objective, and the rules by which the task says it is judged. Search for changes (addenda, revisions, supersessions, \
e-mails) and use the governing value.
2. Check the files against that list. Recompute the numbers the conclusion rests on from the source values{own}, and \
check that every load, factor and allowance the documents give for them was used, not just listed. Read again how the \
documents define each result, word by word: for which case, loads and parts, and whether every step used those.{look}{test}
You have few turns, so ask for several documents or searches at once, and only what you need.

Then answer without calling a tool. List concrete defects only, the most serious first: a broken hard limit, a \
superseded or misread input, a missing deliverable, section or answer, a wrong name, format, unit or number, files \
that contradict each other. For each give the file, what is wrong, the correct value, and the document and clause or \
page that shows it. Say "unsure" where you could not confirm something. Work done inside the task's own applications \
shows only as calls, where the first message lists them: compare these with the actions the task asks for. No praise. \
If nothing is wrong, answer "No defects found." and nothing else. Stay under 500 words."""

# with AUDIT_BLIND: the end of the auditor's first message, and its second one
BLIND_NOTE = """

You will see what is in the engineer's files in the next message:
{paths}
Do not open them yet. First form your own view from the project's documents, so that theirs does not steer yours. \
Find the governing value of every input that the result depends on (search for what changed it: addenda, revisions, \
e-mails, comments), what is in scope and what is not, and every limit that applies. Then work out the results that \
the conclusion rests on. Answer without calling a tool: the governing values with their sources, the limits, and your \
results."""

COMPARE_NOTE = """

Now compare all of this with your own values and results, and check it against the task as your instructions say. \
Where the two differ, find out who is right before you report a defect. Report the defects only, not your own \
results."""

# what the auditor's instructions add if it can look at pictures
AUDIT_EYES = {
    "eyes": ", look at pages, drawings and photos (view_pages)",
    "look": (
        " Where a value was read off a drawing, look at that part of the drawing"
        " yourself."
    ),
}
IMAGE_ERROR = re.compile(r"image|multi-?modal|(?<![a-z])vision", re.I)

NO_DEFECTS = re.compile(r"\W*no (?:further |remaining |other )?defects\b", re.I)
# the same as a sentence of its own, after a summary of what was checked
NONE_FOUND = re.compile(
    r"(?:^|[.:;*]\s*|\n\W*)no defects (?:were )?found\W*(?:[.*]|\n|$)", re.I
)
# signs that the summary around it still reports something
DOUBT = re.compile(
    r"\b(?:however|except|although|otherwise|unsure|unconfirmed|unverified"
    r"|(?:could|can|did) ?not|can't|couldn't|unable|should|minor|missing|wrong"
    r"|incorrect|mismatch|instead of)\b",
    re.I,
)
LISTED = re.compile(r"^\W*\d+[.)]\W", re.M)

# the end of the auditor's first message when a second engineer did the task too
SECOND_NOTE = """

A second engineer did the same task alone, in a copy of the project, without seeing any of the above. Their files:
{files}

Their summary:
{summary}

Check the first engineer's files as your instructions say, and use the second set to find what is wrong in them. Go \
through the two item by item: every value, decision, finding and file that the task asks for. Where they differ, settle \
it from the project's documents or with a calculation of your own: either can be right, or neither. Agreement proves \
nothing, since both can have missed the same thing. Report as a defect of the first engineer's files each point that the \
second has right and the first has wrong, and each thing that the task or the documents ask for and only the second has. \
Leave out differences of wording, and of judgement where the documents allow both. Only the first engineer's files get \
delivered. With two sets to compare you may use up to 900 words."""

# what the agent is told of them, after the auditor's findings
SECOND_FILES = """
The checking engineer compared your files with those of a second engineer, who did the same task alone in a copy of the \
project. Their files are not delivered, but you may open them where a point above refers to one:
{files}
Check what you take over from them as if it were your own.
"""

# the end of the second engineer's own system prompt
SECOND_PLACE = """

You work in a copy of the project folders: what the project's documents call {roots} is under {home} here. Read and \
write only there."""

SECOND_APPS = """ You cannot change anything in the task's own applications. Where the task asks for an action there \
(send, reply, log, open, close, file, update), write in your final report exactly what you would do, with the full \
text."""

# what the auditor's prompt says of applications that hold something
AUDIT_APPS = """ mcp_call lets you look into the task's own applications, with these tools only: {names}. Their \
records are part of the project's record, and what the engineer cites from one of them is found there, not in a file. \
Look at every record that the engineer's calls made or changed."""

# what the auditor's prompt says when it may run code, else nothing
AUDIT_CODE = {
    "code": ", and run code in the project's container",
    "own": " with your own code, before you compare them with theirs",
    "test": (
        " Then run one script on the delivered files themselves that tests every"
        " hard limit and every required item."
    ),
}

DELIVERABLE_NUDGE = (
    "[harness] {gone}{missing} A missing deliverable scores nothing, while a"
    " first version can score and can be improved. In your next steps, write a"
    " complete first version of every file the task asks for, from what you"
    " know now, and state the assumptions you had to make. Then use the time"
    " left to check and improve it."
)

# asked for at the end of an investigation that has produced no file
DRAFT_NOTES_PROMPT = """[harness] {gone:.0%} of the time is gone, and nothing \
that can be graded exists. {missing} The investigation ends here. This \
conversation will be removed, and you will write a first version of every \
deliverable from the notes that you write now. Do not call a tool. Write down:
1. Each file to deliver: its exact path, name and format, and everything the \
task wants in it (sections, sheets, objects, fields, answers).
2. The values that go into it, with their units and sources. For each one you \
do not have, the assumption you will use, and for each calculation that does \
not work yet, a simpler method that gives an answer.
3. The commands and code that worked, the paths of scripts to reuse, and what \
failed, so that you do not try it again.
Be specific: whatever you leave out is gone."""

DRAFT_PROMPT = """[harness] {gone:.0%} of the time is gone, and nothing that \
can be graded exists yet. {missing} A task without files scores nothing. A \
plain first version scores, and it can be improved. So the investigation is \
over, and your notes replace the conversation so far:

<notes>
{notes}
</notes>

Files created or changed so far, scratch files included:
{files}

Write the first version now:
- In your next call, write every file the task asks for (one script may produce \
them all). Use what the notes hold. Where a value is missing, assume one and say \
so in the deliverable. Where a calculation does not work, use a simpler one.
- Until every file exists, read no more project documents, and build no tools \
of your own.
- Each file must be complete in form: every part and every answer the task asks \
for. Open it once to see that it is valid.
After that, use the time left{time} to check it against the task and to improve \
it, the weakest part first."""

DRAFT_NUDGE = (
    "[harness] {turns} steps after you were told to write the first version, it"
    " is still not there. {missing} Write it in your next call, as simply as"
    " you have to: a valid file of the right name with the main results is"
    " worth more than anything you could still find out."
)

DRAFT_DONE = (
    "[harness] A first version exists now. {missing}Keep it valid from here on."
    " Go through the task statement item by item, compare it with the files, and"
    " fix what is missing or wrong, the most important first{time}."
)

CAD_HINT = (
    "\n[harness] read_document(path={path!r}) lists a {kind} file as tables in"
    " one call, so you need no parser of your own."
)

LAST_CALL_PROMPT = (
    "[harness] The time is nearly used up (about {minutes} min left). Stop"
    " exploring. Make sure every file the task asks for is written, complete"
    " and at the right path, then reply with your final report (no tool call)."
)

BUDGET_PROMPT = (
    "The step budget for this task is nearly used up. In the next few steps,"
    " make sure every deliverable is written, complete and at the right path,"
    " then reply with your final report (no tool call)."
)

EMPTY_PROMPT = (
    "Your last reply was empty: neither text nor a tool call came through."
    " Continue the task. If a tool call was lost, make it again with shorter"
    " arguments, for example by writing a long file in parts. When the task is"
    " done, answer with your summary of the deliverables."
)

# after a reply that was all thinking. An endpoint may show its thinking: the end
# of it is given back then
THOUGHT_PROMPT = (
    "Your last reply used all of its {limit} output tokens for thinking and was"
    " cut off before any text or tool call, so nothing was done. Do not work"
    " everything out in one reply. Take one step now: call a tool that settles"
    " the next open point, or write down what you have so far, in a file or as"
    " notes, and go on from there."
)
THOUGHT_CHARS = 6000

RESTART_PROMPT = """[harness] The model endpoint refused the conversation so far, so it goes on in this new one. \
Nothing in the container is lost.

Files created or changed so far:
{files}

Your notes:
{notes}
{steps}
Go on from there: look at the files that exist, write what is missing, check it, and then give your final report."""

# files(): the files of a folder with their sizes; roots(): the folders that may
# hold the project, each once
FILES_SCRIPT = r"""
files() {
  if find / -maxdepth 0 -printf '' >/dev/null 2>&1; then
    find "$1" -xdev \( -name .git -o -name node_modules -o -name __pycache__ -o -name .apps_data \
      -o -path /app/tools \) -prune -o -type f -printf '%s\t%p\n' 2>/dev/null
  else
    find "$1" -xdev \( -name .git -o -name node_modules -o -name __pycache__ -o -name .apps_data \
      -o -path /app/tools \) -prune -o -type f -print 2>/dev/null
  fi
}
roots() {
  seen=""
  for root in "$(pwd)" /app /filesystem /workdir /workspace /data /output; do
    [ -d "$root" ] || continue
    real=$(cd "$root" && pwd -P)
    case " $seen " in *" $real "*) continue;; esac
    seen="$seen $real"
    echo "$root"
  done
}
"""

PROBE_SCRIPT = (
    r"""
set +e
echo "EPOCH=$(date +%s)"
touch /tmp/.harness_t0 2>/dev/null
echo "user: $(id -un 2>/dev/null) | workdir: $(pwd) | date: $(date -u +%Y-%m-%dT%H:%MZ)"
mkdir -p /tmp/work 2>/dev/null && echo "scratch dir: /tmp/work"
printf 'commands:'
for t in python3 pip3 soffice libreoffice pdftotext pdftoppm pdfinfo qpdf gs magick convert \
  node java ifcconvert IfcConvert freecadcmd FreeCADCmd sqlite3 jq zip unzip git gcc; do
  command -v "$t" >/dev/null 2>&1 && printf ' %s' "$t"
done
echo
if command -v python3 >/dev/null 2>&1; then
python3 - <<'PY' 2>/dev/null
import importlib.util, sys
mods = ("numpy scipy pandas sympy matplotlib openpyxl xlsxwriter docx pptx pypdf PyPDF2 "
        "pdfplumber fitz pypdfium2 reportlab fpdf ifcopenshell shapely trimesh networkx "
        "ezdxf cadquery FreeCAD pint CoolProp handcalcs pulp ortools cvxpy").split()
have = [m for m in mods if importlib.util.find_spec(m)]
names = " ".join(have).replace("ezdxf", "ezdxf (a drawing is written with doc.saveas(path))")
print("python", sys.version.split()[0], "modules:", names or "(none of the usual)")
PY
fi
"""
    + FILES_SCRIPT
    + r"""
roots | while IFS= read -r root; do
  total=$(files "$root" | wc -l | tr -d ' ')
  echo
  echo "== files under $root ($total; size in bytes, then path)"
  files "$root" | sort -t "$(printf '\t')" -k2 | head -n 350
  [ "$total" -gt 350 ] && echo "... ($((total - 350)) more; list them with find)"
done
[ -d /app/tools ] && echo && echo "(/app/tools holds the task applications' internals; use the task's own tools)"
"""
)
# copies the folders that may hold the project, and prints them. What cannot be
# copied would be missing without a word, so that ends it.
SECOND_SCRIPT = FILES_SCRIPT + r"""
copy() {
  find "$1" -xdev \( -name .git -o -name node_modules -o -name __pycache__ -o -name .apps_data \
    -o -path /app/tools \) -prune -o -type d -exec sh -c 'for p; do mkdir -p "$0$p" || exit 1; done' "$to" {} + &&
  find "$1" -xdev \( -name .git -o -name node_modules -o -name __pycache__ -o -name .apps_data \
    -o -path /app/tools \) -prune -o \( -type f -o -type l \) \
    -exec sh -c 'for p; do cp -pP "$p" "$0$p" || exit 1; done' "$to" {} +
}
rm -rf "$to"; mkdir -p "$to/work" || exit 1
roots | while IFS= read -r root; do
  [ "$root" = / ] || { copy "$root" 2>&1 && echo "$root"; } || exit 1
done
"""
# the whole list, when the probe had to cut one: an answer holds 100 KB
ALL_FILES = "/tmp/.harness_files"
ALL_FILES_SCRIPT = f"""{FILES_SCRIPT}
roots | while IFS= read -r root; do files "$root"; done | head -n 20000 > {ALL_FILES}
"""

MCP_FILES = """ Where one of them takes a file's \
content as an argument, pass "@file_base64:/absolute/path" (or "@file_text:/absolute/path") as the whole value instead \
of typing the content: the harness puts the file in."""

MCP_DIRECT = """

The task also offers its own tools (the functions named <server>__<tool>).""" + MCP_FILES

MCP_CATALOG = """

The task also offers its own tools, listed below by server. Call mcp_find to see a tool's parameters, then mcp_call \
to run it.""" + MCP_FILES + """
{catalog}"""

SUMMARY_PROMPT = """The conversation is getting long, so the earlier turns will be removed. Do not call a tool. Write \
notes that let you continue without them:
- what the task requires;
- what you found in the files: every requirement, limit, factor, dimension and number you still need, with its unit and \
the document, clause, table or sheet it comes from, and which revision governs;
- how to get at the data: the commands and code that worked, and what failed;
- every file you created or changed, with its path and state;
- the results and decisions so far, and what remains to do.
Be specific: whatever you leave out has to be read again."""


def tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: List of required parameter names.
    **properties: Parameter JSON Schema definitions keyed by parameter name.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command in the task container and return its exit code and"
        " output. Each call starts a new shell in the working directory: only"
        " files persist between calls.",
        ["command"],
        command={"type": "string"},
        timeout_sec={
            "type": "integer",
            "description": (
                "Stop the command after this many seconds (default 120)."
            ),
        },
    ),
    tool(
        "read_file",
        "Read a text file from the task container.",
        ["path"],
        path={"type": "string"},
    ),
    tool(
        "write_file",
        "Create or overwrite a file in the task container; parent directories"
        " are created.",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={
            "type": "boolean",
            "description": (
                "Add to the end of the file instead (write a large file in"
                " parts)."
            ),
        },
    ),
    tool(
        "edit_file",
        "Replace exact text in a file. old_text must occur exactly once unless"
        " replace_all is true.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]
MCP_TOOLS = [
    tool(
        "mcp_find",
        "Show the description and parameters of the task's own tools that match"
        " a query.",
        ["query"],
        query={
            "type": "string",
            "description": "A tool name, or words describing what you need.",
        },
    ),
    tool(
        "mcp_call",
        "Run one of the task's own tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
    ),
]
DOC_TOOL_DEFS = [
    tool(
        "read_document",
        "Read a file from the task container as text: PDF (page by page, the"
        " first 40 pages unless you pass pages), Word .docx, Excel .xlsx (sheet"
        " by sheet, with row numbers), PowerPoint .pptx, e-mail .eml with its"
        " attachments, or any text file. It also shows what python-docx,"
        " openpyxl and pdftotext leave out: tracked changes, comments, PDF"
        " markups, clause numbers, struck-out text, and hidden rows and sheets."
        " A PDF's tables come row by row (| a | b |), its scripts as z_b and"
        " 10^-6."
        " A DXF drawing comes"
        " as tables by layer: texts, dimensions, blocks, closed outlines with"
        " their areas, lines and circles. An IFC model comes as tables by"
        " element type: section, end points, extents, storey and material,"
        " after its storeys and grid axes. A .zip lists its files and shows"
        " the start of each.",
        ["path"],
        path={"type": "string"},
        pages={
            "type": "string",
            "description": "PDF pages to read, e.g. '1-5,9'.",
        },
        sheet={
            "type": "string",
            "description": (
                "Read only this sheet of a workbook, this layer of a DXF"
                " drawing, this element type of an IFC model (e.g. IfcBeam,"
                " with its property sets), or this file of a .zip or an .eml."
            ),
        },
        max_rows={
            "type": "integer",
            "description": (
                "Workbook, DXF or IFC: rows shown per table (default 400)."
            ),
        },
        formulas={
            "type": "boolean",
            "description": "Workbook: show formulas instead of saved values.",
        },
        offset={
            "type": "integer",
            "description": (
                "Skip this many characters of the text (to read past a cut)."
            ),
        },
    ),
    tool(
        "write_office",
        "Create a real Office file in the task container: a .docx from"
        " Markdown (# headings, paragraphs, - and 1. lists, | pipe | tables |,"
        " **bold**, ``` code), or an .xlsx from rows (cells starting"
        " with '=' are formulas). Use it when the container lacks python-docx"
        " or openpyxl, or for a clean memo or schedule.",
        ["path", "content"],
        path={
            "type": "string",
            "description": "Destination ending in .docx or .xlsx.",
        },
        content={
            "type": "string",
            "description": (
                'For .docx: Markdown. For .xlsx: JSON {"sheets": [{"name":'
                ' "...", "rows": [["header", ...], [1, 2, "=A2*B2"]]}]}, or'
                " CSV text for a single sheet."
            ),
        },
    ),
    tool(
        "notes",
        "Your working notes: the deliverables checklist, key findings with"
        " their sources, decisions and open items. Unlike the conversation,"
        " they are kept in full when old turns are removed to save context."
        " 'add' appends text, 'set' replaces all notes, 'show' returns them.",
        ["action"],
        action={"type": "string", "enum": ["add", "set", "show"]},
        text={"type": "string"},
    ),
]


def audit_bash(folder: str) -> dict[str, Any]:
  """The auditor's shell, which starts in `folder`."""
  return tool(
      "bash",
      f"Run a command in the project's container, starting in {folder}: python3"
      " to recompute numbers, or a script that tests the delivered files against"
      f" the limits. Write only under {folder}; changes to the delivered files"
      " are undone.",
      ["command"],
      command={"type": "string"},
      timeout_sec={"type": "integer", "description": "Default 120."},
  )


SEARCH_TOOL = tool(
    "search_documents",
    "Search the text of all the project's documents at once (PDF, Word, Excel,"
    " PowerPoint, e-mail, text, and the labels in DXF drawings) and get the"
    " matching lines with their file and"
    " page or sheet. Use it to find every place that mentions a tag, a clause,"
    " a material or a limit, and to look for revisions that change it. Scanned"
    " pages and drawings without a text layer are not covered.",
    ["query"],
    query={
        "type": "string",
        "description": (
            "Words or a regular expression, matched ignoring case within a"
            " line, or in a PDF, an e-mail and plain text also over a line's"
            " end, e.g. 'allowable bearing|bearing pressure'."
        ),
    },
)
DOC_TOOL_DEFS.append(SEARCH_TOOL)
VIEW_TOOL = tool(
    "view_pages",
    "Look at PDF pages, an image file or the pictures inside an Office file, to"
    " read drawings, diagrams, markups, stamps and tables that text extraction"
    " misses. Up to 4 pages per call. crop zooms into part of the page: [x0, y0, x1, y1] as"
    " fractions of its width and height from the top left, e.g. [0.5, 0.5, 1,"
    " 1] is the bottom-right quarter (often the title block).",
    ["path"],
    path={"type": "string"},
    pages={
        "type": "string",
        "description": (
            "PDF pages, e.g. '3' or '1-2' (default the first); for an Office"
            " file, the numbers of its pictures."
        ),
    },
    crop={
        "type": "array",
        "items": {"type": "number"},
        "description": "[x0, y0, x1, y1], each from 0 to 1.",
    },
)
# Absolute paths a task statement names, deliverables among them
PATH_RE = re.compile(
    r"(?<![\w./-])(/(?:app|filesystem|workdir|workspace|data|outputs?"
    r"|home|mnt|srv|project|task)\b(?:/[^\s`'\"<>()\[\]{},;|*]*)?)"
)
# and files in an output folder it names by a relative path
OUTPUT_RE = re.compile(
    r"(?<![\w./-])(?:\./)?((?:outputs?|deliverables?|results?|submission)"
    r"/[\w./-]*\w\.\w{1,5})(?![\w/])"
)


# and any file name with one of the usual types
NAME_RE = re.compile(
    r"(?<![\w./*-])((?:[\w.-]+/|/)*[\w-][\w.-]*\.(?:xlsx|xlsm|csv|tsv|dxf|dwg"
    r"|ifc|pdf|docx|pptx|md|txt|html|json|xml|ya?ml|py|zip|png|svg|eml|msg))"
    r"(?![\w-])",
    re.I,
)


# a text that a shell command writes: cat > notes.md << 'EOF' ... EOF
WRITTEN = re.compile(
    r"\bcat\s*(?:>>?\s*(?P<to>\S+)\s*)?<<-?\s*(?P<q>['\"]?)(?P<end>\w+)(?P=q)"
    r"(?:\s*>>?\s*(?P<into>\S+))?[^\n]*\n.*?\n\s*(?P=end)\b",
    re.S,
)
PLAIN_EXT = {".md", ".txt", ".csv", ".json", ".html", ".docx", ".xlsx"}


def reads(name: str, args: dict[str, Any]) -> dict[str, Any]:
  """Returns the part of a tool call by which the agent may have read a file.

  A text it writes can name a file it never opened, for instance in a list of
  the project's files. A script it writes opens the files it names.
  """
  if name == "notes":
    return {}
  if name in ("write_file", "edit_file", "write_office"):
    path = str(args.get("path"))
    return {"path": path} if engtools.ext(path) in PLAIN_EXT else args
  if name == "bash":
    return {"command": WRITTEN.sub(
        lambda m: "" if engtools.ext(m["to"] or m["into"] or "") in PLAIN_EXT
        else m[0],
        str(args.get("command")),
    )}
  return args


def retry_after(error: BaseException) -> float:
  """Returns the seconds a failed response's Retry-After header asks for, or 0.

  Args:
    error: The exception a model call raised.
  """
  response = getattr(error, "response", None)
  headers = getattr(response, "headers", None)
  value = headers.get("retry-after") if headers is not None else None
  try:
    return max(0.0, float(value)) if value else 0.0
  except ValueError:  # an HTTP date: wait the default instead
    return 0.0


def named_paths(instruction: str) -> list[str]:
  """Returns the absolute paths a task statement names, in order, deduplicated.

  These are the paths in the usual project folders, and those of files with one
  of the usual types anywhere else.

  Args:
    instruction: The task statement.

  Returns:
    Up to 40 paths, with trailing punctuation removed.
  """
  out: list[str] = []
  found = [(m.start(), m.group(1)) for m in PATH_RE.finditer(instruction)] + [
      (m.start(), m.group(1))
      for m in NAME_RE.finditer(instruction)
      if re.match(r"/[^/]", m.group(1))  # and not the end of a web address
  ]
  for _, p in sorted(found):
    p = p.rstrip(".:!?")
    if p.count("/") >= 2 and p not in out:
      out.append(p)
  return out[:40]


def named_files(instruction: str) -> list[str]:
  """Returns the names of all files that a task statement mentions."""
  names = (posixpath.basename(m) for m in NAME_RE.findall(instruction))
  return list(dict.fromkeys(names))[:100]


def named_outputs(instruction: str) -> list[str]:
  """Returns the relative paths of output files that a task statement names."""
  return list(dict.fromkeys(OUTPUT_RE.findall(instruction)))[:20]


def moved(text: str, roots: list[str]) -> str:
  """Rewrites the paths in `text` that lie under `roots` to those of the copy."""
  if not roots:
    return text
  names = "|".join(re.escape(r) for r in sorted(roots, key=len, reverse=True))
  return re.sub(
      rf"(?<![\w./-])(?!/app/tools\b)(?=(?:{names})(?![\w-]))", SECOND_DIR, text
  )


READER = reader.Reader()


async def convert(fn: Any, *args: Any) -> Any:
  """Runs a function of engtools or checks; any failure becomes a ValueError.

  It runs in a process of its own (reader.py), or in a thread if there can be
  none. The model should see a damaged or enormous document as a tool error,
  not have it end the task.
  """
  try:
    return await READER.call(fn, *args)
  except OSError:
    pass
  try:
    return await asyncio.to_thread(fn, *args)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    raise ValueError(f"{type(exc).__name__}: {exc}"[:500]) from exc


async def run_python(
    limit: float, *args: str
) -> tuple[int | None, bytes, bytes]:
  """Runs a Python file of the harness in a process of its own.

  Args:
    limit: Seconds after which it is stopped.
    *args: The file and its arguments.

  Returns:
    (exit code, or None if it was stopped or did not start; stdout; stderr).
  """
  try:
    proc = await asyncio.create_subprocess_exec(
        sys.executable, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        # numpy would reserve memory for a thread per CPU of the host, which can
        # exceed the limit these processes set themselves
        env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
    )
  except OSError as exc:
    return None, b"", str(exc).encode()
  try:
    out, err = await asyncio.wait_for(proc.communicate(), limit)
    return proc.returncode, out, err
  except asyncio.TimeoutError:
    return None, b"", b""
  finally:
    if proc.returncode is None:
      proc.kill()
      await proc.wait()


def image_parts(content: Any) -> int:
  """Counts the image parts in a message's content."""
  if not isinstance(content, list):
    return 0
  return sum(
      1
      for p in content
      if isinstance(p, dict) and p.get("type") in ("image_url", "input_image")
  )


def strip_images(message: dict[str, Any], note: str) -> None:
  """Replaces the images in a message by a note."""
  message["content"] = [
      p for p in message["content"] if p.get("type") != "image_url"
  ] + [{"type": "text", "text": note}]


def add_images(messages: list[dict[str, Any]], urls: list[str]) -> None:
  """Appends pictures as a user message; older ones may become a note.

  Args:
    messages: A conversation that ends with the results of its tool calls.
    urls: The pictures, as data URLs.
  """
  holders = [m for m in messages if image_parts(m.get("content"))]
  held = sum(image_parts(m["content"]) for m in holders)
  if held + len(urls) > IMAGE_MAX:
    for m in holders[:-1]:
      strip_images(
          m,
          "[older page images removed to save context; view again if needed]",
      )
  messages.append({
      "role": "user",
      "content": [{"type": "text", "text": "Images from the tools:"}]
      + [{"type": "image_url", "image_url": {"url": u}} for u in urls],
  })


def clean(value: Any) -> Any:
  """Returns `value` with every string in it fit to be sent.

  A damaged document or a split emoji leaves halves of UTF-16 pairs in a text.
  They have no UTF-8 form, so the request with them would raise an error.
  """
  if isinstance(value, str):
    return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
  if isinstance(value, list):
    return [clean(v) for v in value]
  if isinstance(value, dict):
    return {k: clean(v) for k, v in value.items()}
  return value


def passing(error: Exception) -> bool:
  """Whether a failed model call may succeed when it is simply made again."""
  if isinstance(error, openai.APIStatusError):
    return error.status_code in (408, 409, 429) or error.status_code >= 500
  return isinstance(error, (openai.APIError, StreamCut))


def findings(said: str) -> str:
  """Returns a review, or "" if all it says is that nothing is wrong."""
  if NO_DEFECTS.match(said):
    return said if len(said) >= 300 and DOUBT.search(said) else ""
  if NONE_FOUND.search(said):
    return said if DOUBT.search(said) or LISTED.search(said) else ""
  return said


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters.

  Args:
    text: String to clip.
    limit: Maximum character length before truncation.

  Returns:
    The original string if within `limit`, or a middle-truncated string.
  """
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut"
      f" ...]\n{text[-(limit - head):]}"
  )


def json_object(text: str) -> dict[str, Any]:
  """Parses a JSON object that a model wrote.

  Line breaks inside strings and stray brackets or quotes after its end are
  accepted: models that write JSON within JSON often add one, and a refused
  call says little about why.

  Args:
    text: The JSON text.

  Returns:
    The object.

  Raises:
    ValueError: If it is anything else.
  """

  def reject(constant):
    raise ValueError(f"{constant} is not valid JSON")

  text = text.strip()
  value, end = json.JSONDecoder(
      strict=False, parse_constant=reject
  ).raw_decode(text)
  if not isinstance(value, dict):
    raise ValueError("the arguments must be a JSON object")
  if text[end:].strip("]}\"'` \t\r\n"):
    raise ValueError(f"more text after the object's end: {text[end:][:60]}")
  return value


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses a tool call's arguments into a dict or returns an error string.

  Rewrites `call["arguments"]` as canonical JSON (`"{}"` when invalid) because
  endpoints reject conversations containing malformed tool-call arguments.

  Args:
    call: Tool-call dictionary with an `arguments` JSON string field.

  Returns:
    The parsed arguments dictionary, or an error string for the model.
  """

  try:
    args = json_object(call["arguments"] or "{}")
    call["arguments"] = (
        json.dumps(args, ensure_ascii=False)
        .encode("utf-8", "replace")
        .decode("utf-8")
    )
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return (
        f"error: the arguments are not a valid JSON object ({exc}); send the"
        " call again"
    )


def unique_name(name: str, taken: Any) -> str:
  """Truncates `name` to 64 chars and appends `_2`, `_3`, ... if in `taken`.

  Args:
    name: Desired function name.
    taken: Collection or mapping of already-used function names.

  Returns:
    A unique function name of at most 64 characters.
  """
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def visible(text: str) -> str:
  """Strips `<think>...</think>` reasoning blocks from `text`.

  Args:
    text: Assistant response content string.

  Returns:
    The trimmed response text with inline `<think>` blocks removed.
  """
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  """Extracts non-null extra fields from a streamed SDK object `part`.

  The OpenAI SDK stores undeclared provider fields in `part.model_extra`.

  Args:
    part: Streamed Pydantic model object (delta, tool call, or function).
    known: Set of standard field names to exclude.

  Returns:
    Dictionary of extra fields not in `known` whose values are not `None`.
  """
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def merged(old: Any, new: Any, key: str = "") -> Any:
  """Merges a single delta's extra field value `new` into `old`.

  Merges dictionaries key-by-key, concatenates lists, and replaces scalars.
  Delegates `thinking_blocks` lists to `thinking_blocks()`.

  Args:
    old: Accumulated field value so far.
    new: Incoming delta field value.
    key: Field name being merged.

  Returns:
    The merged field value.
  """
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  """Accumulates streamed Claude `thinking_blocks` deltas.

  Joins consecutive deltas into the current block until a `signature` closes it;
  redacted blocks (containing `data`) arrive whole and are kept separate.

  Args:
    blocks: Existing list of accumulated thinking blocks.
    new: New list of thinking block deltas from the stream chunk.

  Returns:
    Updated list of thinking block dictionaries.
  """
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def signed(block: Any) -> bool:
  """Returns whether `block` has a `signature` or redacted `data` field.

  Args:
    block: Candidate thinking block dictionary.

  Returns:
    `True` if Claude will accept `block` in a subsequent turn, else `False`.
  """
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def drop_thinking(
    message: dict[str, Any], unless: Any = lambda block: False
) -> dict[str, Any]:
  """Filters `thinking_blocks` in `message`, keeping blocks matching `unless`.

  Args:
    message: Assistant message dictionary to modify in place.
    unless: Predicate `unless(block)` returning `True` for blocks to keep.

  Returns:
    The modified `message` dictionary.
  """
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if unless(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Returns the messages a Chat Completions call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control` (2 of Claude's 4 cache breakpoints), so every turn reads the
  conversation so far from the cache instead of paying for all of it again.
  The stored conversation stays as it is.

  Args:
    messages: The conversation so far.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not CACHE_MARK:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    elif isinstance(content, list) and content:
      # a message with images: the breakpoint goes on its last part
      out[i] = {
          **m,
          "content": content[:-1]
          + [{**content[-1], "cache_control": {"type": "ephemeral"}}],
      }
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Converts Chat Completions messages into Responses API input items.

  Assistant turns produced by the Responses API are replayed using their saved
  output items (including encrypted reasoning). Each function call takes its id
  and name from the turn's stored tool call, and its arguments as
  `parse_arguments` rewrote them.

  Args:
    messages: Conversation messages in Chat Completions format.

  Returns:
    The `input` list for a Responses API call.
  """
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      content = m["content"]
      if isinstance(content, list):
        content = [
            {"type": "input_image", "image_url": p["image_url"]["url"]}
            if p.get("type") == "image_url"
            else {"type": "input_text", "text": p.get("text", "")}
            for p in content
        ]
      items.append({"role": m["role"], "content": content})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  """Returns Responses API `usage` in the shape `record` and `report` read.

  Args:
    usage: A Responses API usage object, or None.

  Returns:
    An object with `prompt_tokens`, `completion_tokens` and
    `prompt_tokens_details.cached_tokens`, as Chat Completions reports them, or
    None.
  """
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )


# what a server answers that no longer knows the session, or has restarted
LOST_SESSION = re.compile(r"HTTP (404|400).*session|session.*not found", re.I)


def attachment(item: Any) -> tuple[str, bytes] | None:
  """Returns the (type, data) of a file in an MCP answer, if `item` is one."""
  if not isinstance(item, dict):
    return None
  kind, data = item.get("mimeType"), item.get("data")
  if item.get("type") == "resource" and isinstance(item.get("resource"), dict):
    kind, data = item["resource"].get("mimeType"), item["resource"].get("blob")
  if not isinstance(data, str) or not data:
    return None
  try:
    return str(kind or ""), base64.b64decode(data)
  except ValueError:
    return None


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(
        session, spec["url"], client="custom-harness", timeout_sec=APP_CALL_SEC
    )
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list.

    An application may still be starting when the task begins, so it gets
    `APPS_START_SEC` before the task goes on without it.
    """
    began = time.monotonic()
    while True:
      try:
        await self.connect()
        self.tools = await self.list_tools()
        if self.tools or time.monotonic() - began > NO_TOOLS_SEC:
          return
      except (taskbridge.TaskError, RuntimeError, ValueError):
        if time.monotonic() - began > APPS_START_SEC:
          raise
      await asyncio.sleep(5)

  async def connect(self) -> None:
    """Opens a new MCP session."""
    self.headers.pop("Mcp-Session-Id", None)
    self.headers.pop("MCP-Protocol-Version", None)
    await self.initialize()

  async def ask(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Calls a tool, again if the server has restarted since the last call.

    It is only called again when the server cannot have done anything: nothing
    listened there, or it did not know the session.
    """
    end, new_sessions = time.monotonic() + APPS_START_SEC, 0
    while True:
      try:
        return await self.call_tool(name, arguments)
      except taskbridge.MCPError as exc:
        if not LOST_SESSION.search(str(exc)) or new_sessions >= 2:
          raise
        new_sessions += 1
      except taskbridge.TaskError as exc:
        if "refused" not in str(exc).lower() or time.monotonic() > end:
          raise
        await asyncio.sleep(5)
      try:
        await self.connect()
      except (taskbridge.TaskError, RuntimeError, ValueError):
        await asyncio.sleep(5)

  async def call(
      self, name: str, arguments: dict[str, Any]
  ) -> tuple[str, list[tuple[str, bytes]]]:
    """Calls tool `name` on the MCP server and formats the result as text.

    Args:
      name: Unprefixed MCP tool name on this server.
      arguments: Tool input arguments dictionary.

    Returns:
      (text, files): the output, prefixed with `error: ` if `isError` is set,
      and the (type, data) of the images and other files in it.
    """
    result = await self.ask(name, arguments)
    parts, files = [], []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif file := attachment(item):
        files.append(file)
      elif kind == "resource" and isinstance(item.get("resource"), dict):
        text = item["resource"].get("text")
        parts.append(
            text if isinstance(text, str) else json.dumps(item["resource"])
        )
      elif kind == "resource_link":  # its uri, name and mimeType
        parts.append(json.dumps(item))
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or ("" if files else "(no content)")
    return f"error: {text}" if result.get("isError") else text, files


class Reply:
  """Accumulates a streamed chat-completion response and its tool calls."""

  def __init__(self):
    self.text, self.reasoning, self.calls, self.usage, self.finish = (
        "",
        "",
        {},
        None,
        None,
    )
    self.extra = {}  # fields beyond DELTA_FIELDS, sent back with the message
    self._by_index, self._by_id, self._last = {}, {}, None

  def add_call(self, part: Any) -> None:
    """Adds one streamed tool-call delta to the accumulated calls.

    Groups deltas by `index`, or by `id` when an endpoint omits or reuses
    `index`. Deltas with neither continue the most recent call unless
    `_another_call` detects a new call boundary. Preserves provider-specific
    extra fields on both the call and its `function`.

    Args:
      part: Streamed tool-call delta object from a completion chunk.
    """
    index, call_id = (
        getattr(part, "index", None),
        getattr(part, "id", None) or "",
    )
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if (
        key is not None
        and call_id
        and self.calls[key]["id"] not in ("", call_id)
    ):
      key = None
    if (
        key is not None
        and not call_id
        and name
        and self._another_call(self.calls[key], name)
    ):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(
          call["function_extra"], extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    """Checks whether a nameless-ID delta for `name` starts a new tool call.

    Returns `True` when `call` already has a function name and either `name`
    differs or `call["arguments"]` is already a complete JSON object.

    Args:
      call: Currently accumulating tool-call dictionary.
      name: Function name on the incoming delta.

    Returns:
      `True` if the delta begins a separate tool call, else `False`.
    """
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    """Builds the assistant message dict for the conversation history.

    Preserves provider-specific fields while stripping unsigned thinking blocks
    that Claude would reject.

    Returns:
      The formatted assistant message dictionary.
    """
    message = {**self.extra, "role": "assistant", "content": self.text or None}
    if self.calls:
      message["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      message["reasoning_content"] = self.reasoning
    return drop_thinking(message, unless=signed)


class OutOfTime(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when retrying a failed model call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):  # pylint: disable=g-bad-exception-name
  """Raised when a streamed reply is cut off by its per-call deadline."""


class StreamBadRequest(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream reports a non-retryable bad request error.

  OpenAI streams report errors via `type` and `code` strings (such as
  `invalid_request_error` or `context_length_exceeded`) instead of an HTTP 400
  status. Treating them as 400-equivalent allows `remedy()` to adjust the
  request rather than retrying it unchanged.
  """


# `type` or `code` values of an in-stream error that mark a bad request
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})


def stream_error(error: Any) -> openai.OpenAIError:
  """Classifies an in-stream error object as a bad request or a truncated stream.

  Args:
    error: Error object or dict reported inside an SSE stream.

  Returns:
    `StreamBadRequest` if the error type, code, or message indicates an invalid
    request or context overflow; otherwise `StreamCut` so the call is retried.
  """
  def field(name: str) -> Any:
    if isinstance(error, dict):
      return error.get(name)
    return getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


class StreamCut(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream ends before reporting a finish reason.

  Indicates a dropped connection, proxy timeout, or transient in-stream error.
  The partial response is discarded and the call is retried.
  """


class Desk:
  """The task's session as the second engineer sees it.

  It has a working folder, a deadline and a final message of its own; the rest
  is the session's.
  """

  def __init__(
      self,
      session: taskbridge.Session,
      instruction: str,
      workdir: str,
      deadline: float | None,
  ):
    self.session = session
    self.instruction = instruction
    self.workdir = posixpath.normpath(workdir)
    self.deadline = deadline
    self.final_message = ""

  def __getattr__(self, name: str) -> Any:
    return getattr(self.session, name)

  def time_left(self) -> float | None:
    if self.deadline is None:
      return self.session.time_left()
    return self.deadline - time.monotonic()

  async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
    return await self.session.exec(
        f"cd {shlex.quote(self.workdir)} || exit 1\n{command}", timeout_sec
    )

  async def log(self, text: str) -> None:
    await self.session.log(f"second: {text}")


class Agent:
  """Manages the conversation, tool execution, and context compaction loop."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.tools = list(TOOLS)
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    # the endpoint's count of the last prompt over our estimate of it
    self.scale = 1.0
    self.no_notes_below = 0  # prompt size below which notes are not retried
    # Each call asks for output_limit(): output_ceiling (MAX_OUTPUT_TOKENS,
    # lowered by shrink_output when the endpoint refuses that many), or less
    # when the context window has less room beside the prompt.
    self.output_ceiling = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    self.context_window: int | None = None  # learned from a context-full error
    self.max_output = self.output_ceiling  # the limit the last call asked for
    # max_tokens once an endpoint refuses this one
    self.token_limit = "max_completion_tokens"
    # empty once an endpoint refuses it
    # REASONING_EFFORT=default sends none: the sponsored gateway then uses
    # the model's highest level (e.g. Gemini 4 Neon's xhigh)
    self.effort = (
        {}
        if EFFORT.lower() in ("default", "none")
        else {"reasoning_effort": EFFORT}
    )
    # replies that were all thinking. As many calls after one of them ask for
    # little of it (LESS_THINKING), as long as the endpoint knows that word
    self.lost = self.brief = 0
    self.can_brief = True
    # whether calls go to the Responses API rather than Chat Completions
    self.responses = MODEL.lower().startswith(RESPONSES_MODELS)
    self.finish_margin = FINISH_MARGIN_SEC
    # ple-harness state
    self.notes = ""
    self.pending_images: list[str] = []
    self.epoch: int | None = None  # the task container's clock at the start
    self.named = named_paths(session.instruction)
    self.outputs = named_outputs(session.instruction)
    self.turns = 0
    self.total_sec: float | None = None  # the task's time after the probe
    self.time_checks = list(DELIVERABLE_CHECK_TIMES)
    self.drafted = not DRAFT_AT  # whether the draft stage has had its chance
    self.draft_turn: int | None = None  # the turn it began, until a file exists
    self.step_times: list[float] = []  # seconds each of the last turns took
    self.last_step = self.began = time.monotonic()
    self.hinted: set[str] = set()  # CAD file types read_document was used for
    self.last_call = False  # whether the agent has been told to finish
    # whether session.final_message holds a finished answer
    self.answered = False
    self.verified = 0
    self.findings = ""  # the defects the reviewer listed last
    self.wrap_turns: int | None = None  # turns since a soft budget ran out
    self.totals = {"input": 0, "cached": 0, "output": 0, "calls": 0}
    self.started = time.monotonic()
    self._doc_cache: dict[str, bytes] = {}
    self.inventory: list[tuple[int, str]] = []  # (size, path) at the start
    self.touched = ""  # the arguments of every tool call, for coverage
    self.mcp_used: set[str] = set()
    self.app_files = 0  # answers of applications kept as files
    self.app_calls: list[str] = []  # calls that may have changed something
    self.app_heads: list[str] = []  # what the applications hold, list by list
    # the applications that hold something or that the agent has changed
    self.app_kinds: set[str] = set()
    self.app_records: list[tuple[str, str]] = []  # (path, text) of the new ones
    self.app_read = 0  # how many records of the applications were read
    self.index: checks.DocIndex | None = None
    self.not_indexed: list[str] = []
    self.gated = False  # whether the file gate has been used
    self.kept: dict[str, str] = {}  # deliverable: its last good copy
    self.packed: set[str] = set()  # names of the files in produced archives
    self.audit_ran_code = False
    self.recap = ""  # the notes that last replaced older turns
    self.restarts = 0
    self.vision_off = False  # set when the endpoint refuses images
    self.pictured = self.refused = 0  # times images were added, and refused
    # soft limit on input and output tokens together; 0 for none
    self.token_cap = min(filter(None, (TOKEN_BUDGET, TASK_TOKEN_CAP)), default=0)
    self.rounds: int | None = None  # of verification; default VERIFY_ROUNDS
    # where its files are: for the second engineer, `home` holds copies of the
    # folders in `roots`. The first one has only the names of the copied ones.
    self.home, self.roots = "", []
    self.marker, self.scratch = "/tmp/.harness_t0", "/tmp/work"
    self.opening = ""  # the first message: the task and what the harness found
    self.second: Agent | None = None
    self.second_task: asyncio.Task[None] | None = None
    # whether that has been decided. Only an auditor can compare the two
    self.hired = ENGINEERS < 2 or not (
        VERIFY_ROUNDS and REVIEWER and AUDIT_TURNS and DOC_TOOLS and PROBE
    )
    if DOC_TOOLS:
      self.tools += DOC_TOOL_DEFS + ([VIEW_TOOL] if VISION else [])

  def wanted(self, path: str) -> bool:
    """Whether the task statement names this file as one to deliver."""
    return path in self.named or any(
        path.endswith("/" + o) for o in self.outputs
    )

  def delivered(self, files: list[str]) -> list[str]:
    """Leaves out scratch files: those in /tmp that the task does not name."""
    if self.session.workdir.startswith("/tmp/"):
      return files
    return [f for f in files if not f.startswith("/tmp/") or self.wanted(f)]

  def system_prompt(self, mcp: str, left: float | None) -> str:
    """Builds the system prompt for this task."""
    minutes = int(left / 60) if left else "unlimited"
    if not ENG_PROMPT:
      return SYSTEM.format(
          workdir=self.session.workdir, mcp=mcp, minutes=minutes
      )
    doc = (
        DOC_TOOLS_NOTE.format(vision=VISION_NOTE if VISION else "")
        if DOC_TOOLS
        else ""
    )
    return ENG_SYSTEM.format(
        workdir=self.session.workdir, doc_tools=doc, mcp=mcp, minutes=minutes
    ).replace("/tmp/work", self.scratch)

  async def run(self) -> str:
    """Runs the agent tool-calling loop until the task is complete.

    Returns:
      The final summary message produced by the agent.
    """
    mcp = await self.safely(self.connect_mcp(), "")
    overview = await self.safely(self.probe(), "") if PROBE else ""
    lists = (
        await self.safely(self.survey_apps(), "")
        if APP_SURVEY and self.mcp
        else ""
    )
    sweep = await self.safely(self.sweep(), "") if SWEEP else ""
    if not self.hired:
      self.roots = await self.safely(self.copy_project(), [])
    if self.epoch is None:
      await self.safely(self.mark_start(), None)
    left = self.total_sec = self.session.time_left()
    # time kept for the final summary: FINISH_MARGIN_SEC, or a quarter of a
    # short task's time
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    self.opening = (
        self.session.instruction
        + (OVERVIEW.format(overview=overview) if overview else "")
        + (APPS_NOTE.format(lists=lists) if lists else "")
        + (SWEEP_NOTE.format(lines=sweep) if sweep else "")
    )
    self.messages = [
        {"role": "system", "content": self.system_prompt(mcp, left)},
        {"role": "user", "content": self.opening},
    ]
    self.last_step = self.began = time.monotonic()
    try:
      return await self.loop()
    finally:
      for step in (self.restore, self.pack, self.adopt, self.dismiss):
        try:
          await step()
        except Exception as exc:  # pylint: disable=broad-exception-caught
          await self.session.log(f"{step.__name__} failed: {exc}")
      await self.session.log(
          f"usage totals: {self.totals['calls']} calls, input"
          f" {self.totals['input']} (cached {self.totals['cached']}), output"
          f" {self.totals['output']}; {self.turns} turns,"
          f" {self.verified} verification round(s),"
          f" {int(time.monotonic() - self.started)} s"
      )

  async def safely(self, step: Any, default: Any) -> Any:
    """Awaits a step that the task can do without.

    An error that no code expected would otherwise end the task, with whatever
    files exist at that point.

    Args:
      step: The coroutine.
      default: What to go on with if it fails.

    Returns:
      Its result, or `default`.
    """
    try:
      return await step
    except taskbridge.Cancelled:
      raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await self.session.log(
          f"{step.__name__} failed: {type(exc).__name__}: {exc}"[:500]
      )
      return default

  async def loop(self) -> str:
    """The tool-calling loop: model turn, tools, repeat until done."""
    # head: the text of an answer cut off at the output limit
    nudges, head = 0, ""
    while True:
      left = self.session.time_left()
      if left is not None and left < self.finish_margin:
        return await self.finish("Time is almost up.")
      if self.wrap_turns is not None:
        self.wrap_turns += 1
        if self.wrap_turns > WRAP_TURNS:
          return await self.finish("The step budget is used up.")
      try:
        reply = await self.complete(head=head)
      except OutOfTime:
        return await self.finish(
            "Time is almost up, and the model is not answering."
        )
      # what it streamed is the answer if the summary call fails too
      except CutOff:
        return await self.finish("Time is almost up.")
      except openai.OpenAIError as exc:
        if not await self.safely(self.start_over(exc), False):
          raise
        nudges, head = 0, ""
        continue
      self.turns += 1
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      if reply.text or reply.calls:
        # A turn with neither (its output went to hidden reasoning, or a content
        # filter stopped it) is not sent back: endpoints refuse an assistant
        # message with null content and no tool calls.
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      finished = not reply.calls and reply.finish != "length"
      if text and (finished or not self.answered):
        # a remark beside a tool call, or half an answer, does not replace a
        # finished one: it is what the graders read if time runs out
        self.session.final_message = text
        self.answered = finished
      if not reply.calls:
        if visible(reply.text) and reply.finish == "length":
          # cut off at the output limit: ask for the rest, and reset the
          # empty-turn count
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token"
                  " output limit. Continue where it stopped, and put long"
                  " content in files with write_file rather than in a reply."
              ),
          })
          continue
        if visible(reply.text) or nudges >= (
            2 if self.answered else EMPTY_TURNS
        ):
          # the model says it is done: have it check its work first
          check = (
              await self.safely(self.verify_prompt(text), "")
              if self.should_verify()
              else ""
          )
          if check:
            nudges, head = 0, ""
            self.messages.append({"role": "user", "content": check})
            continue
          problems = await self.safely(self.gate(), "")
          if problems:
            nudges, head = 0, ""
            self.messages.append({
                "role": "user",
                "content": GATE_PROMPT.format(problems=problems),
            })
            continue
          return text or self.session.final_message
        nudges += 1  # only consecutive empty turns end the run
        await self.session.log(f"empty reply, finish reason {reply.finish}")
        say = EMPTY_PROMPT
        if reply.finish == "length":
          self.lost += 1
          self.brief = self.lost
          say = THOUGHT_PROMPT.format(limit=self.max_output)
          if reply.reasoning.strip():
            say += (
                "\n\nYour thinking ended with:\n<thinking>\n..."
                + clean(reply.reasoning[-THOUGHT_CHARS:])
                + "\n</thinking>"
            )
        self.messages.append({"role": "user", "content": say})
        continue
      nudges, head = 0, ""
      self.brief = max(0, self.brief - 1)
      for call, args in zip(reply.calls.values(), arguments):
        result = (
            await self.run_tool(call["name"], args)
            if isinstance(args, dict)
            else args
        )
        if reply.finish == "length" and isinstance(args, str):
          result += (
              f" Your reply hit the {self.max_output}-token output limit; write"
              " large files in parts."
          )
        self.messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      now = time.monotonic()
      self.step_times = self.step_times[-9:] + [now - self.last_step]
      self.last_step = now
      if left := self.time_text():
        self.messages[-1]["content"] += f"\n[{left}]"
      self.attach_images()
      if self.wrap_turns is None and self.over_budget():
        self.wrap_turns = 0
        self.messages.append({"role": "user", "content": BUDGET_PROMPT})
      elif reminder := await self.safely(self.pace(), ""):
        self.messages.append({"role": "user", "content": reminder})
      self.prompt_tokens = self.prompt_size()
      if self.prompt_tokens > self.compact_at() and not self.last_call:
        await self.safely(self.compact(), False)

  async def start_over(self, error: Exception) -> bool:
    """Goes on in a new conversation after the endpoint refused the old one.

    An error now would end the task, and the evaluator runs it again only if
    the model had written nothing yet. The new conversation holds the task, the
    notes, the files so far and, the first time, the last steps as plain text.

    Args:
      error: What the endpoint said.

    Returns:
      Whether there is a new conversation.
    """
    if self.restarts >= RESTARTS or not self.turns:
      return False
    self.restarts += 1
    await self.session.log(
        f"new conversation {self.restarts}, because: {str(error)[:300]}"
    )
    _, files = await self.inspect_outputs()
    steps = self.last_steps(60_000) if self.restarts == 1 else ""
    self.messages = self.messages[:2] + [{
        "role": "user",
        "content": RESTART_PROMPT.format(
            files="\n".join(files[:120]) or "(none)",
            notes="\n\n".join(filter(None, [self.recap, self.notes]))
            or "(none)",
            steps=(
                f"\nThe last steps of the old conversation, shortened:\n{steps}\n"
                if steps
                else ""
            ),
        ),
    }]
    self.prompt_tokens = self.prompt_size()
    return True

  def last_steps(self, limit: int) -> str:
    """Writes the end of the conversation as plain text of `limit` characters."""
    limit = min(limit, COMPACT_AT_TOKENS)
    out = []
    for m in reversed(self.messages[2:]):
      content = m.get("content") or ""
      if isinstance(content, list):
        content = " ".join(p.get("text") or "" for p in content)
      text = clip(content, 1500)
      for call in m.get("tool_calls") or []:
        text += (
            f"\n[called {call['function']['name']} with"
            f" {clip(call['function']['arguments'], 1500)}]"
        )
      limit -= len(text)
      if limit < 0:
        break
      out.append(f"{m['role']}: {text.strip()}")
    return "\n\n".join(reversed(out))

  # --- ple-harness: workspace probe, verification and budgets -----------------

  async def probe(self) -> str:
    """Surveys the task container before the first model call.

    Returns:
      A file inventory and the tools and Python modules installed, or "".
    """
    try:
      result = await self.session.exec(PROBE_SCRIPT, 90)
    except (taskbridge.TaskError, ValueError) as exc:
      await self.session.log(f"probe failed: {exc}")
      return ""
    output = result.get("output") or ""
    listed = output
    if re.search(r"^\.\.\. \(\d+ more; list them", output, re.M):
      try:
        await self.session.exec(ALL_FILES_SCRIPT, 90)
        data = await self.session.read_file(ALL_FILES)
        listed += "\n" + data.decode(errors="replace")
      except (taskbridge.TaskError, ValueError) as exc:
        await self.session.log(f"only the first files are known: {exc}")
    # without GNU find the listing has no sizes: 1 stands for "unknown". One
    # folder may lie in another, so a file can come twice.
    found = re.findall(r"^(?:(\d+)\t)?(/.+)$", listed, re.M)
    self.inventory = [
        (size, path)
        for path, size in {path: int(size or 1) for size, path in found}.items()
    ]
    m = re.search(r"^EPOCH=(\d+)$", output, re.M)
    if m:
      self.epoch = int(m.group(1))
      output = output.replace(m.group(0) + "\n", "", 1)
    return clip(output.strip(), 24_000)

  async def mark_start(self) -> None:
    """Records the task container's clock (and a marker file) at the start."""
    try:
      result = await self.session.exec(
          f"date +%s; touch {self.marker} 2>/dev/null", 30
      )
      self.epoch = int((result.get("output") or "").split()[0])
    except (taskbridge.TaskError, ValueError, IndexError) as exc:
      await self.session.log(f"could not read the container clock: {exc}")

  def should_verify(self) -> bool:
    """Whether to ask for a verification round instead of accepting the end."""
    rounds = VERIFY_ROUNDS if self.rounds is None else self.rounds
    if self.verified >= rounds or self.wrap_turns is not None:
      return False
    left = self.session.time_left()
    return left is None or left > self.finish_margin + VERIFY_MIN_SEC

  def over_budget(self) -> bool:
    """Whether a soft budget (tokens or turns) has run out."""
    return bool(
        (self.token_cap and self.used() >= self.token_cap)
        or (MAX_TURNS and self.turns >= MAX_TURNS)
    )

  def used(self) -> int:
    """Returns the tokens used so far, those of the second engineer included."""
    return (
        self.totals["input"]
        + self.totals["output"]
        + (self.second.used() if self.second else 0)
    )

  async def inspect_outputs(self) -> tuple[str, list[str]]:
    """Checks the named paths and lists files changed since the start.

    Returns:
      (a report of the named paths, the changed files' paths).
    """
    ref = self.epoch or 0
    quoted = " ".join(shlex.quote(p) for p in self.named)
    roots = " ".join(
        self.home + root
        for root in ("/app", "/filesystem", "/workdir", "/workspace", "/data",
                     "/output")
    )
    script = f"""
ref={ref}
mtime() {{ stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0; }}
size() {{ stat -c %s "$1" 2>/dev/null || stat -f %z "$1" 2>/dev/null || echo "?"; }}
for p in {quoted}; do
  if [ -e "$p" ]; then
    if [ "$(mtime "$p")" -ge "$ref" ]; then s=changed; else s=unchanged; fi
    if [ -d "$p" ]; then echo "dir $s $p"; else echo "$(size "$p") $s $p"; fi
  else
    echo "MISSING $p"
  fi
done
echo "@@CHANGED@@"
if [ -e {self.marker} ]; then newer="-newer {self.marker}"; else newer="-newermt @$ref"; fi
changed() {{
  for root in "$@"; do
    [ -e "$root" ] && find "$root" -xdev \\( -name .git -o -name __pycache__ -o -path /app/tools \\
      -o -path {SECOND_DIR} \\) -prune -o -type f $newer -print 2>/dev/null
  done | sort -u | head -n 300
}}
changed {quoted}
changed "$(pwd)" {roots}
"""
    try:
      result = await self.session.exec(script, 120)
    except taskbridge.TaskError as exc:
      return f"(the check failed: {exc})", []
    named, _, changed = (result.get("output") or "").partition("@@CHANGED@@")
    files = [line for line in changed.split("\n") if line.startswith("/")]
    files = list(dict.fromkeys(files))
    return named.strip() or "(the task names no absolute paths)", files

  def time_text(self) -> str:
    """Says how much time is left and, once they are few, how many steps.

    A model does not notice how long its steps take. Told "150 minutes left" it
    plans as if that were plenty, though it may be 40 steps.
    """
    left = self.session.time_left()
    if left is None:
      return ""
    text = f"{int(left // 60)} minutes left"
    if len(self.step_times) >= 3:
      # the median: a review or a trim between two steps is no measure
      pace = max(1.0, statistics.median(self.step_times))
      steps = int(max(0.0, left - self.finish_margin) / pace)
      if steps < 100:
        text += f", about {steps} more steps at this pace"
    return text

  def gone(self) -> float:
    """Returns the share used of the time, or of the tokens if that is more."""
    left, shares = self.session.time_left(), [0.0]
    if left is not None and self.total_sec:
      shares.append(1 - left / self.total_sec)
    if self.token_cap:
      theirs = self.second.used() if self.second else 0
      shares.append((self.used() - theirs) / max(1, self.token_cap - theirs))
    if MAX_TURNS:
      shares.append(self.turns / MAX_TURNS)
    return max(shares)

  async def pace(self) -> str:
    """Checks the agent's progress against the clock.

    Returns:
      A reminder to write a first version of the deliverables, or to finish,
      or "" when none is due.
    """
    left, gone = self.session.time_left(), 0.0
    if left is not None and self.total_sec:
      gone = 1 - left / self.total_sec
    if SECOND_AT and gone >= SECOND_AT and not self.hired:
      await self.safely(self.hire(), None)
    if gone >= LAST_CALL and not self.last_call:
      self.last_call = True
      await self.session.log(f"pace: told to finish, {left:.0f} s left")
      return LAST_CALL_PROMPT.format(minutes=max(1, int(left // 60)))
    if self.draft_turn is not None:
      return await self.watch_draft()
    if self.last_call:
      return ""
    # not once the agent has said it is done: then the check round lists what
    # is missing
    if not self.drafted and not self.verified and self.gone() >= DRAFT_AT:
      self.drafted = True
      if missing := await self.missing_work():
        return await self.start_draft(missing)
    due = self.turns in DELIVERABLE_CHECK_TURNS
    while self.time_checks and gone >= self.time_checks[0]:
      self.time_checks.pop(0)
      due = True
    missing = await self.missing_work() if due else ""
    if not missing:
      return ""
    await self.session.log(
        f"pace: turn {self.turns},"
        f" {time.monotonic() - self.started:.0f} s: {missing[:300]}"
    )
    return DELIVERABLE_NUDGE.format(
        gone=f"{gone:.0%} of the time is gone. " if gone else "",
        missing=missing,
    )

  async def start_draft(self, missing: str) -> str:
    """Ends an investigation that has produced no file, for a first version.

    In practice runs, reminders alone were ignored up to five times per task: a
    model deep in one line of work reads them and goes on with it. In a new
    conversation there is nothing to go on with but the task, its own notes and
    this order.

    Args:
      missing: What missing_work() said.

    Returns:
      The order, to be added to the new conversation.
    """
    began, turns, gone = time.monotonic(), len(self.messages) - 2, self.gone()
    notes = ""
    try:
      reply = await self.ask(
          self.messages + [{
              "role": "user",
              "content": DRAFT_NOTES_PROMPT.format(gone=gone, missing=missing),
          }],
          "none",
          self.finish_margin,
      )
      await self.report(reply)
      notes = visible(reply.text)
    except (openai.OpenAIError, asyncio.TimeoutError) as exc:
      await self.session.log(
          f"draft: notes failed ({str(exc)[:200] or 'out of time'})"
      )
    if notes:
      self.recap = notes
    else:
      notes = "\n\n".join(filter(None, [
          self.recap,
          "The last steps, shortened:\n" + self.last_steps(40_000),
      ]))
    if self.notes:
      notes += "\n\nYour saved notes (notes tool):\n" + self.notes
    _, files = await self.inspect_outputs()
    files += await self.scratch_files()
    self.messages = self.messages[:2]
    self.draft_turn, self.no_notes_below = self.turns, 0
    await self.session.log(
        f"pace: turn {self.turns}, {began - self.started:.0f} s: draft stage,"
        f" {turns} messages replaced by {len(notes)} characters of notes in"
        f" {time.monotonic() - began:.0f} s: {missing[:300]}"
    )
    time_left = self.time_text()
    return DRAFT_PROMPT.format(
        gone=gone,
        missing=missing,
        notes=notes,
        files="\n".join(files[:120]) or "(none)",
        time=f" ({time_left})" if time_left else "",
    )

  async def watch_draft(self) -> str:
    """Says so once the first version exists, and repeats the order until then."""
    missing, turns = await self.missing_work(), self.turns - self.draft_turn
    if missing:
      if turns % DRAFT_TURNS:
        return ""
      await self.session.log(f"pace: no first version {turns} turns later")
      return DRAFT_NUDGE.format(turns=turns, missing=missing)
    self.draft_turn = None
    rest = await self.missing_names()
    await self.session.log(
        f"pace: a first version after {turns} turns"
        + (f"; still missing: {', '.join(rest)[:300]}" if rest else "")
    )
    if self.last_call:  # it has been told to finish
      return ""
    time_left = self.time_text()
    return DRAFT_DONE.format(
        missing=(
            "Of the files the task names, these are still missing:"
            f" {', '.join(rest[:8])}. "
            if rest
            else ""
        ),
        time=f" ({time_left})" if time_left else "",
    )

  async def scratch_files(self) -> list[str]:
    """Lists the files the agent keeps in its scratch folder."""
    try:
      result = await self.session.exec(
          f"find {self.scratch} -type f -print 2>/dev/null | sort | head -n 40",
          30,
      )
    except taskbridge.TaskError:
      return []
    return [
        line
        for line in (result.get("output") or "").split("\n")
        if line.startswith("/")
    ]

  async def missing_names(self) -> list[str]:
    """Lists the files the task names that are not there, or not changed."""
    named, files = await self.inspect_outputs()
    missing = [n[8:] for n in named.splitlines() if n.startswith("MISSING ")]
    return missing + [
        o
        for o in self.outputs
        if not any(p.endswith("/" + o) for p in missing + files)
    ]

  async def missing_work(self) -> str:
    """Says that no deliverable exists yet, or "" as soon as one does."""
    named, files = await self.inspect_outputs()
    lines = named.splitlines()
    if not self.epoch or any(" changed /" in line for line in lines):
      return ""
    missing = [n[8:] for n in lines if n.startswith("MISSING ")]
    if self.outputs:
      if any(map(self.wanted, files)):
        return ""
      missing += [
          o for o in self.outputs if not any(m.endswith(o) for m in missing)
      ]
    if missing:
      # files elsewhere may be scratch: only these are known to be wanted
      return (
          "The task asks for files that you have not written yet: "
          + ", ".join(missing[:8])
          + "."
      )
    if files or self.mcp_used:  # some tasks are done in their own apps
      return ""
    return "No file in the project folders has changed yet."

  async def verify_prompt(self, summary: str) -> str:
    """Builds the next verification round's prompt.

    The first round is a check by the agent itself with the file checks and the
    reviewer's findings. In the second the reviewer looks at the corrections.

    Args:
      summary: The model's latest final answer.

    Returns:
      The prompt, or "" if there is nothing (more) to correct.
    """
    self.verified += 1
    if self.verified > 1:
      if not self.findings:
        return ""
      _, files = await self.inspect_outputs()
      self.findings = await self.review(files, summary, self.findings)
      await self.session.log(
          f"verification round {self.verified}: the reviewer has"
          f" {'more findings' if self.findings else 'no more findings'}"
      )
      return self.findings and BACKCHECK_PROMPT.format(review=self.findings)
    second, theirs = "", []
    if self.roots:
      second, theirs = await self.safely(self.second_opinion(), ("", []))
    named, files = await self.inspect_outputs()
    found = ""
    if FILE_CHECKS:
      broken, notes = await self.check_outputs(files)
      if broken or notes:
        found = CHECKS_NOTE.format(problems=self.listed(broken, notes))
    missed = self.coverage(files)
    absent = self.absent(files) if FILE_CHECKS else ""
    review = ""
    if REVIEWER:
      self.findings = await self.review(files, summary, second=second)
      if self.audit_ran_code:  # it may have left files of its own
        named, files = await self.inspect_outputs()
      if self.findings:
        review = REVIEW_NOTE.format(
            review=self.findings,
            seen=(
                "the project's documents"
                if AUDIT_TURNS and DOC_TOOLS
                else "nothing else"
            ),
            second=SECOND_FILES.format(files="\n".join(theirs[:SECOND_LIST]))
            if theirs
            else "",
        )
    await self.session.log(
        f"verification round {self.verified}: {len(files)} changed files"
        + (", file problems" if found else "")
        + (", with review" if review else "")
    )
    changed = "\n".join(files[:120]) or "(none)"
    if len(files) > 120:
      changed += f"\n... and {len(files) - 120} more"
    return VERIFY_PROMPT.format(
        paths=named,
        changed=changed,
        calls=self.calls_note(),
        checks=found + (ABSENT_NOTE.format(names=absent) if absent else ""),
        coverage=COVERAGE_NOTE.format(items=missed) if missed else "",
        review=review,
        instruction=self.session.instruction,
    )

  def calls_note(self) -> str:
    """Lists the agent's calls that may have changed an application."""
    if not self.mcp:
      return ""
    if not self.app_calls:
      return NO_CALLS_NOTE
    return CALLS_NOTE.format(calls=clip("\n".join(self.app_calls), 12_000))

  def absent(self, files: list[str]) -> str:
    """Lists file names in the task statement that nothing produced has."""
    have = {posixpath.basename(p).lower() for _, p in self.inventory}
    have |= {posixpath.basename(p).lower() for p in files} | self.packed
    return ", ".join(
        name
        for name in named_files(self.session.instruction)
        if name.lower() not in have
    )

  async def review(
      self, files: list[str], summary: str, earlier: str = "", second: str = ""
  ) -> str:
    """Asks a fresh model call, without the conversation, to list defects.

    Args:
      files: Files changed during the task.
      summary: The agent's own final answer.
      earlier: Its findings before the agent's corrections, if this is the
        second time.
      second: What a second engineer made of the same task, for comparison.

    Returns:
      The reviewer's findings, or "" if it has none or the call failed.
    """
    texts = await self.texts(files)
    audit = AUDIT_TURNS > 0 and DOC_TOOLS
    code = audit and AUDIT_BASH and await self.guarded(files, True)
    readers = self.app_readers()
    eyes = any(t["function"]["name"] == "view_pages" for t in self.tools)
    task = f"Task statement:\n<task>\n{self.session.instruction}\n</task>"
    work = (
        "\n\nFiles produced:\n"
        + texts
        + (
            "\n\nThe engineer's calls that may have changed something in the"
            " task's own applications:\n"
            + (clip("\n".join(self.app_calls), 12_000) or "(none)")
            if self.mcp
            else ""
        )
        + f"\n\nThe engineer's summary:\n{summary}"
    )
    skipped = set(self.unopened(files))
    record = (
        "\n\nProject files"
        + (
            " (look into those that the engineer did not open by name, if they"
            " could change a requirement or a result)" * bool(skipped)
        )
        + ":\n"
        + "\n".join(
            p + " (not opened by name)" * (p in skipped)
            for _, p in self.inventory[:300]
        )
        + (
            "\n\nWhat the applications held at the start:\n"
            + "\n".join(self.app_heads)
            if self.app_heads
            else ""
        )
        if audit
        else ""
    )

    def start(blind: bool) -> list[dict[str, Any]]:
      return [
          {
              "role": "system",
              "content": (
                  AUDITOR_SYSTEM.format(
                      apps=AUDIT_APPS.format(names=", ".join(readers))
                      if readers
                      else "",
                      **(AUDIT_CODE if code else dict.fromkeys(AUDIT_CODE, "")),
                      **(AUDIT_EYES if eyes else dict.fromkeys(AUDIT_EYES, "")),
                  )
                  if audit
                  else REVIEWER_SYSTEM
              ),
          },
          {
              "role": "user",
              "content": (
                  task + record + BLIND_NOTE.format(paths="\n".join(files[:100]))
                  if blind
                  else task
                  + work
                  + record
                  + second
                  + (BACKCHECK_NOTE.format(findings=earlier) if earlier else "")
              ),
          },
      ]

    if audit:
      turns = max(3, AUDIT_TURNS // 2) if earlier else AUDIT_TURNS
      ways = [AUDIT_BLIND] if AUDITORS < 2 else [False, True]
      if second:  # there is an independent view already, and more to look at
        turns, ways = AUDIT_TURNS * 3 // 2, [False]
      if earlier:
        ways = [False]
      try:
        said = await asyncio.gather(*(
            self.audit(
                start(blind),
                code,
                turns,
                work.strip() + COMPARE_NOTE if blind else "",
                AUDIT_DIR + (f"/{n}" if n else ""),
            )
            for n, blind in enumerate(ways)
        ))
      finally:
        if code:
          await self.guarded(files, False)
      said = [text for text in map(findings, said) if text]
      if len(said) < 2:
        return "".join(said)
      return "\n\n".join(f"Checker {n}:\n{t}" for n, t in enumerate(said, 1))
    try:
      reply = await self.ask(
          start(False), "none", self.finish_margin, tools=[]
      )
    except (openai.OpenAIError, asyncio.TimeoutError) as exc:
      await self.session.log(f"review failed: {str(exc)[:200]}")
      return ""
    await self.report(reply)
    return findings(visible(reply.text))

  @staticmethod
  def guard(files: list[str], save: bool) -> str:
    """Builds the script that copies `files` aside, or puts them back.

    Args:
      files: Files changed during the task.
      save: Whether to save them. If not, those that differ from their copy, or
        are gone, are restored and printed.

    Returns:
      The script.
    """
    each = f"n=0; for p in {' '.join(map(shlex.quote, files))}; do"
    if save:
      # all of them or none
      give_up = f"{{ rm -rf {AUDIT_KEEP}; exit 1; }}"
      return (
          f"rm -rf {AUDIT_KEEP}; mkdir -p {AUDIT_KEEP} {AUDIT_DIR} || exit 1;"
          f' t=0; {each} if [ -f "$p" ]; then t=$((t + $(wc -c < "$p")));'
          f" [ $t -le {AUDIT_KEEP_BYTES} ] || {give_up};"
          f' cp -p "$p" {AUDIT_KEEP}/$n || {give_up}; fi;'
          " n=$((n+1)); done; true"
      )
    return (
        f"{each} c={AUDIT_KEEP}/$n; n=$((n+1)); [ -f $c ] || continue;"
        ' [ "$(cksum 2>/dev/null < "$p")" = "$(cksum < $c)" ] ||'
        ' { mkdir -p "$(dirname "$p")"; cp -p $c "$p" && echo "$p"; }; done;'
        f" rm -rf {AUDIT_KEEP}"
    )

  async def guarded(self, files: list[str], save: bool) -> bool:
    """Runs that script. Without copies the auditor gets no shell.

    Args:
      files: Files changed during the task.
      save: Whether to save them or to put them back.

    Returns:
      Whether it worked.
    """
    try:
      result = await self.session.exec(self.guard(files, save), 120)
    except taskbridge.TaskError as exc:
      await self.session.log(f"copies for the audit failed: {exc}")
      return False
    undone = (result.get("output") or "").strip()
    if undone and not save:
      await self.session.log(
          "undid the auditor's changes to: "
          + ", ".join(undone.split("\n"))[:500]
      )
    return result.get("exit_code") == 0

  async def texts(self, files: list[str]) -> str:
    """Returns the produced files as text, up to REVIEW_CHARS characters.

    It says what is left out, or the reader reports a file as cut off.
    """
    budget, parts, named = REVIEW_CHARS, [], set()
    for path, text in await self.produced(files):
      shown = text[: min(15_000, budget)]
      budget -= len(shown)
      if len(text) > len(shown):
        shown += (
            f"\n[the file goes on: {len(text) - len(shown)} more characters are"
            " left out here]"
        )
      named.add(path)
      parts.append(f'<file path="{path}">\n{shown}\n</file>')
    rest = [f for f in self.delivered(files) if f not in named]
    if rest:
      parts.append(
          f"[{len(rest)} more files, not shown here: {', '.join(rest[:40])}]"
      )
    return "\n".join(parts) or "(none)"

  async def produced(self, files: list[str]) -> list[tuple[str, str]]:
    """Reads the produced files for the reviewer.

    Args:
      files: Files changed during the task.

    Returns:
      (path, text) of up to 12 files: archives first, since they are what gets
      delivered, then the files the task names. What an archive holds in the
      same form as a file on disk is shown once, as that file.
    """
    files = self.delivered(files)
    archives = [f for f in files if engtools.ext(f) == ".zip"][:3]
    loose = [f for f in files if engtools.ext(f) != ".zip"]
    loose.sort(key=lambda f: not self.wanted(f))
    seen: set[int] = set()  # CRC-32 of the loose files
    first, rest = [], []
    for path in loose[: 12 - len(archives)] + archives:
      try:
        data = await self.fetch(path, cache=False)
        if path in archives:
          text = await convert(engtools.zip_text, data, None, 400, seen)
        else:
          text = await self.to_text(path, data, {})
          seen.add(checks.crc(data))
      except (taskbridge.TaskError, ValueError, RuntimeError) as exc:
        text = f"(unreadable: {exc})"
      (first if path in archives else rest).append((path, text))
    return first + rest

  async def audit(
      self,
      messages: list[dict[str, Any]],
      code: bool = False,
      turns: int = AUDIT_TURNS,
      then: str = "",
      folder: str = "",
  ) -> str:
    """Runs the reviewer as a short conversation with tools of its own.

    It reads the project's documents, and may run code in a scratch folder.

    Args:
      messages: Its system prompt and first message.
      code: Whether it may run code.
      turns: How often it may use its tools.
      then: A second message, sent once it has answered the first. The first
        gets at most 60% of the turns.
      folder: Where its commands start; default AUDIT_DIR.

    Returns:
      Its findings, or "" if it did not get to an answer.
    """
    tools = [
        t
        for t in self.tools
        if t["function"]["name"]
        in ("read_document", "search_documents", "read_file", "view_pages")
    ] + ([audit_bash(folder or AUDIT_DIR)] if code else [])
    readers = self.app_readers()
    if readers:
      tools += MCP_TOOLS
    names = {t["function"]["name"] for t in tools} | {*readers}
    # leave the agent time to act on the findings
    reserve = self.finish_margin + VERIFY_MIN_SEC / 2
    seen, turn, brief, cut = 0, 0, False, ""
    while turn <= turns:
      left = self.session.time_left()
      if left is not None and left < reserve + 30:
        break
      own = bool(then)  # its own results are asked for, not yet the findings
      last = turn == turns or seen > AUDIT_CHARS or (
          own and (turn >= 0.6 * turns or seen > 0.6 * AUDIT_CHARS)
      )
      if last:
        messages.append({
            "role": "user",
            "content": (
                f"{cut}Answer now with your"
                f" {'results so far' if own else 'findings'} (no tool call)."
            ),
        })
      elif cut:
        messages.append({
            "role": "user",
            "content": (
                f"{cut}Go on: use your tools where you still need them, or give"
                f" all your {'results' if own else 'findings'}."
            ),
        })
      cut = ""
      try:
        reply = await self.ask(
            messages,
            "none" if last else "auto",
            reserve,
            tools=tools,
            brief=brief,
        )
      except (openai.OpenAIError, asyncio.TimeoutError) as exc:
        await self.session.log(f"audit call failed: {str(exc)[:200]}")
        if last:
          messages.pop()
        shown = [m for m in messages if image_parts(m.get("content"))]
        if shown and IMAGE_ERROR.search(str(exc)):
          for m in shown:
            strip_images(m, "[these images cannot be shown]")
          tools = [t for t in tools if t["function"]["name"] != "view_pages"]
          names.discard("view_pages")
          continue
        long = [
            m
            for m in messages
            if m["role"] == "tool" and len(m["content"]) > 3 * UNREAD_KEEP
        ]
        if long and CONTEXT_FULL.search(str(exc)):
          # better an answer from the start of each result than none
          for m in long:
            m["content"] = clip(m["content"], 2 * UNREAD_KEEP)
          turn = turns
          continue
        if own:  # go on without results of its own
          messages[2:] = [{"role": "user", "content": then}]
          then = ""
          continue
        break
      await self.report(reply)
      if not (brief or reply.calls or visible(reply.text)):
        # its output went to hidden reasoning: ask for the answer, once
        if last:
          messages.pop()
        brief, turn = True, max(turn, int(0.6 * turns) + 1) if own else turns
        continue
      if reply.finish == "length" and not (brief or reply.calls):
        # the start of an answer, or only a plan of what to check: go on, once
        if last:
          messages.pop()
        messages.append({"role": "assistant", "content": visible(reply.text)})
        brief, cut = True, (
            "Your last reply was cut off at the output limit, so think less"
            " before this one. "
        )
        turn += not last
        continue
      brief = False
      if own and (last or not reply.calls):
        await self.session.log(f"audit: own results after {turn + 1} turn(s)")
        messages += [
            {"role": "assistant", "content": visible(reply.text) or "(none)"},
            {"role": "user", "content": then},
        ]
        then = ""
        turn = min(turn + 1, turns)  # there is always one more answer
        continue
      if last or not reply.calls:
        await self.session.log(f"audit: {turn + 1} turn(s)")
        return visible(reply.text)
      messages.append(reply.message())
      images: list[str] = []
      for call in reply.calls.values():
        args = parse_arguments(call)
        if not isinstance(args, dict):
          result = args
        elif call["name"] not in names:
          result = f"error: there is no tool named {call['name']}"
        elif call["name"] == "mcp_find":
          result = self.find_mcp(str(args.get("query", "")), readers)
        elif not self.may_read(call["name"], args, readers):
          result = (
              "error: you may only read, and only with the tools that your"
              " instructions name"
          )
        else:
          if call["name"] == "bash":
            self.audit_ran_code = True
            args = {
                **args,
                "command": (
                    f"mkdir -p {folder or AUDIT_DIR} &&"
                    f" cd {folder or AUDIT_DIR} || exit 1\n"
                    + str(args.get("command", ""))
                ),
            }
          result = await self.run_tool(
              call["name"], args, audit=True, images=images
          )
        result = clip(result, max(1000, AUDIT_CHARS - seen))
        seen += len(result)
        messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      if images:
        add_images(messages, images)
        seen += 4 * IMAGE_TOKENS * len(images)
      turn += 1
    return ""

  # --- ple-harness: the second engineer ------------------------------------------

  async def copy_project(self) -> list[str]:
    """Copies the project as it is at the start, for the second engineer.

    Returns:
      The folders that were copied, or none if there will be no second engineer.
    """
    size = sum(size for size, _ in self.inventory)
    if size > SECOND_BYTES:
      await self.session.log(f"no second engineer: {size} bytes to copy")
      return []
    result = await self.session.exec(f"to={SECOND_DIR}\n{SECOND_SCRIPT}", 300)
    lines = (result.get("output") or "").splitlines()
    roots = [line for line in lines if line.startswith("/")]
    strange = [p for p in self.named if moved(p, roots) == p]
    if result.get("exit_code") != 0 or not roots or strange:
      # both would write a file that is named outside these folders
      why = f"{', '.join(strange)} not copied" if strange else lines[-1:]
      await self.session.log(f"no second engineer: {str(why)[:300]}")
      return []
    return roots

  async def hire(self, done: bool = False) -> None:
    """Sets the second engineer to work, unless too little time is left.

    Args:
      done: Whether the first one has finished. How long that took says how long
        the second may need.
    """
    self.hired = True
    if not self.roots:
      return
    took, left = time.monotonic() - self.began, self.session.time_left()
    seconds = max(SECOND_SEC, 2 * took) if done else math.inf
    if left is not None and self.total_sec:
      seconds = min(seconds, left - (1 - SECOND_END) * self.total_sec)
    used, cap = self.used(), self.token_cap
    tokens = int(min(0.4 * cap, 0.85 * cap - used, cap - 1.3 * used))
    if (
        seconds < max(VERIFY_MIN_SEC, took / 2 if done else 0)
        or cap
        and tokens < max(cap / 50, used / 2 if done else 0)
    ):
      await self.session.log(
          f"no second engineer: {seconds:.0f} s and {tokens} tokens would be left"
          f" for it, after {took:.0f} s and {used} tokens"
      )
      return
    limited = math.isfinite(seconds)
    session = Desk(
        self.session,
        moved(self.session.instruction, self.roots),
        SECOND_DIR + self.session.workdir,
        time.monotonic() + seconds if limited else None,
    )
    second = Agent(session)
    second.home, second.roots = SECOND_DIR, self.roots
    second.marker, second.scratch = "/tmp/.harness_t1", SECOND_DIR + "/work"
    second.hired, second.rounds, second.gated = True, 0, True
    second.named = [moved(p, self.roots) for p in self.named]
    second.outputs = self.outputs
    second.inventory = [(n, moved(p, self.roots)) for n, p in self.inventory]
    second.index, second.not_indexed = self.index, self.not_indexed
    second.token_cap = tokens if cap else 0
    second.total_sec = seconds if limited else None
    second.finish_margin = (
        min(FINISH_MARGIN_SEC, seconds / 4) if limited else FINISH_MARGIN_SEC
    )
    for name in ("output_ceiling", "context_window", "token_limit", "effort",
                 "can_brief", "responses", "vision_off", "app_kinds"):
      # what the endpoint was found to refuse, and which applications matter
      setattr(second, name, getattr(self, name))
    second.mcp = {name: self.mcp[name] for name in self.app_readers()}
    mcp = second.offer_apps() if second.mcp else ""
    second.opening = moved(self.opening, self.roots).replace(
        "/tmp/work", second.scratch
    )
    second.messages = [
        {
            "role": "system",
            "content": second.system_prompt(mcp, seconds if limited else None)
            + SECOND_PLACE.format(
                roots=", ".join(self.roots), home=SECOND_DIR
            )
            + (SECOND_APPS if self.mcp else ""),
        },
        {"role": "user", "content": second.opening},
    ]
    self.second = second
    self.second_task = asyncio.create_task(second.work_alone())
    await self.session.log(
        f"second engineer: starts after {took:.0f} s, with"
        f" {f'{seconds:.0f} s' if limited else 'no time limit'} and"
        f" {tokens if cap else 'any number of'} tokens"
    )

  async def work_alone(self) -> None:
    """Does the task as the second engineer."""
    try:
      await self.safely(self.mark_start(), None)
      self.last_step = self.began = time.monotonic()
      self.session.final_message = (
          await self.loop() or self.session.final_message
      )
    finally:
      await self.safely(self.pack(), None)
      await self.session.log(
          f"{self.totals['calls']} calls, input {self.totals['input']} (cached"
          f" {self.totals['cached']}), output {self.totals['output']};"
          f" {self.turns} turns, {time.monotonic() - self.began:.0f} s"
      )

  async def dismiss(self) -> None:
    """Stops the second engineer if it is still at work."""
    task, self.second_task = self.second_task, None
    if task is None:
      return
    if not task.done():
      task.cancel()
      await asyncio.wait({task}, timeout=20)
    if task.done() and not task.cancelled() and task.exception():
      exc = task.exception()
      await self.session.log(
          f"second engineer failed: {type(exc).__name__}: {exc}"[:500]
      )

  async def second_done(self) -> list[str]:
    """Waits until the second engineer is done; returns its files."""
    if not self.hired:
      await self.hire(done=True)
    if self.second_task:
      left = self.second.session.time_left()
      await asyncio.wait(
          {self.second_task},
          timeout=None if left is None else max(0, left) + SECOND_GRACE,
      )
      await self.dismiss()
    if self.second is None:
      return []
    _, files = await self.second.inspect_outputs()
    return files

  async def second_opinion(self) -> tuple[str, list[str]]:
    """Returns what the auditor is told of the second engineer's work.

    Returns:
      The text and the second engineer's files. Both are empty if there is
      nothing to compare with.
    """
    files, second = await self.second_done(), self.second
    if second is None:
      return "", []
    summary = second.session.final_message
    await self.session.log(
        f"second engineer: {len(files)} files, a summary of"
        f" {len(summary)} characters"
    )
    if not files and not summary:
      return "", []
    return (
        SECOND_NOTE.format(
            files=await second.texts(files), summary=summary or "(none)"
        ),
        files,
    )

  async def adopt(self) -> None:
    """Delivers the second engineer's files where the first one left none.

    If the first one broke off, the second gets the time it needs before that.
    """
    left = self.session.time_left()
    if not self.roots or not self.turns or (left is not None and left < 15):
      return
    _, files = await self.inspect_outputs()
    missing = [name.rstrip("/") for name in await self.missing_names()]
    if not missing and (files or self.mcp_used):
      return
    for copy in await self.second_done():
      path = copy[len(SECOND_DIR):]
      if files and not any(
          path == name or path.startswith(name + "/")
          if name.startswith("/")
          else path.endswith("/" + name)
          for name in missing
      ):
        continue
      # a text that names a file has to name it where the project has it
      await self.session.exec(
          f"from={shlex.quote(copy)}; to={shlex.quote(path)};"
          f" mkdir -p {shlex.quote(posixpath.dirname(path))};"
          f" if grep -Iq . \"$from\"; then sed 's#{SECOND_DIR}/#/#g' \"$from\""
          ' > "$to"; else cp -p "$from" "$to"; fi',
          60,
      )
      await self.session.log(f"delivered the second engineer's {path}")

  # --- ple-harness: checks of the produced files --------------------------------

  @staticmethod
  def listed(broken: dict[str, list[str]], notes: dict[str, list[str]]) -> str:
    """Formats check results, broken files first."""
    lines = [f"- BROKEN {p}: {t}" for p, ts in broken.items() for t in ts]
    lines += [f"- {p}: {t}" for p, ts in notes.items() for t in ts]
    return "\n".join(lines[:60])

  async def check_outputs(
      self, files: list[str]
  ) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Opens the produced files and keeps a copy of those that are good.

    Args:
      files: Files changed during the task.

    Returns:
      (broken, notes): messages by path. A broken file cannot be used as a
      file of its type; a note is a sign that something was left undone.
    """
    broken: dict[str, list[str]] = {}
    notes: dict[str, list[str]] = {}
    crcs: dict[str, int] = {}
    archives: dict[str, bytes] = {}
    good: list[str] = []
    end = time.monotonic() + CHECK_SEC
    formulas = bool(re.search(r"\bformulas?\b", self.session.instruction, re.I))
    self.packed = set()
    files = self.delivered(files)
    # what gets delivered first
    files.sort(key=lambda f: not self.wanted(f) and engtools.ext(f) != ".zip")
    for path in files[:CHECK_FILES]:
      if time.monotonic() > end:
        break
      try:
        data = await self.fetch(path, cache=False)
      except (taskbridge.TaskError, ValueError, RuntimeError):
        continue  # too large, or gone since the listing
      crcs[path] = checks.crc(data)
      if len(data) > CHECK_FILE_BYTES:
        continue
      unsure = False
      try:
        bad, more = await convert(checks.check_file, path, data, True, formulas)
      except ValueError as exc:  # no verdict: neither broken nor good
        bad, more, unsure = [], [f"could not be checked: {exc}"], True
      if engtools.ext(path) == ".zip":
        try:  # one bad file inside does not hide the others
          self.packed |= await convert(checks.zip_names, data)
          archives[path] = data
        except ValueError:  # not an archive at all
          pass
      elif engtools.ext(path) == ".ifc" and not bad:
        more = more + await self.check_ifc(data)
      if bad:
        broken[path] = bad
      elif not unsure:
        good.append(path)
      if more:
        notes[path] = more
    for path, data in archives.items():
      try:
        drift = await convert(checks.zip_drift, path, data, crcs)
      except ValueError:
        continue
      if drift:
        notes[path] = notes.get(path, []) + drift[:5]
    await self.keep(good)
    return broken, notes

  async def check_ifc(self, data: bytes) -> list[str]:
    """Looks for intersecting building services in an IFC model.

    The geometry runs in its own process, which is stopped after two minutes.
    """
    with tempfile.NamedTemporaryFile(suffix=".ifc") as f:
      f.write(data)
      f.flush()
      code, out, _ = await run_python(120, checks.__file__, "--ifc", f.name)
    m = re.search(rb"^IFC_REPORT (.*)$", out, re.M)
    if not m:
      why = "stopped after 120 s" if code is None else f"failed (exit {code})"
      await self.session.log(f"IFC check {why}")
      return []
    report = json.loads(m.group(1))
    if report.get("error"):
      return [report["error"]]
    if not report["clash_count"]:
      return []
    return [
        f"{report['clash_count']} intersection(s) between building services"
        " and other elements (check whether each is intended): "
        + "; ".join(report["clashes"])
    ]

  async def keep(self, files: list[str]) -> None:
    """Copies good deliverables aside, over their earlier copies.

    A file that is now broken or gone keeps the copy made while it was good.
    """
    if not files:
      return
    slots = dict(self.kept)
    for p in files:
      slots.setdefault(p, f"{KEEP_DIR}/{len(slots):03d}")
    # by way of a new name: a full disk must not spoil the older copy
    script = f"mkdir -p {KEEP_DIR}" + "".join(
        f" && cp -p {shlex.quote(p)} {KEEP_DIR}/new"
        f" && mv -f {KEEP_DIR}/new {slots[p]}"
        for p in files
    )
    try:
      result = await self.session.exec(script, 60)
    except taskbridge.TaskError as exc:
      await self.session.log(f"could not keep copies: {exc}")
      return
    if result.get("exit_code") == 0:
      self.kept = slots

  async def gate(self) -> str:
    """Checks the files once more when the agent gives its final answer.

    Returns:
      What makes a deliverable unusable, or "" to accept the answer. It sends
      the agent back at most once.
    """
    if not FILE_CHECKS or self.gated or self.wrap_turns is not None:
      return ""
    left = self.session.time_left()
    if left is not None and left < self.finish_margin + VERIFY_MIN_SEC / 2:
      return ""
    named, files = await self.inspect_outputs()
    broken, _ = await self.check_outputs(files)
    problems = self.listed(broken, {})
    if not files and not self.mcp_used and self.epoch:
      missing = [n[8:] for n in named.split("\n") if n.startswith("MISSING ")]
      problems = "- no file was created or changed in the project folders" + (
          "; missing: " + ", ".join(missing[:10]) if missing else ""
      )
    if problems:
      self.gated = True
      await self.session.log(f"file gate: {problems[:600]}")
    return problems

  async def restore(self) -> None:
    """Puts back a kept deliverable that is now broken, or missing if named."""
    if not self.kept:
      return
    left = self.session.time_left()
    end = time.monotonic() + min(60, max(0, (left or 60) / 2))
    for path, copy in self.kept.items():
      if time.monotonic() > end:
        return
      try:
        data = await self.fetch(path, cache=False)
        # an archive with one bad file may still hold better work than its
        # older copy
        bad, _ = await convert(checks.check_file, path, data, False)
      except (taskbridge.TaskError, RuntimeError):
        # the agent may have removed a scratch file on purpose
        bad = ["is missing"] if self.wanted(path) else []
      except ValueError:
        continue
      if bad:
        try:
          await self.session.exec(
              f"mkdir -p {shlex.quote(posixpath.dirname(path))};"
              f" cp -p {copy} {shlex.quote(path)}",
              30,
          )
        except taskbridge.TaskError as exc:
          await self.session.log(f"could not restore {path}: {exc}")
          return
        await self.session.log(f"restored {path}, which {bad[0][:200]}")

  async def pack(self) -> None:
    """Makes an archive that the task asks for if the agent did not get to it.

    It holds what was written beside its place. Without it a grader would find
    nothing at all.
    """
    left = self.session.time_left()
    if not self.epoch or (left is not None and left < 15):
      return
    named, files = await self.inspect_outputs()
    missing = [n[8:] for n in named.splitlines() if n.startswith("MISSING ")]
    missing += [
        self.path(o)
        for o in self.outputs
        if not any(p.endswith("/" + o) for p in missing + files)
    ]
    for path in missing:
      folder = posixpath.dirname(path)
      inside = [
          f
          for f in files
          if f.startswith(folder + "/") and engtools.ext(f) != ".zip"
      ]
      if engtools.ext(path) != ".zip" or not inside or folder == "/":
        continue
      # a folder that holds all of them is where the agent collected them
      root = posixpath.commonpath([posixpath.dirname(f) for f in inside])
      packed = io.BytesIO()
      with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        for f in inside:
          try:
            data = await self.fetch(f, cache=False)
          except (taskbridge.TaskError, ValueError, RuntimeError):
            continue
          if packed.tell() + len(data) <= MAX_FETCH_BYTES:
            archive.writestr(posixpath.relpath(f, root), data)
      await self.session.write_file(path, packed.getvalue())
      await self.session.log(f"packed {len(inside)} file(s) as {path}")

  def unopened(self, changed: list[str]) -> list[str]:
    """Returns the project files that no tool call of the agent named."""
    skip = set(changed)
    items = []
    for size, path in self.inventory:
      kind = engtools.ext(path)
      name = posixpath.basename(path)
      if kind not in PROJECT_EXT or path in skip or not size:
        continue
      # a name, or a pattern such as *.pdf, in any tool call
      if name in self.touched or f"*{kind}" in self.touched.lower():
        continue
      items.append(path)
    return items

  def coverage(self, changed: list[str]) -> str:
    """Lists project files and task applications the agent never used."""
    items = self.unopened(changed)
    lines = [f"- {p}" for p in items[:40]]
    if len(items) > 40:
      lines.append(f"- ... and {len(items) - 40} more files")
    servers = {server.name for server, _ in self.mcp.values()}
    if servers - self.mcp_used:
      lines.append(
          "- the task's own tools of: "
          + ", ".join(sorted(servers - self.mcp_used))
      )
    return "\n".join(lines)

  # --- ple-harness: document tools ---------------------------------------------

  async def build_index(self) -> checks.DocIndex:
    """Reads the project's documents, as they were at the start, once."""
    if self.index is not None:
      return self.index
    self.index = checks.DocIndex()
    started = time.monotonic()
    docs = [
        (size, path)
        for size, path in self.inventory
        if engtools.ext(path) in INDEX_EXT
    ]
    why = []
    # one at a time: pdfium must not run in two threads
    for n, (size, path) in enumerate(docs):
      if n >= INDEX_FILES or time.monotonic() - started > INDEX_SEC:
        self.not_indexed += [p for _, p in docs[n:]]
        break
      if size > INDEX_FILE_BYTES:
        self.not_indexed.append(path)
        continue
      try:
        data = await self.fetch(path, cache=False)
        text = await (
            self.cad_tables("--dxf-words", data, 5000)
            if engtools.ext(path) == ".dxf"
            else convert(engtools.index_text, path, data, 5000)
        )
      except (taskbridge.TaskError, ValueError, RuntimeError) as exc:
        self.not_indexed.append(path)
        why.append(f"{path}: {str(exc)[:150]}")
        continue
      self.index.add(path, text)
    marked = sum(
        any(MARKED.search(line) for _, line in lines)
        for lines in self.index.docs.values()
    )
    await self.session.log(
        f"indexed {len(self.index.docs)} documents in"
        f" {time.monotonic() - started:.0f} s; {len(self.not_indexed)} left out;"
        f" {marked} with comments, markups or tracked changes"
    )
    if why:
      await self.session.log("not read: " + "; ".join(why[:10]))
    return self.index

  async def search_documents(self, query: str) -> str:
    index = await self.build_index()
    if not index.docs:
      return "error: there are no documents to search; use bash (grep)"
    text = self.here(index.search(str(query))) or "no line matches"
    if self.not_indexed:
      text += (
          f"\n[not searched ({len(self.not_indexed)}): "
          + self.here(", ".join(self.not_indexed[:15]))
          + "]"
      )
    return text

  def here(self, text: str) -> str:
    """Gives the project's paths in `text` as this engineer knows them."""
    return moved(text, self.roots) if self.home else text

  async def sweep(self) -> str:
    """Lists lines by which one document changes what another requires."""
    if not self.inventory and not self.app_records:
      return ""
    index = await self.build_index()
    return index.search(checks.CHANGE, limit=40, per_file=4, width=240)

  async def fetch(self, path: str, cache: bool = True) -> bytes:
    """Reads a file's bytes from the task container, in parts if large.

    Args:
      path: The file's path.
      cache: Whether a repeat read of the same path and size may reuse the
        last bytes (for zooming into one drawing several times). Text reads
        always fetch, so a rewritten deliverable is never shown stale.
    """
    path = self.path(path)
    result = await self.session.read_result(path)
    if not result.get("ok"):
      raise taskbridge.TaskError(result.get("error") or f"cannot read {path}")
    size = int(result.get("size") or 0)
    key = f"{path}:{size}"
    if cache and key in self._doc_cache:
      return self._doc_cache[key]
    if not result.get("truncated"):
      data = base64.b64decode(result["content_b64"])
    else:
      if size > MAX_FETCH_BYTES:
        raise ValueError(
            f"{path} is {size} bytes, too large for this tool; use bash"
        )
      prefix = f"/tmp/.harness_split_{abs(hash(path)) % 10**8}_"
      out = await self.session.exec(
          f"rm -f {prefix}* && split -b 8000000 -d -a 3 {shlex.quote(path)}"
          f" {prefix} && ls {prefix}*",
          120,
      )
      chunks = sorted((out.get("output") or "").split())
      if out.get("exit_code") != 0 or not chunks:
        raise ValueError(f"could not split {path} for reading")
      data = b"".join([await self.session.read_file(c) for c in chunks])
      await self.session.exec(f"rm -f {prefix}*", 30)
    self._doc_cache = {key: data}  # keep the last file for repeated views
    return data

  async def to_text(self, path: str, data: bytes, args: dict[str, Any]) -> str:
    """Converts a file's bytes to text with engtools or cadtools."""
    rows = taskbridge.positive_int(args.get("max_rows"), 400, 5000)
    sheet = str(args.get("sheet") or "") or None
    kind = engtools.ext(path)
    if kind in (".ifc", ".dxf"):
      return await self.cad_tables(f"--{kind[1:]}", data, rows, sheet)
    return await convert(
        engtools.to_text,
        path,
        data,
        args.get("pages"),
        sheet,
        rows,
        bool(args.get("formulas")),
    )

  async def cad_tables(
      self, kind: str, data: bytes, rows: int, only: str | None = None
  ) -> str:
    """Lists a CAD file's contents, from a process that can be stopped.

    Args:
      kind: `--ifc`, `--dxf`, or `--dxf-words` for a drawing's texts only.
      data: The file's bytes.
      rows: Most rows of a table.
      only: One element type or layer; default all.

    Returns:
      The tables.
    """
    with tempfile.NamedTemporaryFile(suffix=".cad") as f:
      f.write(data)
      f.flush()
      code, out, err = await run_python(
          120, cadtools.__file__, kind, f.name, str(rows),
          *([only] if only else []),
      )
    if code is None:
      raise ValueError(
          "the file is too large to list here; read it in the container (e.g."
          " with ifcopenshell or ezdxf)"
      )
    if code or not out.strip():
      raise ValueError(
          "could not list the file:"
          f" {err.decode('utf-8', 'replace').strip()[-300:] or code}"
      )
    return out.decode("utf-8", "replace")

  async def read_document(self, path: str, **args: Any) -> str:
    self.hinted.add(engtools.ext(path))
    text = await self.to_text(path, await self.fetch(path, cache=False), args)
    offset = max(0, int(args.get("offset") or 0))
    # with the note it must fit in one result, or clip() cuts out the middle
    end = offset + TOOL_RESULT_CHARS - 200
    window = text[offset:end]
    if end < len(text):
      window += (
          f"\n[... {len(text) - end} more characters: call again with"
          f" offset={end}, or choose pages/sheet]"
      )
    return window

  async def view_pages(
      self, path: str, images: list[str] | None = None, **args: Any
  ) -> str:
    data = await self.fetch(path)
    urls, note = await convert(
        engtools.render, path, data, args.get("pages"), args.get("crop")
    )
    (self.pending_images if images is None else images).extend(urls)
    return f"{note}; the image(s) follow after the tool results."

  async def write_office(self, path: str, content: Any) -> str:
    kind = engtools.ext(path)
    if kind == ".docx":
      if not isinstance(content, str):
        content = json.dumps(content)
      data = await convert(engtools.markdown_to_docx, content)
    elif kind == ".xlsx":
      data = await convert(engtools.sheets_to_xlsx, content)
    else:
      return "error: write_office writes .docx or .xlsx files"
    size = await self.session.write_file(self.path(path), data)
    text = f"{path} now holds {size} bytes ({kind[1:]})"
    if kind == ".xlsx":
      text += "; " + await convert(engtools.sheets_summary, data)
    return text

  def note(self, action: str, text: str = "") -> str:
    if action == "set":
      self.notes = text
    elif action == "add":
      self.notes = (self.notes + "\n" + text).strip()
    elif action != "show":
      return "error: action is add, set or show"
    if action != "show":
      return f"notes saved ({len(self.notes.splitlines())} lines)"
    return self.notes or "(no notes yet)"

  def attach_images(self) -> None:
    """Adds rendered pages as a user message; older images become a note."""
    if not self.pending_images:
      return
    add_images(self.messages, self.pending_images)
    self.pictured += 1
    self.pending_images = []

  async def finish(self, why: str) -> str:
    """Prompts the model for a final summary without tools when time is up.

    Args:
      why: Reason string prepended to the wrap-up prompt.

    Returns:
      The final summary text, falling back to `self.session.final_message`.
    """
    await self.session.log(f"stopping: {why}")
    self.brief = max(1, self.brief)  # a few seconds are no time to think
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop working now and answer with your final "
            "summary: what you delivered, where, and the key results."
        ),
    })
    left = self.session.time_left()
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at
    # least 5
    reserve = (
        0 if left is None else left - max(5, taskbridge.time_share(left, 30))
    )
    try:
      text = visible(
          (
              await self.complete(tool_choice="none", reserve=reserve, head="")
          ).text
      )
    except (CutOff, openai.OpenAIError, OutOfTime):
      text = ""
    return text or self.session.final_message

  async def connect_mcp(self) -> str:
    """Connects to the task's MCP servers and registers their tools.

    Exposes a small set of MCP tools directly as OpenAI functions; for larger
    tool sets, lists their names in the system prompt and exposes `mcp_find`
    and `mcp_call`.

    Returns:
      The system-prompt section describing the available MCP tools.
    """
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(
          f"MCP server {server.name}: {len(server.tools)} tools"
      )
    return self.offer_apps() if self.mcp else ""

  def offer_apps(self) -> str:
    """Offers the applications' tools; returns what the prompt says of them."""
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    if (
        len(json.dumps(functions)) <= DIRECT_MCP_CHARS
        and len(self.tools) + len(functions) <= MAX_TOOLS
    ):
      self.tools += functions
      return MCP_DIRECT
    self.tools += MCP_TOOLS
    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    return MCP_CATALOG.format(
        catalog="\n".join(
            f"{s}: {', '.join(names)}" for s, names in servers.items()
        )
    )

  def mcp_name(self, name: str) -> str:
    """Finds the tool that a name without its server's prefix means."""
    if name in self.mcp:
      return name
    same = [n for n, (_, t) in self.mcp.items() if t["name"] == name]
    return same[0] if len(same) == 1 else name

  async def use_app(
      self, name: str, args: dict[str, Any], audit: bool = False,
      images: list[str] | None = None,
  ) -> str:
    """Runs a tool of the task's applications for the agent or the auditor."""
    server, t = self.mcp[name]
    if not audit:
      self.mcp_used.add(server.name)
    left = self.session.time_left()
    call = server.call(t["name"], await self.file_args(args))
    try:
      text, files = await (
          call
          if left is None
          else asyncio.wait_for(call, max(1, left - self.finish_margin))
      )
      result = await self.app_result(t["name"], text, files, images)
    except asyncio.TimeoutError:
      result = "error: no answer before the task's time was up"
    except (taskbridge.TaskError, RuntimeError) as exc:
      result = f"error: {exc}"  # it may have been done all the same
    if result.startswith("error") and apps.misfit(t, args):
      schema = json.dumps(t.get("inputSchema") or {}, ensure_ascii=False)
      result += f"\nThe parameters of {name}: {clip(schema, 4000)}"
    if apps.changed(t, args):
      self.app_kinds.add(apps.split_name(t["name"])[0])
      self.app_calls.append(
          f"- {t['name']} {clip(json.dumps(args, ensure_ascii=False), 700)} ->"
          f" {clip(' '.join(result.split()), 240)}"
      )
    return result

  async def app_result(
      self, tool: str, text: str, files: list[tuple[str, bytes]],
      images: list[str] | None = None,
  ) -> str:
    """Turns an application's answer into a tool result.

    Its images follow after the tool results, as those of view_pages do. Other
    files, and a text too long to show, are kept in the task container: calling
    the application again would give the same shortened text.
    """
    shown = hidden = 0
    for kind, data in files:
      if not kind.startswith("image/"):
        path = await self.keep_answer(tool, data, kind)
        text += f"\n[a file of {len(data)} bytes ({kind}), kept as {path}]"
        continue
      if not VISION or self.vision_off or shown >= APP_IMAGES:
        hidden += 1
        continue
      try:
        urls, _ = await convert(engtools.render, "image", data)
      except ValueError as exc:
        text += f"\n[an image that cannot be shown: {exc}]"
        continue
      (self.pending_images if images is None else images).extend(urls)
      shown += 1
    if shown:
      text += f"\n[{shown} image(s) follow after the tool results]"
    if hidden:
      text += f"\n[{hidden} image(s) not shown]"
    text = text.strip()
    if len(text) <= TOOL_RESULT_CHARS:
      return text
    path = await self.keep_answer(tool, text, "text/plain")
    note = (
        f"[{len(text)} characters, shortened here; all of it is in {path}: search"
        " it with bash]\n"
    )
    # room for the line that clip() puts where it cuts
    return note + clip(text, TOOL_RESULT_CHARS - len(note) - 60)

  async def keep_answer(self, tool: str, data: bytes | str, kind: str) -> str:
    """Writes a long or binary answer to a file; returns where it is."""
    self.app_files += 1
    name = re.sub(r"[^A-Za-z0-9_-]", "_", tool)[:60]
    end = ".txt" if kind == "text/plain" else mimetypes.guess_extension(kind)
    path = (
        f"{self.home or ''}{APP_RESULTS}/{self.app_files:03d}_{name}"
        f"{end or '.bin'}"
    )
    try:
      await self.session.write_file(path, data)
    except taskbridge.TaskError as exc:
      return f"(could not be written: {exc})"
    return path

  # --- ple-harness: what the applications hold ----------------------------------

  async def survey_apps(self) -> str:
    """Lists what the task's applications hold, and reads their records.

    An agent that only looks at the files misses what a wiki page, a comment or
    a work package says. Each record's text goes to a file in the task container
    and into the index of search_documents, so that one search covers
    everything. A record with the text of a project file is only named, with
    what it says that the file does not. Only tools that list or read are
    called.

    Returns:
      The lists, for the first prompt, or "" if there are none.
    """
    await self.safely(self.build_index(), None)
    if self.index is None:
      self.index = checks.DocIndex()
    known = {
        path: apps.words(" ".join(text for _, text in lines))
        for path, lines in self.index.docs.items()
    }
    began = time.monotonic()
    end = began + SURVEY_SEC
    disk = [path for _, path in self.inventory]
    lists = []
    for name, (server, t) in self.mcp.items():
      args = apps.list_arguments(t)
      if args is None or len(lists) >= SURVEY_LISTS or time.monotonic() > end:
        continue
      records = await self.app_rows(server, t, args, end)
      if argument := apps.folder_argument(t):
        look = (
            self.in_folders  # files, and the folders that hold more of them
            if apps.with_paths(records, "")
            else self.in_each_folder
        )
        records = await look(server, t, args, argument, records, end)
      if records:
        lists.append((name, server, t, records))
        self.app_kinds.add(apps.split_name(t["name"])[0])
    new, people, copies = [], [], []
    for name, (server, t) in self.mcp.items():
      if tables := await self.app_tables(server, t, end):
        new.append(
            [f"{name}: a database with {len(tables)} tables and their columns"]
            + [f"{table}: {', '.join(cols)}" for table, cols in tables.items()]
        )
        self.app_kinds.add(apps.split_name(t["name"])[0])
    comments: dict[str, list[dict[str, str]]] = {}
    # the short lists first: if time runs out, more kinds of records are read
    for name, server, t, records in sorted(lists, key=lambda e: len(e[3])):
      more = "+" if len(records) >= SURVEY_ROWS else ""
      head = f"{name}: {len(records)}{more} records"
      if apps.settings(t):
        people.append(f"{head}: {apps.by_name(records)}")
        continue
      other = apps.not_on_disk(records, disk)
      if other is not None:
        head += ", files that the project folders have too"
        if other:
          new.append(
              [f"{head}, except these {len(other)}"] + apps.table(other)
          )
        else:
          copies.append([head])
        continue
      read = apps.reader(t, server.tools)
      first = read[1] if read else ""
      entries = await self.read_records(server, t, records, end)
      if entries is None:  # the list itself says all there is
        new.append([head] + apps.table(records, first=first))
        continue
      shown = dict(enumerate(records, 1))  # those that no file repeats
      texts, same = {}, []
      for n, (data, details) in enumerate(entries, 1):
        title = apps.title(records[n - 1])
        for tool_, detail in details:
          comments.setdefault(tool_, []).append(apps.remark(title, detail))
        mine = apps.words(apps.main_text(data))
        path = apps.copy_of(mine, known)
        if path is None:
          shown[n] = apps.with_text(records[n - 1], data)
          texts[n] = apps.record_text(data)
          continue
        del shown[n]
        extra = apps.only_here(mine, known[path] + apps.words(path + title))
        about = apps.about(records[n - 1])
        if extra:
          extra = f"not in {path}: {', '.join(extra[:12])}"
        if extra or about:
          same.append((not extra, " | ".join(filter(None, (title, extra, about)))))
      count = len(entries) - len(texts)
      if count:
        copies.append(
            [f"{name}: {count} records have the text of a project file"]
            + [line for _, line in sorted(same, key=lambda e: e[0])]
        )
        head += f", {count} of them with the text of a project file"
      if shown:
        folder = await self.keep_records(t["name"], texts)
        if folder:
          head += f",{' the others' if count else ''} as text in {folder}/<n>.txt"
        if folder and time.monotonic() > end:
          head += " (time ran out: read the ones you need with the tools)"
        new.append(
            [head] + apps.table([*shown.values()], [*shown] if folder else None, first)
        )
    for tool_, said in comments.items():
      text = "\n".join(" | ".join(filter(None, c.values())) for c in said)
      folder = await self.keep_records(tool_, {1: text})
      head = f"{self.mcp_name(tool_)}: {len(said)} records, in no project file"
      new.insert(
          0,
          [head + (f", in full in {folder}/1.txt" if folder else "")]
          + apps.table(said, None, "", ("on", "by", "date"), SURVEY_COMMENT_CHARS),
      )
    if people:
      people.insert(0, "People and settings, by name only:")
    for path, text in self.app_records:
      self.index.add(path, text)
    self.app_heads = [block[0] for block in new + copies]
    await self.session.log(
        f"applications: {len(lists)} lists, {len(self.app_records)} texts that"
        f" no file has, read in {time.monotonic() - began:.0f} s"
    )
    return apps.fit([*new, *([people] if people else []), *copies], SURVEY_CHARS)

  async def survey_call(
      self, server: MCPServer, t: dict[str, Any], args: dict[str, Any],
      end: float,
  ) -> dict[str, Any]:
    """Calls a reading tool for the survey; returns {} if it does not work."""
    wait = min(SURVEY_CALL_SEC, end - time.monotonic())
    if wait <= 0:
      return {}
    try:
      result = await asyncio.wait_for(
          server.ask(t["name"], apps.wrapped(args, apps.arguments(t)[2])), wait
      )
    except (
        taskbridge.TaskError, RuntimeError, ValueError, asyncio.TimeoutError
    ):
      return {}
    return {} if apps.failure(result) else result

  async def app_rows(
      self, server: MCPServer, t: dict[str, Any], args: dict[str, Any],
      end: float,
  ) -> list[dict[str, Any]]:
    """Returns the records that a list tool lists, page by page."""
    records: list[dict[str, Any]] = []
    more: dict[str, Any] | None = args
    while more is not None and len(records) < SURVEY_ROWS:
      result = await self.survey_call(server, t, more, end)
      if not result and more and not records:  # its limit may be lower
        more = {}
        result = await self.survey_call(server, t, more, end)
      data = apps.payload(result)
      page = apps.rows(data)
      if not page:
        break
      records += page
      more = apps.next_arguments(t, more, data, len(page), len(records))
    return records[:SURVEY_ROWS]

  async def app_tables(
      self, server: MCPServer, t: dict[str, Any], end: float
  ) -> dict[str, list[str]]:
    """Returns the tables of a database that a tool runs SQL on, if any."""
    argument = apps.sql_argument(t)
    if not argument:
      return {}
    result = await self.survey_call(server, t, {argument: apps.COLUMNS_SQL}, end)
    return apps.tables(apps.payload(result)) if result else {}

  async def in_each_folder(
      self, server: MCPServer, t: dict[str, Any], args: dict[str, Any],
      argument: str, records: list[dict[str, Any]], end: float,
  ) -> list[dict[str, Any]]:
    """Lists every folder of a list that shows one folder at a time.

    A mailbox is the usual case: unless it is told otherwise, its list shows the
    inbox only, and nothing says that there is more.

    Args:
      server: The tool's server.
      t: The list tool.
      args: What it was given for the first list.
      argument: The one that says which folder to list.
      records: The first list.
      end: When to stop.

    Returns:
      The records of all folders, each with the name of its folder.
    """
    lister = apps.folder_lister(t, server.tools)
    folders = await self.app_rows(server, lister, {}, end) if lister else []
    slots = asyncio.Semaphore(SURVEY_AT_ONCE)

    async def inside(folder: dict[str, Any]) -> list[dict[str, Any]]:
      value = apps.folder_value(argument, folder)
      if value is None:
        return []
      async with slots:
        rows = await self.app_rows(server, t, {**args, argument: value}, end)
      return [{"folder": apps.title(folder), **r} for r in rows]

    pages = await asyncio.gather(*map(inside, folders[:SURVEY_FOLDERS]))
    found: dict[str, dict[str, Any]] = {}
    for r in [r for page in pages for r in page] + records:
      same = {k: v for k, v in r.items() if k != "folder"}
      found.setdefault(json.dumps(same, sort_keys=True, default=str), r)
    return list(found.values())[:SURVEY_ROWS]

  async def in_folders(
      self, server: MCPServer, t: dict[str, Any], args: dict[str, Any],
      argument: str, records: list[dict[str, Any]], end: float,
  ) -> list[dict[str, Any]]:
    """Looks into the folders that a list tool lists, and those inside them.

    Args:
      server: The tool's server.
      t: The list tool.
      args: What it was given for the first list.
      argument: The one that says which folder to list.
      records: The first list.
      end: When to stop.

    Returns:
      The files in all the folders, and the folders in which none were found.
    """
    slots = asyncio.Semaphore(SURVEY_AT_ONCE)

    async def inside(path: str) -> list[dict[str, Any]]:
      async with slots:
        rows = await self.app_rows(server, t, {**args, argument: path}, end)
        return apps.with_paths(rows, path)

    records = apps.with_paths(records, str(args.get(argument) or ""))
    found: dict[str, dict[str, Any]] = {}
    looked: set[str] = set()
    while records and len(found) < SURVEY_ROWS:
      folders = {}
      for r in records:
        path = r["path"]
        if not apps.is_folder(r):
          found[path] = r
        elif path not in looked:
          folders[path] = r
      if len(looked) + len(folders) > SURVEY_FOLDERS:
        found.update(folders)
        break
      looked.update(folders)
      pages = await asyncio.gather(*map(inside, folders))
      found.update(
          (path, r) for (path, r), page in zip(folders.items(), pages) if not page
      )
      records = [r for page in pages for r in page]
    return list(found.values())[:SURVEY_ROWS]

  async def read_records(
      self, server: MCPServer, t: dict[str, Any],
      records: list[dict[str, Any]], end: float,
  ) -> list[tuple[Any, list[tuple[str, dict[str, Any]]]]] | None:
    """Reads the records of a list, and what belongs to each, such as comments.

    Returns:
      For each record what its tool answered, or the record itself if there is
      no such tool or no time left, and [(name of the tool that lists what
      belongs to it, one entry)]. None if the list itself says all there is.
    """
    read = apps.reader(t, server.tools)
    more = apps.details(t, server.tools)
    if not (
        read or more or any(len(apps.record_text(r)) > 400 for r in records)
    ):
      return None
    slots = asyncio.Semaphore(SURVEY_AT_ONCE)

    async def one(record: dict[str, Any]) -> Any:
      async with slots:
        data, found = record, []
        for tool_, argument in ([read] if read else []) + more:
          value = apps.value_for(argument, t, record)
          if value is None:
            continue
          result = await self.survey_call(server, tool_, {argument: value}, end)
          if not result:
            continue
          answer = apps.payload(result)
          if read and tool_ is read[0]:
            data = answer
          else:
            found += [(tool_["name"], entry) for entry in apps.rows(answer)]
        return data, found

    room = SURVEY_RECORDS - self.app_read
    self.app_read += min(len(records), room)
    return await asyncio.gather(*map(one, records[: max(0, room)]))

  async def keep_records(self, tool: str, texts: dict[int, str]) -> str:
    """Writes the texts of an application's records to files, and keeps them.

    Args:
      tool: The tool that listed the records.
      texts: The texts, by the number of the record in its list.

    Returns:
      The folder of the files, or "" if they could not be written.
    """
    folder = f"{APP_RECORDS}/{re.sub(r'[^A-Za-z0-9_-]', '_', tool)}"
    written = bool(texts)
    for n, text in texts.items():
      path = f"{folder}/{n}.txt"
      if written:
        try:
          await self.session.write_file(path, text + "\n")
        except taskbridge.TaskError as exc:
          await self.session.log(f"applications: {path} not written: {exc}")
          written = False
      # search_documents has every text, but may not name a file that is not there
      self.app_records.append((path if written else f"{tool} record {n}", text))
    return folder if written else ""

  def app_readers(self) -> list[str]:
    """Names the tools that can read, of the applications worth a look."""
    return [
        name
        for name, (_, t) in self.mcp.items()
        if apps.split_name(t["name"])[0] in self.app_kinds
        and (apps.sql_argument(t) or not apps.changes(t))
    ]

  def may_read(
      self, name: str, args: dict[str, Any], readers: list[str]
  ) -> bool:
    """Whether the auditor may make this call; its other tools are its own."""
    if name == "mcp_call":
      name, args = str(args.get("tool", "")), args.get("arguments")
      if isinstance(args, str):
        args = parse_arguments({"arguments": args})
      name = self.mcp_name(name)
      if name not in readers:
        return False
    if name not in self.mcp:
      return True
    return not apps.changed(self.mcp[name][1], args if isinstance(args, dict) else {})

  def find_mcp(self, query: str, among: list[str] | None = None) -> str:
    """Finds MCP tools matching `query` and formats their schemas.

    Returns as many matching tool schemas as fit within `TOOL_RESULT_CHARS`
    (always at least one, without truncating any individual schema).

    Args:
      query: Tool name or search keywords.
      among: The names of the tools to look at; default all.

    Returns:
      Formatted descriptions and JSON parameter schemas of matching tools.
    """
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item):
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(
            (e for e in self.mcp.items() if among is None or e[0] in among),
            key=score,
            reverse=True,
        )[:8]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; the names are listed in the system"
          " prompt"
      )
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > TOOL_RESULT_CHARS:
      found.pop()
    return "\n\n".join(found)

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float | None = None,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion with retries and context-limit recovery.

    Stops streaming `reserve` seconds before the task deadline. Automatically
    adapts token limit parameters, shrinks output ceilings, or compacts the
    conversation when the endpoint reports a context-length error.

    Args:
      tool_choice: OpenAI `tool_choice` value (`"auto"` or `"none"`).
      reserve: Seconds before the task deadline at which to cut off the call.
      head: Prefix text from a prior length-truncated reply, if continuing.

    Returns:
      The completed `Reply` object.

    Raises:
      OutOfTime: If a transient error occurs and there is not enough time left
        to wait and retry.
      CutOff: If the response is still streaming when `reserve` is reached.
      openai.APIError: If a non-retryable API error occurs or retries are
        exhausted.
      StreamCut: If every stream, retries included, ends without a finish
        reason.
    """
    reserve = self.finish_margin if reserve is None else reserve
    waits = iter(RETRY_WAITS)
    began, waited, failed = time.monotonic(), 0, 0
    worked = self.turns > 0  # the endpoint has answered before
    alive = False  # it answers, but not to this conversation
    while True:
      try:
        reply = await self.stream(
            self.messages, tool_choice, reserve, head, brief=self.brief > 0
        )
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self.remedy(str(exc)):
          continue
        patient = passing(exc)
        # a key or path that worked before may be refused for a moment
        if not patient and not (worked and exc.status_code in (401, 403, 404)):
          raise
        failure = exc
      except StreamBadRequest as exc:
        if await self.remedy(str(exc)):
          continue
        raise
      # a connection error, a timeout, or a stream that errored or ended early
      except (openai.APIError, StreamCut) as exc:
        failure, patient = exc, True
      if alive:
        raise failure
      failed += 1
      if (
          worked
          and failed >= STUCK_CALLS
          and max(waited, time.monotonic() - began) >= STUCK_SEC
          and self.restarts < RESTARTS
      ):
        alive = await self.answers()
        if alive:  # try once more: it may have been down until now
          continue
      wait = next(waits, None)
      patience = float(RETRY_PATIENCE_SEC or ("inf" if worked else 1800))
      if wait is None and patient and waited < patience:
        wait = RETRY_WAITS[-1]
      if wait is None:
        raise failure
      wait = max(wait, min(retry_after(failure), RETRY_AFTER_MAX))
      waited += wait
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"model call failed ({str(failure)[:300]}); no time left to wait"
            f" {wait}s"
        )
        raise OutOfTime(str(failure)[:300]) from failure
      await self.session.log(
          f"model call failed ({str(failure)[:300]}); again in {wait}s"
      )
      await asyncio.sleep(wait)

  async def answers(self) -> bool:
    """Whether the endpoint answers a short question at the moment."""
    question = [{"role": "user", "content": "Reply with the word ready."}]
    try:
      reply = await asyncio.wait_for(
          self.stream(question, "none", self.finish_margin, tools=[]), 180
      )
    except (openai.OpenAIError, asyncio.TimeoutError):
      return False
    await self.report(reply)
    if reply.finish is None:
      return False
    await self.session.log("the endpoint answers a short question")
    return True

  async def ask(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      tools: list[dict[str, Any]] | None = None,
      brief: bool = False,
  ) -> Reply:
    """Makes a call beside the conversation, again while the endpoint is busy.

    Args:
      messages: What to send.
      tool_choice: `"auto"` or `"none"`.
      reserve: Seconds to hold back before the session deadline.
      tools: The tools it offers; default the agent's.
      brief: Whether to ask for little thinking.

    Returns:
      The completed `Reply`.

    Raises:
      CutOff: If the reply is not complete `reserve` seconds before the end.
      openai.OpenAIError: If it cannot succeed, or did not within
        `ASK_PATIENCE_SEC`.
    """
    waits, waited = iter(RETRY_WAITS), 0
    began = time.monotonic()
    while True:
      try:
        reply = await self.stream(
            messages, tool_choice, reserve, tools=tools, brief=brief
        )
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        return reply
      except openai.OpenAIError as exc:
        wait = max(
            next(waits, RETRY_WAITS[-1]),
            min(retry_after(exc), RETRY_AFTER_MAX),
        )
        waited += wait
        left = self.session.time_left()
        if (
            not passing(exc)
            or max(waited, time.monotonic() - began) > ASK_PATIENCE_SEC
            or (left is not None and left - wait < reserve + 30)
        ):
          raise
        await self.session.log(
            f"side call failed ({str(exc)[:200]}); again in {wait}s"
        )
      await asyncio.sleep(wait)

  async def remedy(self, error: str) -> bool:
    """Adjusts request parameters for the next call after a bad request.

    Args:
      error: The error message returned by a 400 response or stream failure.

    Returns:
      True if the request parameters were adjusted and the call can be retried.
    """
    if CONTEXT_FULL.search(error):
      # The conversation does not fit. Try in this order:
      # 1. fewer output tokens, when the error shows that alone makes room
      #    (restored as the prompt shrinks);
      # 2. compact() what the model has already read;
      # 3. fewer output tokens anyway, when the error did not give the
      #    prompt's size;
      # 4. cut_unread(), the tool results the model has not read yet.
      sent, measured = self.max_output, self.learn_context(error)
      if (
          measured
          and self.room() >= MIN_OUTPUT
          and self.output_limit() < sent
      ):
        return True
      return bool(
          await self.compact(force=True)
          or (not measured and self.output_limit() < sent)
          or self.cut_unread()
      )
    return (
        self.drop_images(error)
        or self.use_responses(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error)
    )

  def drop_images(self, error: str) -> bool:
    """Removes page images that an endpoint refuses.

    If it took earlier ones, only the newest can be at fault. Otherwise, or if
    it happens again and again, view_pages goes too.

    Args:
      error: Error message string from a 400 response.

    Returns:
      `True` if images were in the conversation and are now removed.
    """
    holders = [m for m in self.messages if image_parts(m.get("content"))]
    if not holders or not IMAGE_ERROR.search(error):
      return False
    self.refused += 1
    if self.pictured > 1 and self.refused <= 3:
      strip_images(
          holders[-1],
          "[the model endpoint refused these images: use read_document, or"
          " view_pages with another crop]",
      )
      return True
    for m in holders:
      strip_images(
          m,
          "[the model endpoint refused page images; use read_document instead]",
      )
    self.tools = [t for t in self.tools if t["function"]["name"] != "view_pages"]
    self.vision_off = True
    return True

  def use_responses(self, error: str) -> bool:
    """Switches to the Responses API if a Chat Completions 400 points there.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if calls now go to the Responses API.
    """
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    """Switches to `max_tokens` if `error` rejects `max_completion_tokens`.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if the token limit parameter was switched to `max_tokens`.
    """
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    """Stops sending `reasoning_effort` once an endpoint refuses it.

    A model without reasoning, or a server that does not know the parameter,
    answers `400` naming it (`reasoning.effort` on the Responses API).

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `reasoning_effort` was being sent and is now dropped.
    """
    if not self.effort or not EFFORT_REFUSED.search(error):
      return False
    self.effort = {}
    return True

  def shrink_output(self, error: str) -> bool:
    """Lowers `output_ceiling` when `error` indicates a smaller output limit.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `output_ceiling` was reduced, else `False`.
    """
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|"
        r"completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  def learn_context(self, error: str) -> bool:
    """Extracts context window and prompt token counts from `error`.

    Args:
      error: Error message string from a context-length `APIStatusError`.

    Returns:
      `True` if both `context_window` and `prompt_tokens` are now known.
    """
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.measured(int(next(g for g in prompt.groups() if g)))
    return bool(prompt and self.context_window)

  def room(self) -> int | None:
    """Returns remaining output token capacity in the known context window.

    Returns:
      Available tokens beside the prompt, or `None` if the window size is
      unknown.
    """
    return (
        self.context_window - self.prompt_tokens - CONTEXT_MARGIN
        if self.context_window
        else None
    )

  def output_limit(self) -> int:
    """Computes the max output tokens to request on the next completion call.

    Returns:
      `output_ceiling`, clamped down to `room()` when known (never below
      `MIN_OUTPUT`).
    """
    room = self.room()
    return (
        self.output_ceiling
        if room is None
        else max(MIN_OUTPUT, min(self.output_ceiling, room))
    )

  def compact_at(self) -> int:
    """Returns the prompt token threshold at which to trigger compaction.

    Returns:
      `COMPACT_AT_TOKENS`, or a lower threshold when the known context window
      requires more room for output.
    """
    if not self.context_window:
      return COMPACT_AT_TOKENS
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN),
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count.

    Returns:
      Estimated number of tokens in `self.tools` and `self.messages`.
    """
    total = len(json.dumps(self.tools)) // 4
    for m in self.messages:
      kept = {k: v for k, v in m.items() if k != "output_items"}
      images = image_parts(kept.get("content"))
      if images:
        kept["content"] = [
            p for p in kept["content"] if p.get("type") != "image_url"
        ]
      total += len(json.dumps(kept)) // 4 + images * IMAGE_TOKENS
    return total

  def prompt_size(self) -> int:
    """Estimates the prompt's tokens as the endpoint would count them.

    Dense tables and drawings take far fewer than four characters per token, so
    the estimate is scaled by how the last prompt's count compared with it.
    """
    return int(self.estimate_prompt_tokens() * self.scale)

  async def stream(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      head: str | None = None,
      tools: list[dict[str, Any]] | None = None,
      brief: bool = False,
  ) -> Reply:
    """Streams a single chat completion call up to `reserve` seconds before end.

    If `head` is provided and the stream is cut off or cancelled, updates
    `self.session.final_message` with `visible(head + reply.text)`, unless it
    already holds a finished answer.

    Args:
      messages: Conversation message list to send.
      tool_choice: OpenAI `tool_choice` setting (`"auto"` or `"none"`).
      reserve: Seconds to hold back before the session deadline.
      head: Prefix text from an earlier truncated response, or `None`.

    Returns:
      The accumulated `Reply` instance.

    Raises:
      CutOff: If the stream times out at `left - reserve`.
      StreamCut: If the answer cannot be read.
      asyncio.CancelledError: If the task is cancelled during streaming.
    """
    try:
      json.dumps(messages, ensure_ascii=False).encode()
    except UnicodeEncodeError:
      messages[:] = clean(messages)
    left = self.session.time_left()
    self.max_output = self.output_limit()
    reply = Reply()
    offered = tools
    tools = self.tools if tools is None else tools
    # a call without tools (the reviewer) sends neither tools nor tool_choice
    offer = {"tools": tools, "tool_choice": tool_choice} if tools else {}
    brief = brief and self.can_brief
    effort = {"reasoning_effort": LESS_THINKING} if brief else self.effort

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice, tools, effort)
        return
      stream = await client.chat.completions.create(
          model=MODEL,
          messages=marked(messages),
          **offer,
          stream=True,
          stream_options={"include_usage": True},
          **effort,
          **{self.token_limit: self.max_output},
      )
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += (
            getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or ""
        )
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    try:
      await asyncio.wait_for(read(), None if left is None else left - reserve)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None and not self.answered:
        self.session.final_message = (
            visible(head + reply.text) or self.session.final_message
        )
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      if brief and EFFORT_REFUSED.search(str(exc)):
        self.can_brief = False
        return await self.stream(messages, tool_choice, reserve, head, offered)
      # the SDK raises an error sent inside a chat stream as an APIError
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc
    except openai.OpenAIError:
      raise
    # half a JSON line, bytes that are not text, or a chunk of another shape
    except (ValueError, TypeError, AttributeError, LookupError) as exc:
      raise StreamCut(
          f"unreadable answer ({type(exc).__name__}: {str(exc)[:200]})"
      ) from exc
    reply.text = clean(reply.text)
    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      # some open models leak chat-template tokens into it
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self,
      reply: Reply,
      messages: list[dict[str, Any]],
      tool_choice: str,
      tools: list[dict[str, Any]],
      effort: dict[str, str],
  ) -> None:
    """Streams a single Responses API call into `reply`.

    Keeps the conversation in Chat Completions format and converts it on each
    call via `response_input`. Because `store=False`, each response's output
    items (including encrypted reasoning) are saved and echoed back on
    subsequent turns. If the stream ends before `response.completed` or
    `response.incomplete`, `reply.finish` remains `None` so the call is retried.

    Args:
      reply: The `Reply` to populate as events arrive.
      messages: Conversation message list to send.
      tool_choice: `"auto"` or `"none"`.

    Raises:
      StreamCut: If the stream reports a transient error.
      StreamBadRequest: If the stream reports a non-retryable bad request.
    """
    level = effort.get("reasoning_effort")
    offer = (
        {
            "tools": [
                {"type": "function", **t["function"], "strict": False}
                for t in tools
            ],
            "tool_choice": tool_choice,
        }
        if tools
        else {}
    )
    stream = await client.responses.create(
        model=MODEL,
        input=response_input(messages),
        **offer,
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": level}} if level else {}),
    )
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(
            getattr(getattr(event, "response", None), "error", None) or event
        )
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def record(self, reply: Reply) -> None:
    """Updates `prompt_tokens` from `reply` and reports token usage.

    Args:
      reply: Completed `Reply` from `stream()`.
    """
    if reply.usage is None:
      self.prompt_tokens = self.prompt_size()
      return
    self.measured(reply.usage.prompt_tokens or 0)
    await self.report(reply)

  def measured(self, tokens: int) -> None:
    """Takes over the endpoint's own count of the prompt just sent."""
    self.prompt_tokens = tokens
    if tokens:
      self.scale = min(4, max(0.5, tokens / self.estimate_prompt_tokens()))

  async def report(self, reply: Reply) -> None:
    """Reports token usage from `reply` to the evaluator session if present.

    Args:
      reply: Completed `Reply` whose `usage` should be reported.
    """
    usage = reply.usage
    if usage is None:
      return
    cached = (
        getattr(
            getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0
        )
        or 0
    )
    self.totals["calls"] += 1
    self.totals["input"] += usage.prompt_tokens or 0
    self.totals["cached"] += cached
    self.totals["output"] += usage.completion_tokens or 0
    await self.session.usage(
        MODEL, usage.prompt_tokens or 0, usage.completion_tokens or 0, cached
    )

  async def file_args(self, value: Any) -> Any:
    """Replaces "@file_base64:/path" and "@file_text:/path" by the content."""
    if isinstance(value, dict):
      return {k: await self.file_args(v) for k, v in value.items()}
    if isinstance(value, list):
      return [await self.file_args(v) for v in value]
    m = FILE_ARG.match(value) if isinstance(value, str) else None
    if not m:
      return value
    data = await self.fetch(m.group(2), cache=False)
    if m.group(1) == "base64":
      return base64.b64encode(data).decode()
    return data.decode("utf-8")

  async def run_tool(
      self, name: str, args: dict[str, Any], audit: bool = False,
      images: list[str] | None = None,
  ) -> str:
    """Dispatches a tool call by `name` and returns its clipped text output.

    Args:
      name: Tool function name (`bash`, `read_file`, `write_file`, `edit_file`,
        `mcp_find`, `mcp_call`, or a direct MCP tool name).
      args: Parsed tool arguments dictionary.
      audit: Whether the reviewer makes the call, which does not count as the
        agent having opened a file.
      images: Where pictures go; default `pending_images`, for the agent.

    Returns:
      The tool output or error string.
    """
    await self.session.log(
        f"{'audit: ' if audit else ''}{name} {json.dumps(args)[:400]}"
    )
    if not audit:
      self.touched += json.dumps(reads(name, args), ensure_ascii=False) + "\n"
    try:
      if name == "mcp_call":
        name, args = str(args.get("tool", "")), args.get("arguments") or {}
        if isinstance(args, str):
          try:
            args = json_object(args)
          except ValueError as exc:
            return (
                f"error: nothing was done, since `arguments` is not valid JSON"
                f" ({exc}). Pass it as an object, not as a string, with every"
                " value written out (no code). Do not try the tool out with"
                " test values: what it sends or creates stays."
            )
        name = self.mcp_name(name)
        if name not in self.mcp:
          near = difflib.get_close_matches(name, self.mcp, 5, 0.5)
          return f"error: no tool named {name!r}; use mcp_find" + (
              f" (similar names: {', '.join(near)})" if near else ""
          )
      if name in self.mcp:
        if self.home and apps.changed(self.mcp[name][1], args):
          return (
              "error: you can only read in the applications. Write in your final"
              " report what you would do there."
          )
        return await self.use_app(name, args, audit, images)
      if name == "mcp_find":
        return self.find_mcp(str(args.get("query", "")))
      if name == "notes" and DOC_TOOLS:
        return clip(self.note(str(args.get("action", "")),
                              str(args.get("text") or "")))
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          **(
              {
                  "read_document": self.read_document,
                  "search_documents": self.search_documents,
                  "write_office": self.write_office,
              }
              if DOC_TOOLS
              else {}
          ),
          **(
              {"view_pages": functools.partial(self.view_pages, images=images)}
              if VISION and not self.vision_off
              else {}
          ),
      }.get(name)
      return (
          clip(await handler(**args))
          if handler
          else f"error: there is no tool named {name}"
      )
    except taskbridge.Cancelled:
      raise
    except taskbridge.TaskError as exc:
      return f"error: {exc}" + self.near(args.get("path"), str(exc))
    # whatever a tool raises is an answer to the model, not the task's end
    except Exception as exc:  # pylint: disable=broad-exception-caught
      return f"error: {type(exc).__name__}: {exc}"

  def near(self, path: Any, error: str) -> str:
    """Names project files that a path which does not exist may have meant."""
    if not isinstance(path, str) or "No such file" not in error:
      return ""
    names: dict[str, list[str]] = {}
    for _, known in self.inventory:
      names.setdefault(posixpath.basename(known), []).append(known)
    like = difflib.get_close_matches(posixpath.basename(path), names, 3, 0.8)
    found = [p for name in like for p in names[name]][:5]
    return f" (similar: {self.here(', '.join(found))})" if found else ""

  def path(self, path: str) -> str:
    """Resolves `path` relative to `self.session.workdir` if not absolute.

    Args:
      path: Absolute or workdir-relative file path.

    Returns:
      The resolved container path string.
    """
    return (
        self.here(path)
        if path.startswith("/")
        else posixpath.join(self.session.workdir, path)
    )

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    """Executes `command` with bash in the task container.

    Args:
      command: Shell command string to run.
      timeout_sec: Timeout in seconds, cut to end before the time kept for the
        final summary.

    Returns:
      Formatted exit code and command output string.
    """
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    result = await self.session.exec(
        self.here(command), taskbridge.positive_int(timeout_sec, 120, cap)
    )
    note = " (timed out)" if result.get("timed_out") else ""
    return (
        "exit code"
        f" {result['exit_code']}{note}\n{result['output'] or '(no output)'}"
        + (self.cad_hint(command) if DOC_TOOLS else "")
    )

  def cad_hint(self, command: str) -> str:
    """Names read_document, once per type, when a command opens a CAD file."""
    for _, path in self.inventory:
      kind = engtools.ext(path)
      if kind not in (".ifc", ".dxf") or kind in self.hinted:
        continue
      if posixpath.basename(path) in command or f"*{kind}" in command:
        self.hinted.add(kind)
        return CAD_HINT.format(path=path, kind=kind)
    return ""

  async def read_file(self, path: str) -> str:
    """Reads a UTF-8 text file from `path` in the task container.

    Args:
      path: File path inside the task container.

    Returns:
      Decoded file contents, or a notice if the file is binary or empty.
    """
    data = await self.session.read_file(self.path(path))
    if b"\0" in data[:8192] and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
      return (
          f"{path} is a binary file ({len(data)} bytes); inspect it with bash"
          " (python3, unzip -l, ...)"
      )
    return engtools.plain(data) or "(empty file)"

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends `content` to `path` in the task container.

    Args:
      path: Destination file path inside the task container.
      content: Text content to write.
      append: Whether to append to the file instead of overwriting.

    Returns:
      Confirmation string with the resulting file size in bytes.
    """
    size = await self.session.write_file(
        self.path(path), self.here(content), append=bool(append)
    )
    return f"{path} now holds {size} bytes"

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces `old_text` with `new_text` in `path` inside the task container.

    Args:
      path: Target file path inside the task container.
      old_text: Substring to search for.
      new_text: Replacement string.
      replace_all: Whether to replace all occurrences instead of requiring one.

    Returns:
      Confirmation string or an error message if `old_text` is missing or
      ambiguous.
    """
    text = (await self.session.read_file(self.path(path))).decode("utf-8")
    if old_text not in text:
      old_text = self.here(old_text)
    new_text = self.here(new_text)
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {path}; add context to make"
          " it unique, or set replace_all"
      )
    await self.session.write_file(
        self.path(path),
        text.replace(old_text, new_text, -1 if replace_all else 1),
    )
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  def unread(self) -> list[dict[str, Any]]:
    """Returns tool result messages appended after the last assistant turn.

    Returns:
      List of unread `"tool"` role message dictionaries.
    """
    last = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    return [m for m in self.messages[last:] if m["role"] == "tool"]

  async def compact(self, force: bool = False) -> bool:
    """Trims the conversation to well below the threshold, in one go.

    Cuts the oldest tool results the model has read until the prompt is at
    `COMPACT_TO` of the threshold. If that would leave more than `NOTES_ABOVE`
    of it, asks the model for notes and replaces the older turns by them.
    Tool results it has not read yet stay whole.

    Args:
      force: Whether a context-full error triggered it. The conversation does
        not fit then, so the results are cut before any notes are asked for,
        and all of them if the endpoint did not say how large its window is.

    Returns:
      `True` if any tool results were cut or turns were replaced by notes.
    """
    limit, before = self.compact_at(), self.prompt_size()
    unread = {id(m) for m in self.unread()}
    read = [
        m
        for m in self.messages
        if m["role"] == "tool" and id(m) not in unread
    ]
    blind = force and not self.context_window
    goal = 0 if blind else int(limit * COMPACT_TO)
    cuts, size = self.plan_cuts(
        read if force else read[:-KEEP_RECENT_RESULTS], before, goal
    )
    if not force and size > limit * NOTES_ABOVE:
      if before >= self.no_notes_below:
        if await self.take_notes(self.messages[: self.last_turn()]):
          return True
        # do not ask again before the conversation has grown some more
        self.no_notes_below = before + limit // 10
      cuts, size = self.plan_cuts(read, before, goal)
    for m in cuts:
      m["content"] = m["content"][:CUT_TO] + CUT_NOTE
    if cuts:
      self.prompt_tokens = self.prompt_size()
      await self.session.log(
          f"context: cut {len(cuts)} old tool results, about {before} ->"
          f" {self.prompt_tokens} tokens"
      )
    if not force or (cuts and (blind or self.prompt_tokens <= limit)):
      return bool(cuts)
    # the whole conversation may not fit, but the turns to replace do
    older = [
        {**m, "content": [p for p in m["content"] if p.get("type") == "text"]}
        if image_parts(m.get("content"))
        else m
        for m in self.messages[: self.tail_start()]
    ]
    return await self.take_notes(older) or bool(cuts)

  def plan_cuts(
      self, results: list[dict[str, Any]], size: int, goal: int
  ) -> tuple[list[dict[str, Any]], int]:
    """Picks the oldest of `results` to cut until the prompt is at `goal`.

    Args:
      results: Tool result messages, oldest first.
      size: The prompt's size in tokens.
      goal: The size to reach.

    Returns:
      (the messages to cut, the prompt's size once they are).
    """
    cuts = []
    for m in results:
      if size <= goal:
        break
      if len(m["content"]) > CUT_ABOVE:
        size -= int((len(m["content"]) - CUT_TO) / 4 * self.scale)
        cuts.append(m)
    return cuts, size

  def last_turn(self) -> int:
    """Returns the index of the model's last turn."""
    return max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )

  def tail_start(self) -> int:
    """Returns the index from which turns stay when notes replace the rest."""
    # they must not start with tool results whose call is gone
    cut = min(len(self.messages) - 6, self.last_turn())
    while cut > 3 and self.messages[cut]["role"] == "tool":
      cut -= 1
    return cut

  async def take_notes(self, older: list[dict[str, Any]]) -> bool:
    """Replaces the older turns by notes that the model writes about them.

    Claude's thinking blocks stay on the kept turns: a block's signature does
    not depend on the turns before it, and Claude refuses a tool loop whose
    newest turn lost its block.

    Args:
      older: What the model sees when it writes them. The last call's prompt,
        unchanged, costs least: the endpoint still has it cached.

    Returns:
      Whether the turns were replaced.
    """
    cut, before = self.tail_start(), self.prompt_size()
    if cut < 10:  # too few turns to be worth a notes call
      return False
    try:
      notes = await self.ask(
          older + [{"role": "user", "content": SUMMARY_PROMPT}],
          "none",
          self.finish_margin,
      )
    except (openai.OpenAIError, asyncio.TimeoutError) as exc:
      await self.session.log(
          f"context: notes failed ({str(exc)[:200] or 'out of time'})"
      )
      return False
    await self.report(notes)
    text = visible(notes.text)
    if not text:
      await self.session.log(
          "context: the notes came back empty, so the turns are kept"
      )
      return False
    if notes.finish == "length":
      text += "\n[the notes were cut off at the output limit]"
    self.recap = text
    self.messages = (
        self.messages[:2]
        + [{
            "role": "user",
            "content": (
                "Your notes on the work so far (earlier "
                "turns were removed to save context):\n"
                + text
                + (
                    "\n\nYour saved notes (notes tool):\n" + self.notes
                    if self.notes
                    else ""
                )
            ),
        }]
        + self.messages[cut:]
    )
    # the notes cover the kept turns too, so their long results can go as well
    unread = {id(m) for m in self.unread()}
    cuts, _ = self.plan_cuts(
        [
            m
            for m in self.messages[3:]
            if m["role"] == "tool" and id(m) not in unread
        ],
        self.prompt_size(),
        int(self.compact_at() * COMPACT_TO),
    )
    for m in cuts:
      m["content"] = m["content"][:CUT_TO] + CUT_NOTE
    self.prompt_tokens = self.prompt_size()
    await self.session.log(
        f"context: replaced {cut - 2} messages with notes"
        + (f" and cut {len(cuts)} tool results" if cuts else "")
        + f", about {before} -> {self.prompt_tokens} tokens"
    )
    return True

  def cut_unread(self) -> bool:
    """Truncates unread tool results as a last resort when context is full.

    Clips each unread tool output exceeding `2 * UNREAD_KEEP` to an equal share
    of the remaining context window (or halves it when the window size is
    unknown).

    Returns:
      `True` if at least one unread tool result was shortened, else `False`.
    """
    unread = [m for m in self.unread() if len(m["content"]) > 2 * UNREAD_KEEP]
    if not unread:
      return False
    share = None
    if self.context_window:
      rest = self.prompt_size() - int(
          sum(len(m["content"]) for m in unread) / 4 * self.scale
      )
      share = int(
          (self.compact_at() - rest) * 4 / self.scale / len(unread)
      )
    for m in unread:
      size = len(m["content"])
      # a share within 100 characters of the size would barely shrink it
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.prompt_size()
    return True


async def solve(session: taskbridge.Session) -> str:
  """Runs `Agent` on `session` and returns the final answer.

  Args:
    session: Active task session.

  Returns:
    The final summary string returned by the agent.
  """
  print(
      f"task: workdir {session.workdir}, model {MODEL},"
      f" {len(session.mcp_servers)} MCP server(s)",
      file=sys.stderr,
  )
  if TIME_LIMIT_SEC > 0:
    cap = time.monotonic() + TIME_LIMIT_SEC
    session.deadline = cap if session.deadline is None else min(
        session.deadline, cap)
  try:
    return await Agent(session).run()
  finally:
    await READER.close()
