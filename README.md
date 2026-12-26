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
| `DOC_TOOLS` | `1` | `read_document` (PDF, DOCX with tables and comments, XLSX with row numbers and optional formulas, PPTX, EML) and `write_office` (real .docx from Markdown, .xlsx from rows with formulas), both run in the harness container. The task container does not need any of those libraries. Also `notes`, a checklist kept in full through context compaction | Misread documents, fake Office files, lost requirements |
| `VISION` | Claude, Gemini | `view_pages`: renders PDF pages or images for the model, with `crop` to zoom into callouts and title blocks. Turns itself off if the endpoint refuses images | Drawing callouts that have no text layer |
| `VERIFY_ROUNDS`, `VERIFY_MIN_SEC` | `1`, `600` | When the model first says it is done, with `VERIFY_MIN_SEC` seconds or more to spare, the harness checks every path the task names (missing or unchanged since the start), lists the files changed during the task, repeats the task statement, and asks for a check-and-fix pass | Missing deliverables, stopping early |
| `REVIEWER`, `AUDIT_TURNS` | `1`, `12` | In the first verification round, an auditor with a fresh context sees only the task and the produced files. It can open the project files itself (read-only) for up to `AUDIT_TURNS` turns, then lists defects | Self-confirmation bias |
| `FILE_CHECKS` | `1` | Opens every deliverable the way a reader would (JSON, Python, Office, PDF, images, XML, IFC), and flags leftover placeholders and formula cells with no saved value. For IFC models it also looks for building services that cut through other elements. The agent is sent back once if a file is broken or nothing was written, and a file that ends up broken is replaced by its last good version | Files a grader cannot open; hard clashes |
| `SWEEP` | `1` | Indexes the project documents by page or sheet for `search_documents`, and lists passages with superseding language (addendum, revised, in lieu of) in the first prompt | Using a superseded clause or value |
| `TASK_TOKEN_CAP` | `92000000` | Finishes the task before the competition's limit of 100M tokens per task | A run cut off by the limit |
| `COMPACT_AT_TOKENS` | `200000` | Compacts the conversation later than the sample's 150,000 | Details lost in summaries |
| `TOKEN_BUDGET`, `MAX_TURNS` | `0` (no limit) | Soft budgets, after which the model has 12 turns to finalize | Data for score-vs-cost curves |
| `TIME_LIMIT_SEC` | `0` (the task's limit) | Caps the task's time limit, for dev runs on machines that stop jobs sooner (GitHub Actions: 6 hours) | A killed job leaving no deliverable |
| `RETRY_PATIENCE_SEC` | `1800` | After the five standard retries, keep retrying rate limits, overloads and dropped connections every 120 s, or after the server's `Retry-After` if that is longer, until this much waiting (while task time remains) | A busy gateway or a free-tier rate limit ending a task with no deliverable |

Two smaller additions have no switch. `@file_base64:/path` and `@file_text:/path` in an MCP tool argument are replaced by that file's content, so the model does not have to type a file out. The verification round also lists project files and MCP servers that were never used.

Everything else comes unchanged from `custom-openai`: streaming, MCP tool discovery, deadline handling.

None of these switches has been measured on the dev set yet. The reasons for them are below.

## Where the ideas come from

| Idea | Source |
|---|---|
| Check that every deliverable exists, opens and respects the hard limits before finishing | The benchmark paper, [arXiv 2610.30537](https://arxiv.org/abs/2610.30537): 23.2% of runs score 0, and about a quarter of those left nothing to grade; with Claude Opus 5.5 in Claude Code, only 41.3% of deliverables meet every hard constraint |
| Compact late, no subagents | [HarnessTax, arXiv 2612.05657](https://arxiv.org/abs/2612.05657): early compaction lowers success, and subagents cost more without a gain |
| A read-only auditor with a fresh context | [LongHorizon-Harness, arXiv 2608.01964](https://arxiv.org/abs/2608.01964) |
| Write deliverables early, then check them | [Self-Harness, arXiv 2606.09498](https://arxiv.org/abs/2606.09498) |
| File checks, keeping the last good copy, clause search, notes on unread files, `@file_base64` arguments | The published changelog of [nsuderman/ple-engineering-harness](https://github.com/nsuderman/ple-engineering-harness) (Apache-2.0). The ideas were written anew here; no code was copied |

## Files

| File | Purpose |
|---|---|
| `serve.py` | Starts the harness: the kit's serve protocol, one agent per task |
| `harness.py` | Agent loop, tools, probe, verification, budgets |
| `checks.py` | File checks, document index and the IFC clash check (ifcopenshell) |
| `engtools.py` | Document conversion, page rendering and Office writers (pypdfium2, python-docx, openpyxl, python-pptx, Pillow) |
| `taskbridge.py` | The kit's serve-protocol implementation (unchanged) |
| `tests/test_engtools.py`, `tests/test_checks.py` | Tests for the document tools and the file checks |
| `ci/serve_model.sh` | Serves an open-weight model (Qwen4-35B-A3B or Gemma 4 26B, both Apache-2.0) with llama.cpp on the same machine |
| `.github/workflows/model-test.yml` | Checks that a GitHub runner can serve that model and that the harness works with it, on a small made-up task |
| `.github/workflows/dev-eval.yml`, `ci/` | Dev runs on GitHub Actions: one job per task, with the model served on the runner, results encrypted before upload (`ci/collect.sh` fetches them) |
| `tests/selftest/` | A made-up task and a scripted model for `dev-eval`'s self-test (tasks = `selftest`), which checks the workflow, the kit's grading and the encrypted results in minutes. Not part of the dev set |
| `tests/mock_eval.py` | End-to-end test without Docker: a mock evaluator and a scripted model server run one task through probe, tools, images, verification, the reviewer and a rate-limit retry. With `--live` it uses a real model on a small synthetic footing check |

Run the tests with the packages from `requirements.txt` plus `reportlab`:

```bash
python tests/test_engtools.py && python tests/test_checks.py && python tests/mock_eval.py
```

To try a real model on any OpenAI-compatible endpoint, such as a local `llama-server`:

```bash
LIVE_BASE_URL=http://127.0.0.1:8080/v1 LIVE_MODEL=qwen4-35b-a3b LIVE_API_KEY=... python tests/mock_eval.py --live
```

The live task was written for this test and contains no competition data. It passes when the model finds the addendum that lowers the allowable bearing pressure and sizes F1 at 3.3 m (3.1 m if it misses the addendum). The model's commands run under `sandbox-exec` on macOS or `bwrap` on Linux, with no network access and no writes outside a temporary folder.

## Running on the dev set

Without a machine of your own: the `dev-eval` workflow (Actions tab) tests this harness on GitHub's runners, with an open-weight model served on the runner itself, so no task content goes to an outside model API. Run `model-test` first. `dev-eval` needs the repository secrets `HF_TOKEN` and `RESULTS_PASSPHRASE`, and is described at the top of `.github/workflows/dev-eval.yml`. Fetch the results with `RESULTS_PASSPHRASE=... ci/collect.sh <run id>`.

From a clone of `google-research/ple`, with Docker running:

```bash
uv run python -m kit check ../ple-harness --env-file local.env
uv run python eval/run.py ../ple-harness --env-file local.env --tasks wind-diaphragm-shear
uv run python eval/run.py ../ple-harness --env-file local.env
```

For an ablation, copy the entry and change one switch in `submission.yaml`. Use a separate `--out` folder so each run's artifacts stay apart.

## License

Apache 2.0 (see `LICENSE`). `harness.py`, `serve.py` and `taskbridge.py` derive from Google's Apache-2.0 sample harness.
