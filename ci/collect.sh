#!/usr/bin/env bash
# Downloads a dev-eval workflow run's encrypted results and decrypts them into
# the kit's runs/ folder (never into this repository: they hold competition
# data). Run it from this repository, with gh logged in.
# Usage: RESULTS_PASSPHRASE=... ci/collect.sh <workflow run id> [kit dir]
set -euo pipefail
id=$1 kit=${2:-../ple}
: "${RESULTS_PASSPHRASE:?set RESULTS_PASSPHRASE}"
dest="$kit/runs/ci-$id"
mkdir -p "$dest"
dl=$(mktemp -d)
trap 'rm -rf "$dl"' EXIT
gh run download "$id" --dir "$dl"
for f in "$dl"/*/*.tgz.enc; do
  name=$(basename "$f" .tgz.enc)
  mkdir -p "$dest/$name"
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
      -pass env:RESULTS_PASSPHRASE -in "$f" | tar -xzf - -C "$dest/$name"
done
python3 "$(dirname "$0")/summary.py" "$dest"/*/results.json
echo
echo "Runs are in $dest. To make one run the entry's artifacts (the final run only):"
echo "  cd $kit && for d in runs/ci-$id/*/; do uv run python -m kit artifacts ../$(basename "$PWD") --from \"\$d\"; done"
