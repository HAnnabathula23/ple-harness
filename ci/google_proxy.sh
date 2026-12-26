#!/usr/bin/env bash
# Serves Google's Gemini models on this machine through the kit's own model proxy
# (kit/model_proxy: the same LiteLLM version, callbacks and settings). The kit
# reaches them with a Google Cloud project; this uses a key of the Gemini
# platform's express mode, which needs no billing account. Google does not train
# on what customers of that platform send, so the dev tasks may go there.
#
# Usage: GOOGLE_EXPRESS_KEY=... MODEL_PROXY_KEY=... \
#          ci/google_proxy.sh <kit folder> <folder> "<model> ..." [port]
#
# It ends when every model has answered a first question. MODEL_PROXY_KEY is the
# key that callers of the proxy have to present. GOOGLE_BASE points it elsewhere,
# for the workflow's self-test.
set -euo pipefail
kit=$1 dir=$2 models=$3 port=${4:-8080}
: "${GOOGLE_EXPRESS_KEY:?a Gemini model needs the secret GOOGLE_EXPRESS_KEY}"
: "${MODEL_PROXY_KEY:?set MODEL_PROXY_KEY to a random key}"
[[ $models =~ ^gemini-[a-z0-9.-]+(\ gemini-[a-z0-9.-]+)*$ ]] ||
  { echo "bad models: $models" >&2; exit 1; }
base=${GOOGLE_BASE:-https://aiplatform.googleapis.com/v1/publishers/google}
judge=gemini-3.1-pro-preview  # grades the rubric tasks, whatever model works

mkdir -p "$dir"
cp "$kit"/kit/model_proxy/{effort_default,judge_fallback}.py "$dir"
{
  echo "model_list:"
  for name in $(printf '%s\n' $models $judge | sort -u); do
    echo "  - {model_name: $name, litellm_params: {model: gemini/$name," \
      "api_base: \"$base\", api_key: os.environ/GOOGLE_EXPRESS_KEY}}"
  done
  sed -n '/^litellm_settings:/,$p' "$kit/kit/model_proxy/config.yaml"
} > "$dir/config.yaml"

version=$(grep -o "litellm\[proxy,google\]==[0-9.]*" "$kit/kit/model_proxy/start.sh")
# the proxy finds the callbacks beside its settings
(cd "$dir" && nohup uv run --no-project --python 3.11 --with "$version" litellm \
  --config config.yaml --host 0.0.0.0 --port "$port" > server.log 2>&1 &)
if ! curl -fs --retry 90 --retry-delay 2 --retry-connrefused -o /dev/null \
  "http://127.0.0.1:$port/health/liveliness"; then
  echo "::error::the proxy did not start"
  tail -20 "$dir/server.log"
  exit 1
fi
echo "$version is up"

for name in $models; do  # fails here, not in the middle of a task
  answer=$(printf 'header = "Authorization: Bearer %s"\n' "$MODEL_PROXY_KEY" |
    curl -sS --max-time 300 -K - -H 'Content-Type: application/json' -d "{
      \"model\": \"$name\", \"reasoning_effort\": \"low\", \"max_tokens\": 2000,
      \"messages\": [{\"role\": \"user\", \"content\": \"Say OK.\"}]}" \
    "http://127.0.0.1:$port/v1/chat/completions")
  if ! jq -ce '[.model, .choices[0].message.content, .usage.total_tokens]
      | select(.[1])' <<< "$answer"; then
    echo "::error::$name did not answer: $(jq -r '.error.message' <<< "$answer" | head -c 600)"
    exit 1
  fi
done
