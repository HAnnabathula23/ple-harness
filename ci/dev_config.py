"""Points submission.yaml at a dev model and overrides harness switches.

Dev runs only: the committed submission.yaml keeps the google-cloud model that
Stage 2 runs. Usage:

  python ci/dev_config.py submission.yaml --model qwen4-35b-a3b \
      --env "REVIEWER=0 X=1"

The default base URL is a placeholder: for a model on the same machine, pass
its address to the kit with --model-base-url (see the kit's
docs/local-models.md). A model of the competition's own list (SPONSORED) keeps the
kit's route for it, by way of MODEL_PROXY_URL (ci/google_proxy.sh).
"""

from __future__ import annotations

import argparse
import re

KEY = re.compile(r"[A-Z][A-Z0-9_]*")
VALUE = re.compile(r"[A-Za-z0-9_.:/+-]*")
SPONSORED = ("gemini-3.1-pro-preview",)


def patch(text: str, model: str, base_url: str, overrides: dict[str, str]) -> str:
  lines = text.splitlines()
  out, in_env, seen = [], False, set()
  for line in lines:
    if line.startswith("model_base_url:"):
      continue  # replaced below
    if line.startswith("model_api:"):
      if model in SPONSORED:
        out.append(f"model_api: google-cloud/{model}")
      else:
        out.append(f"model_api: openai-compatible/{model}")
        out.append(f"model_base_url: {base_url}")
      continue
    if line.startswith("env:"):
      in_env = True
    elif in_env and line and not line.startswith(" "):
      in_env = False
    m = re.match(r"  ([A-Z][A-Z0-9_]*):", line) if in_env else None
    if m and m.group(1) in overrides:
      key = m.group(1)
      out.append(f'  {key}: "{overrides[key]}"')
      seen.add(key)
      continue
    out.append(line)
  missing = [f'  {k}: "{v}"' for k, v in overrides.items() if k not in seen]
  if missing:
    if "env:" not in out:
      out.append("env:")
    end = out.index("env:") + 1
    while end < len(out) and out[end].startswith(" "):
      end += 1  # the end of the env block
    out[end:end] = missing
  return "\n".join(out) + "\n"


def parse(env: str) -> dict[str, str]:
  overrides = {}
  for item in env.split():
    key, sep, value = item.partition("=")
    if not sep or not KEY.fullmatch(key) or not VALUE.fullmatch(value):
      raise SystemExit(f"bad override {item!r}: use KEY=value")
    overrides[key] = value
  return overrides


def main() -> None:
  ap = argparse.ArgumentParser()
  ap.add_argument("path")
  ap.add_argument("--model", required=True)
  ap.add_argument("--base-url", default="https://llm.example.org/v1")
  ap.add_argument("--env", default="")
  a = ap.parse_args()
  if not re.fullmatch(r"[A-Za-z0-9_.:/-]+", a.model):
    raise SystemExit(f"bad model id {a.model!r}")
  if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9_./-]*)?",
                      a.base_url):
    raise SystemExit(f"bad base URL {a.base_url!r}")
  with open(a.path, encoding="utf-8") as f:
    text = patch(f.read(), a.model, a.base_url, parse(a.env))
  with open(a.path, "w", encoding="utf-8") as f:  # only once it is all valid
    f.write(text)


if __name__ == "__main__":
  main()
