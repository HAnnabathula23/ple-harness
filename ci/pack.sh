#!/usr/bin/env bash
# Encrypts an eval/run.py run folder for upload. The folder holds competition
# data (task copies are left out, but trajectories quote the tasks), which must
# not be redistributed, so it is never uploaded in the clear.
# Usage: RESULTS_PASSPHRASE=... ci/pack.sh <run dir> <log file> <out.tgz.enc>
set -euo pipefail
run=$1 log=$2 out=$3
: "${RESULTS_PASSPHRASE:?set RESULTS_PASSPHRASE (a repository secret)}"
[ ${#RESULTS_PASSPHRASE} -ge 20 ] || { echo "RESULTS_PASSPHRASE is too short" >&2; exit 1; }
mkdir -p "$run"
[ -f "$log" ] && cp "$log" "$run/console.log"
tar --exclude=./tasks -czf - -C "$run" . \
  | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt \
      -pass env:RESULTS_PASSPHRASE -out "$out"
echo "packed $(du -h "$out" | cut -f1) into $out"
