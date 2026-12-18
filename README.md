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
| `VERIFY_ROUNDS` | `1` | When the model first says it is done, the harness checks every path the task names (missing or unchanged since the start), lists the files changed during the task, repeats the task statement, and asks for a check-and-fix pass | Missing deliverables, stopping early |
| `REVIEWER` | `1` | In the first verification round, a fresh model call sees only the task and the produced files' text and lists defects | Self-confirmation bias |
| `TOKEN_BUDGET`, `MAX_TURNS` | `0` (no limit) | Soft budgets, after which the model has 12 turns to finalize | Data for score-vs-cost curves |
| `TIME_LIMIT_SEC` | `0` (the task's limit) | Caps the task's time limit, for dev runs on machines that stop jobs sooner (GitHub Actions: 6 hours) | A killed job leaving no deliverable |
| `RETRY_PATIENCE_SEC` | `1800` | After the five standard retries, keep retrying rate limits, overloads and dropped connections every 120 s, or after the server's `Retry-After` if that is longer, until this much waiting (while task time remains) | A busy gateway or a free-tier rate limit ending a task with no deliverable |

Everything else comes unchanged from `custom-openai`: streaming, context compaction, MCP tool discovery, deadline handling.

## Files

| File | Purpose |
|---|---|
| `serve.py` | Agent loop, tools, probe, verification, budgets |
| `engtools.py` | Document conversion, page rendering and Office writers (pypdfium2, python-docx, openpyxl, python-pptx, Pillow) |
| `taskbridge.py` | The kit's serve-protocol implementation (unchanged) |
| `tests/test_engtools.py` | Round-trip tests for the document tools |
| `.github/workflows/dev-eval.yml`, `ci/` | Free dev runs on GitHub Actions: one job per task, the model switched to a free endpoint for the run, results encrypted before upload (`ci/collect.sh` fetches them) |
| `tests/mock_eval.py` | End-to-end test without Docker: a mock evaluator and a scripted model server run one task through probe, tools, images, verification, the reviewer and a rate-limit retry. With `--live` it uses a real model on a small synthetic footing check |

Run the tests with the packages from `requirements.txt` plus `reportlab`:

```bash
python tests/test_engtools.py && python tests/mock_eval.py
```

To try a real model on any OpenAI-compatible endpoint, free tiers included:

```bash
LIVE_BASE_URL=https://integrate.api.nvidia.com/v1 LIVE_MODEL=openai/gpt-oss-120b LIVE_API_KEY=... python tests/mock_eval.py --live
```

The live task was written for this test and contains no competition data. It passes when the model finds the addendum that lowers the allowable bearing pressure and sizes F1 at 3.3 m (3.1 m if it misses the addendum). The model's commands run under `sandbox-exec` on macOS or `bwrap` on Linux, with no network access and no writes outside a temporary folder.

## Running on the dev set

Without a machine of your own: the `dev-eval` workflow (Actions tab) runs tasks on GitHub's free runners for public repositories. It needs the repository secrets `MODEL_API_KEY`, `HF_TOKEN` and `RESULTS_PASSPHRASE`, and is described at the top of `.github/workflows/dev-eval.yml`. Fetch the results with `RESULTS_PASSPHRASE=... ci/collect.sh <run id>`.

From a clone of `google-research/ple`, with Docker running:

```bash
uv run python -m kit check ../ple-harness --env-file local.env
uv run python eval/run.py ../ple-harness --env-file local.env --tasks wind-diaphragm-shear
uv run python eval/run.py ../ple-harness --env-file local.env
```

For an ablation, copy the entry and change one switch in `submission.yaml`. Use a separate `--out` folder so each run's artifacts stay apart.

## License

Apache 2.0 (see `LICENSE`). `serve.py` and `taskbridge.py` derive from Google's Apache-2.0 sample harness.
