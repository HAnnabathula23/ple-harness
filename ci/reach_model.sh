#!/usr/bin/env bash
# For the practice workflow: starts what a model without a slash in its name is
# reached by, and tells the next steps its address, its key and the harness's limits.
#
# Usage: ci/reach_model.sh "<model> ..."    (all Gemini, or all of ci/hosted.py)
set -euo pipefail
models=$1
key=$(openssl rand -hex 24)
echo "::add-mask::$key"
if [[ $models = gemini-* ]]; then
  git init -q ../ple
  git -C ../ple fetch -q --depth 1 "$PLE_REPO" "$PLE_COMMIT"
  git -C ../ple checkout -q FETCH_HEAD
  MODEL_PROXY_KEY=$key ci/google_proxy.sh ../ple ../proxy "$models"
else
  # a practice run has its own time limit
  limits=$(python3 ci/hosted.py settings "${models%% *}" | tr ' ' '\n' |
    grep -v TIME_LIMIT_SEC | paste -sd, -) ||
    { echo "::error::unknown model: $models"; exit 1; }
  echo "LIVE_LIMITS=$limits" >> "$GITHUB_ENV"
  MODEL_API_KEY=$key python3 ci/hosted.py start ../proxy "$models"
fi
echo "PROXY_KEY=$key" >> "$GITHUB_ENV"
echo "LIVE_BASE_URL=http://127.0.0.1:8080/v1" >> "$GITHUB_ENV"
