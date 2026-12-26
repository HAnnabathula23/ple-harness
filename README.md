# eor-harness: an engineer-of-record harness for PLE

A harness for [Physical-Engineering's Last Exam](https://github.com/google-research/ple),
built on the kit's `custom-openai` reference harness (Apache-2.0). It calls any
`google-cloud/<id>` model over the OpenAI-compatible endpoint; the default is
`google-cloud/gemini-4-neon`.

## What it adds to `custom-openai`

Every addition has a switch under `env:` in `submission.yaml`, so each can be ablated on the dev set.

| Switch | Default | What it does | Failure it targets |
|---|---|---|---|
| `ENG_PROMPT` | `1` | An engineer-of-record workflow prompt: scope a checklist, read governing documents and watch for supersessions, calculate in code with units, check hard constraints before optimizing, give definite decisions, use the task's own tools for e-mails and trackers, keep scratch files out of graded folders | Wrong clause or revision, unit errors, hedged conclusions, infeasible designs |
| `PROBE` | `1` | Before the first model call, one command surveys the workspace (file inventory with sizes, installed commands and Python modules) and adds it to the task | Wasted early turns, using libraries that are not installed |
| `DOC_TOOLS` | `1` | `read_document` (PDF, DOCX, XLSX with row numbers and optional formulas, PPTX, EML with its attachments, the contents of a ZIP; with what the usual libraries leave out: tracked changes, comments, PDF markups and form fields, automatic clause numbers, footnotes, equations, text boxes, struck-out text, hidden rows and sheets; DXF drawings and IFC models as tables of labels, dimensions, outlines with areas, and members with section and end points) and `write_office` (real .docx from Markdown, .xlsx from rows with formulas), both run in the harness container. The task container does not need any of those libraries. Also `notes`, a checklist kept in full through context compaction | A changed value that stands only in a tracked change, a cell comment or a markup; misread documents, turns lost on writing parsers for drawings and models, fake Office files, lost requirements |
| `VISION` | Claude, Gemini | `view_pages`: renders PDF pages, images or the pictures inside Office files for the model, with `crop` to zoom into callouts and title blocks. Turns itself off if the endpoint refuses images | Drawing callouts that have no text layer |
| `VERIFY_ROUNDS`, `VERIFY_MIN_SEC` | `2`, `600` | When the model first says it is done, with `VERIFY_MIN_SEC` seconds or more to spare, the harness checks every path the task names (missing or unchanged since the start), lists the files changed during the task, repeats the task statement, and asks for a check-and-fix pass. In a second round the reviewer looks at the corrections, if it had found anything | Missing deliverables, stopping early, corrections that break something else |
| `REVIEWER`, `AUDIT_TURNS`, `AUDIT_BASH` | `1`, `16`, `1` | In the first verification round, an auditor with a fresh context sees only the task and the produced files. For up to `AUDIT_TURNS` turns it can open the project files itself and run its own check calculations in a scratch folder, then it lists defects. It can also look into the task's applications, with the tools that only read. The produced files are copied first, and whatever it changes in them is undone. With `AUDIT_BLIND=1` (off) it is shown the files only after it has worked out the governing values and results for itself, and with `AUDITORS=2` (`1`) one of each kind checks at the same time | Self-confirmation bias, arithmetic nobody checked twice |
| `ENGINEERS`, `SECOND_AT` | `1`, `0.3` | With `2`, a second engineer does the whole task too, alone, in a copy of the project folders made before the first model call. It starts when the first one says it is done, or after `SECOND_AT` of the time if that comes first, and stops at 72% of it. The auditor then gets both sets of files, settles each difference from the documents or with a calculation, and reports what the first engineer has wrong or left out. The first engineer corrects its own files, which stay the ones delivered. The second one can only read in the task's applications. If the first one breaks off, or leaves a named file out, the second one's files are delivered in their place. Off until it is shown to help | A requirement or a revision that one attempt misses and another finds |
| `FILE_CHECKS` | `1` | Opens every deliverable the way a reader would (JSON, Python, Office, PDF, images, XML, IFC, DXF, and the files inside a ZIP), and flags leftover placeholders, formula cells with no saved value, and file names in the task statement that nothing delivered has. For IFC models it also looks for building services that cut through other elements. The agent is sent back once if a file is broken or nothing was written, and a file that ends up broken is replaced by its last good version | Files a grader cannot open; hard clashes |
| `SWEEP` | `1` | Indexes the project documents by page or sheet for `search_documents`, and lists passages with superseding language (addendum, revised, in lieu of) in the first prompt | Using a superseded clause or value |
| `APP_SURVEY` | `1` | For tasks with their own applications (MCP servers). Before the first model call, the tools that only list are asked what the applications hold (wiki pages, work packages, e-mails in every folder, the tables of a database), each record's full text goes to a file and into `search_documents` and `SWEEP`, and the lists go into the first prompt: comments and new records first, records that only repeat a project file by title, with any number or word that the file does not have. No application is known by name; the tools are chosen by their definitions. Calls that change something are logged for the verification round and the auditor | Requirements that stand in a wiki page or a ticket but in no file; actions reported but never done |
| `DRAFT_AT` | `0.4` | If no deliverable exists after this share of the time (or tokens), the agent writes down what it knows. A new conversation then starts with the task, those notes and one order: write every file now. The order is repeated every four turns until a file exists. `0` turns it off | Investigating until the time is up. Reminders alone were ignored up to five times per task |
| `MAX_OUTPUT_TOKENS` | `65536` | The most output tokens of one call, thinking included. If a reply was all thinking and was cut off there, the agent is told to take one small step instead, gets the end of its thinking back where the endpoint shows it, and as many calls as replies were lost so far ask for a low thinking level | Replies lost to the limit. In one dev run, seven of eleven were |
| `TASK_TOKEN_CAP` | `92000000` | Finishes the task before the competition's limit of 100M tokens per task | A run cut off by the limit |
| `COMPACT_AT_TOKENS`, `COMPACT_TO` | `200000`, `0.5` | Trims the conversation later than the sample's 150,000 tokens, and in one deep cut, to half of that size, instead of a little every turn. After a cut the endpoint has to read everything behind it again, uncached | Details lost in summaries; time and money lost on re-reading |
| `TOOL_RESULT_CHARS` | `30000` | The most characters shown of one tool result. Dev runs use 12,000, because their model needs minutes to read more | Time and tokens lost on long outputs |
| `TOKEN_BUDGET`, `MAX_TURNS` | `0` (no limit) | Soft budgets, after which the model has 12 turns to finalize | Data for score-vs-cost curves |
| `TIME_LIMIT_SEC` | `0` (the task's limit) | Caps the task's time limit, for dev runs on machines that stop jobs sooner (GitHub Actions: 6 hours) | A killed job leaving no deliverable |
| `RETRY_PATIENCE_SEC` | unset | After the five standard retries, keep retrying rate limits, overloads and dropped connections every 120 s, or after the server's `Retry-After` if that is longer. Unset: 30 minutes of waiting before the model's first answer (the evaluator then runs the task again), and until the task's time ends after it. If the endpoint refuses the conversation itself, or keeps failing on it for ten minutes while it still answers a short question, the agent goes on in a new conversation with its notes, the file list and the last steps, at most twice. The reviewer's and the note-taking calls are repeated for up to 30 minutes | A busy gateway or one bad request ending a task with no deliverable |

Three smaller additions have no switch. If a ZIP that the task names is still missing at the end, the harness makes it from the files written beside its place. `@file_base64:/path` and `@file_text:/path` in an MCP tool argument are replaced by that file's content, so the model does not have to type a file out. The verification round also lists project files and MCP servers that were never used.

The harness also watches the clock. If no deliverable exists after 40 or 80 turns, or after 24, 60 or 80% of the time, it tells the agent to write a complete first version now and improve it later. At 87% (`LAST_CALL`) it tells the agent to finish. Every tool result ends with the minutes left and, once fewer than 100 steps fit into them, about how many do.

Everything else comes unchanged from `custom-openai`: streaming, MCP tool discovery, deadline handling.

None of these switches has been measured on its own yet. The reasons for them are below.

The first four dev runs did change the harness. All four scored 0 (Qwen4-35B-A3B on a 4-CPU runner, 4 hours each, commit `30da8f7`), because none had written a file when time ran out. At a 44,000-token threshold the old trimming cut one or two results per turn, so the server read the conversation again on almost every turn: that took 48 to 75% of the time. The deep cuts, the clock and the DXF and IFC tables come from those runs.

The next four (commit `2b4d9d9`, 5.3 hours each, same tasks and model) scored 0 again, for another reason. The re-reading was gone, but the model investigated until its time was up. It spent hours on its own parser for an IFC model that `read_document` lists in one call, or on one solver that did not work, and ignored three to five reminders per task to write a first version. `DRAFT_AT`, the step count, and a hint that names `read_document` when a command opens a drawing or a model come from these runs.

## Where the ideas come from

| Idea | Source |
|---|---|
| Check that every deliverable exists, opens and respects the hard limits before finishing | The benchmark paper, [arXiv 2610.30537](https://arxiv.org/abs/2610.30537): 23.2% of runs score 0, and about a quarter of those left nothing to grade; with Claude Opus 5.5 in Claude Code, only 41.3% of deliverables meet every hard constraint |
| Compact late, no subagents for parts of the work | [HarnessTax, arXiv 2612.05657](https://arxiv.org/abs/2612.05657): early compaction lowers success, and subagents cost more without a gain |
| A second, independent attempt at the whole task, merged by an agent that can look things up | [AggAgent, arXiv 2604.11753](https://arxiv.org/abs/2604.11753): such a merge beat a single run, and picking the best one, on long research tasks. Here the merge is an auditor's report on the first set of files, as when an office has a design calculated twice |
| An auditor with a fresh context | [LongHorizon-Harness, arXiv 2608.01964](https://arxiv.org/abs/2608.01964), where it only reads. Letting it recalculate is our addition, as in an engineering office, where the checker does the numbers again |
| Write deliverables early, then check them | [Self-Harness, arXiv 2606.09498](https://arxiv.org/abs/2606.09498) |
| File checks, keeping the last good copy, clause search, notes on unread files, `@file_base64` arguments | The published changelog of [nsuderman/ple-engineering-harness](https://github.com/nsuderman/ple-engineering-harness) (Apache-2.0). The ideas were written anew here; no code was copied |

## Files

| File | Purpose |
|---|---|
| `serve.py` | Starts the harness: the kit's serve protocol, one agent per task |
| `harness.py` | Agent loop, tools, probe, verification, budgets |
| `checks.py` | File checks, document index and the IFC clash check (ifcopenshell) |
| `engtools.py` | Document conversion, page rendering and Office writers (pypdfium2, python-docx, openpyxl, python-pptx, Pillow) |
| `apps.py` | Picks the tools that list and read what a task's applications hold, and turns their answers into text |
| `officetext.py` | What those libraries leave out: tracked changes, comments, clause numbers, equations and text boxes in Word files; comments, hidden and struck-out cells in workbooks; markups in PDFs; comments, charts and grouped shapes in slides |
| `pdflayout.py` | A PDF page's text from the position of each character: tables with their columns in place, "10^-6" and "z_b" |
| `pdfgrid.py` | PDF tables that are drawn with lines, cell by cell: empty and merged cells, words that a narrow cell broke |
| `pdforder.py` | Puts what was added to a PDF later, and what a form's fields hold, into the line where it stands |
| `cadtools.py` | Tables made of DXF drawings (ezdxf), IFC models (ifcopenshell) and FreeCAD files |
| `reader.py` | Runs the document libraries in a process of their own, so a damaged or enormous file costs one tool call and not the task |
| `taskbridge.py` | The kit's serve-protocol implementation (unchanged) |
| `tests/test_engtools.py`, `tests/test_office.py`, `tests/test_cadtools.py`, `tests/test_checks.py` | Tests for the document tools, the tables of drawings and models, and the file checks |
| `tests/test_context.py` | Tests how the conversation is trimmed, counting what a prompt cache would have to read again, and what the agent is told as time runs out |
| `tests/test_safety.py` | Tests that an error in any of the harness's own steps, a full disk, an endless search, a file that hangs or crashes its reader, or an overfull auditor neither ends a task nor loses its files |
| `tests/test_second.py` | Tests of the second engineer: its own copy of the project, the comparison, and what is delivered if one of the two breaks off |
| `tests/test_apps.py` | Tests with a made-up set of applications: late starts, restarts, images and long answers, and the survey of what they hold |
| `.github/workflows/tests.yml` | Runs all of these inside the image the kit builds, with the serve container's limits |
| `.github/workflows/reader.yml`, `ci/check_reader.py` | Tries the document reader on the several hundred test files of [Apache POI](https://github.com/apache/poi), and compares its Word text and clause numbers with LibreOffice's |
| `ci/serve_model.sh` | Serves an open-weight model (Qwen4-35B-A3B or Gemma 4 26B, both Apache-2.0) with llama.cpp on the same machine |
| `.github/workflows/model-test.yml` | Checks that a GitHub runner can serve that model and that the harness works with it, on a small made-up task |
| `.github/workflows/dev-eval.yml`, `ci/` | Dev runs on GitHub Actions: one job per task, results encrypted before upload (`ci/collect.sh` fetches them) |
| `ci/hosted.py`, `ci/google_proxy.sh` | Ways to a stronger model for those runs: a relay to the open models that Baseten hosts, which keeps to its limits and to a budget, and the kit's own proxy with a key of Google's Gemini platform. The terms of both rule out training on what they are sent |
| `tests/test_hosted.py` | Tests that relay against a made-up service: waits, retries, answers that break off, the budget |
| `tests/selftest/` | A made-up task and a scripted model for `dev-eval`'s self-test (tasks = `selftest`), which checks the workflow, the kit's grading and the encrypted results in minutes. Not part of the dev set. With model = `scripted`, a real task runs without a model, to see whether its own applications start and what `APP_SURVEY` finds in them. With regrade = the id of an earlier run, what that run delivered is graded again, without running the harness |
| `tests/practice/`, `tests/run_practice.py` | Nine practice tasks written for this repository, with graders, and the script that plays them with real models: anchors and pipes to size from documents that partly replace each other, concrete test results to accept or refuse, a floor plan in DXF, the ventilation of thirty rooms after eleven changes (one in a cell's comment, one in a PDF markup, one in an e-mail's attachment), the cheapest noise wall that keeps every legal limit, a calculation report with sixteen mistakes to find, and a request and a lift permit to answer with the project's own applications (a small MCP server). `tests/test_practice.py` checks that right work gets full marks and wrong work does not |
| `tests/run_audits.py` | Measures the auditor: hands in the finished work of each practice task with one mistake planted in it, and counts how often the findings name it |
| `.github/workflows/practice.yml` | Plays them with open models on a hosted API. No competition data goes there |
| `tests/evaluator.py` | Plays the evaluator for `serve.py` in a local folder, without Docker |
| `tests/mock_eval.py` | End-to-end test without Docker: a scripted model server takes one task through probe, tools, images, verification, the reviewer and a rate-limit retry. With `--live` it uses a real model on a small synthetic footing check |

Run the tests with the packages from `requirements.txt` plus `reportlab`:

```bash
for test in test_engtools test_office test_cadtools test_checks test_context test_safety test_second test_apps test_practice test_hosted mock_eval; do python tests/$test.py; done
```

To try a real model on any OpenAI-compatible endpoint, such as a local `llama-server`:

```bash
LIVE_BASE_URL=http://127.0.0.1:8080/v1 LIVE_MODEL=qwen4-35b-a3b LIVE_API_KEY=... python tests/mock_eval.py --live
```

The live task was written for this test and contains no competition data. It passes when the model finds the addendum that lowers the allowable bearing pressure and sizes F1 at 3.3 m (3.1 m if it misses the addendum). The model's commands run under `sandbox-exec` on macOS or `bwrap` on Linux, with no network access and no writes outside a temporary folder.

The practice tasks show how the harness behaves with a stronger model than a laptop or a free runner can serve. Each hides what a real project hides: a value that a later e-mail replaced, an item that is out of scope, a limit that only the specification gives. A score is the share of the checks that pass, or 0 if the result is unsafe or unusable.

```bash
LIVE_BASE_URL=https://.../v1 LIVE_API_KEY=... python tests/run_practice.py --models "<model>" --configs "full base" --out ../practice
```

## Running on the dev set

Without a machine of your own: the `dev-eval` workflow (Actions tab) tests this harness on GitHub's runners. By default an open-weight model is served on the runner itself, so no task content goes to an outside model API: run `model-test` first. With a key for one of the services above it uses a stronger model. `dev-eval` needs the repository secrets `HF_TOKEN` and `RESULTS_PASSPHRASE`, and is described at the top of `.github/workflows/dev-eval.yml`. Fetch the results with `RESULTS_PASSPHRASE=... ci/collect.sh <run id>`.

From a clone of `google-research/ple`, with Docker running:

```bash
uv run python -m kit check ../ple-harness --env-file local.env
uv run python eval/run.py ../ple-harness --env-file local.env --tasks wind-diaphragm-shear
uv run python eval/run.py ../ple-harness --env-file local.env
```

For an ablation, copy the entry and change one switch in `submission.yaml`. Use a separate `--out` folder so each run's artifacts stay apart.

## License

Apache 2.0 (see `LICENSE`). `harness.py`, `serve.py` and `taskbridge.py` derive from Google's Apache-2.0 sample harness.
