#!/usr/bin/env bash
# Serves an open-weight model with llama.cpp on this machine, for dev runs with
# no outside API: the kit's dataset terms and the competition FAQ allow a
# self-hosted model, quantized builds included.
#
# Usage: MODEL_API_KEY=... [EFFORT=low] [DRAFT=1] ci/serve_model.sh <model> <folder> [quant]
# e.g.   MODEL_API_KEY=$(openssl rand -hex 24) ci/serve_model.sh qwen4-35b-a3b ~/model
#
# Without a quant it takes the build that fits a 16 GB machine. DRAFT=1 lets the
# model guess several tokens ahead with the drafter its makers trained for it.
# The server listens on port 8080 on all addresses, since the kit's containers
# reach it over Docker's bridge, and refuses calls without the key.
set -euo pipefail
model=$1 dir=$2 quant=${3:-}
: "${MODEL_API_KEY:?set MODEL_API_KEY to a random key}"
[[ $quant =~ ^[A-Za-z0-9_.-]*$ ]] || { echo "bad quant: $quant" >&2; exit 1; }

LLAMA_TAG=b13689
# 96K tokens with an 8-bit cache take less memory than 64K at 16 bits
CONTEXT=${CONTEXT:-98304}

# The first two are Apache-2.0 mixtures of experts, which use about 3-4B of their
# weights per token. rev pins the files, so later runs use the same weights.
case $model in
  qwen4-35b-a3b)
    # The last file is an n-gram table that is read from disk. 2.6bpw (Ora) and
    # UD-IQ2_XXS (Unsloth) need about 12 GB of memory each. Ora's makers measured
    # better tool use over several turns at that size (54.2 against 50.7 on BFCL
    # multi-turn), and it needs no penalty on repeated words.
    # Low effort: on four CPUs, thinking took two thirds or more of the writing
    # time, and a task's time ran out before its files were written.
    quant=${quant:-2.6bpw}
    case $quant in
      *bpw)
        repo=oracomputing/Qwen4-35B-A3B-Ora-GGUF
        rev=9ec7eff2ded6ad0ed4b62ed43c0de63f1065e07b
        name=Qwen4-35B-A3B-Ora-$quant ;;
      *)
        repo=unsloth/Qwen4-35B-A3B-GGUF
        rev=3260a77d6f04ad2a5b227b1915b6a1d148140fad
        name=$quant/Qwen4-35B-A3B-$quant ;;
    esac
    files=("$name-00001-of-00002.gguf" "$name-00002-of-00002.gguf")
    options=(--lazy-mode on -ot per_layer_token_embd=CPU
             --chat-template-kwargs "{\"reasoning_effort\": \"${EFFORT:-low}\"}"
             --temp 1.0 --top-p 0.95 --top-k 20)
    [ "${DRAFT:-0}" = 0 ] || options+=(--spec-type draft-mtp)
    threads=(--threads 4)
    # The smallest builds sometimes loop; their maker advises this min-p and penalty.
    case $quant in
      UD-IQ1_*|UD-IQ2_XXS) options+=(--min-p 0.01 --presence-penalty 1.5) ;;
    esac ;;
  gemma-4-26b-a4b)
    # The open weights of gemma-4-26b, one of the competition's models.
    # UD-IQ3_XXS needs about 12 GB of memory; the limit on checkpoints (0.1 GB
    # each) leaves room for the task's containers. Guessing ahead from text it
    # has seen (ngram-mod) lets it rewrite a file a third faster. Without
    # preserve_thinking its template drops earlier thinking after a reminder,
    # and the server has to read the whole conversation again.
    repo=unsloth/gemma-4-26B-A4B-it-GGUF
    rev=c099eb48e663fd284577b04978a94ffccb261841
    quant=${quant:-UD-IQ3_XXS}
    files=("gemma-4-26B-A4B-it-$quant.gguf")
    options=(--reasoning on --ctx-checkpoints 8 --spec-type ngram-mod
             --chat-template-kwargs '{"preserve_thinking": true}'
             --temp 1.0 --top-p 0.95 --top-k 64)
    threads=(--threads 3 --threads-batch 4) ;;
  inkling-2-mini)
    # Also Apache-2.0. It runs half of its layers three times, so it uses 5.4B
    # weights per token. UD-IQ3_XXS needs about 14 GB of memory.
    repo=unsloth/Inkling-2-Mini-GGUF
    rev=8078d149286eec7193795413b9e0643da6d11fa1
    quant=${quant:-UD-IQ3_XXS}
    files=("Inkling-2-Mini-$quant.gguf")
    options=(--ctx-checkpoints 8
             --chat-template-kwargs "{\"reasoning_effort\": \"${EFFORT:-low}\"}"
             --temp 1.0 --top-p 1.0 --top-k 0 --min-p 0.0)
    if [ "${DRAFT:-0}" != 0 ]; then
      files+=(dspark-Inkling-2-Mini-Q8_0.gguf)
      options+=(--model-draft "$dir/dspark-Inkling-2-Mini-Q8_0.gguf"
                --spec-type draft-dspark --spec-draft-n-max 2)
    fi
    threads=(--threads 4) ;;
  muse-glimmer-1.5-30b)
    # Apache-2.0 and the strongest of its size, but every token uses all of its
    # 30B weights. Only for ci/speed_test.py so far.
    repo=ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF
    rev=910b6e20c9764098ef08b708df2e2be98a3c8394
    quant=${quant:-IQ2_XS}
    files=("Muse-Glimmer-1.5-30B-GSQ-RCO-$quant.gguf")
    options=(--ctx-checkpoints 8
             --chat-template-kwargs "{\"reasoning_effort\": \"${EFFORT:-low}\"}"
             --temp 1.0 --top-p 0.95)
    threads=(--threads 4) ;;
  *) echo "unknown model: $model" >&2; exit 1 ;;
esac
# The fastest counts measured on GitHub's runner, where llama.cpp would use 2 of
# the 4 CPUs. A bigger machine keeps llama.cpp's own choice.
[ "$(nproc)" -gt 4 ] || options+=("${threads[@]}")

mkdir -p "$dir/bin"
if ! command -v llama-server > /dev/null; then
  case "$(uname -m)" in
    x86_64)
      arch=x64
      sum=f84fd92b0566fde76df8951272fa713927506731fb66cfcd00d5c975467a668f ;;
    *)
      arch=arm64
      sum=83b21c60a6274537bf00d644c6bf53e9bf61f9c2350d0ec33ec19614279aa01d ;;
  esac
  curl -fsSL --retry 5 -o "$dir/llama.tar.gz" \
    "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-ubuntu-$arch.tar.gz"
  echo "$sum  $dir/llama.tar.gz" | sha256sum --check --quiet
  tar -xzf "$dir/llama.tar.gz" -C "$dir/bin" --strip-components=1
  rm "$dir/llama.tar.gz"
  export PATH="$dir/bin:$PATH" LD_LIBRARY_PATH="$dir/bin:${LD_LIBRARY_PATH:-}"
fi
llama-server --version 2>&1 | head -2

for file in "${files[@]}"; do
  name=${file##*/}
  [ -s "$dir/$name" ] || curl -fsSL --retry 5 -C - -o "$dir/$name" \
    "https://huggingface.co/$repo/resolve/$rev/$file"
done
ls -l "$dir"/*.gguf

# One slot: the agent, its auditor and the judge call one after another. Saved
# prompts (--cache-ram, in MiB) let the agent resume after an audit; one larger
# than the limit is not saved, and 70K tokens take about 1.8 GB. Repacking
# would keep a second copy of many weights (4 GB for Gemma) to write about 5%
# faster, and on a full machine that costs more speed than it brings.
LLAMA_API_KEY=$MODEL_API_KEY nohup llama-server \
  --model "$dir/${files[0]##*/}" --alias "$model" \
  --host 0.0.0.0 --port 8080 --ctx-size "$CONTEXT" --parallel 1 \
  --cache-type-k q8_0 --cache-type-v q8_0 \
  --cache-ram "${CACHE_RAM:-2560}" --load-mode mmap --no-repack \
  "${options[@]}" \
  > "$dir/server.log" 2>&1 &
pid=$!
for _ in $(seq 180); do
  if curl -fsS -o /dev/null http://127.0.0.1:8080/health 2> /dev/null; then
    echo "serving $model ($quant) on port 8080"
    exit 0
  fi
  kill -0 "$pid" 2> /dev/null || break
  sleep 5
done
echo "the model server did not start:" >&2
tail -40 "$dir/server.log" >&2
exit 1
