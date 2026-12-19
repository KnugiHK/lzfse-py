#!/usr/bin/env bash
set -euo pipefail

REF_DIR="${LZFSE_REF_DIR:-/tmp/lzfse-ref}"
REF_REPO="${LZFSE_REF_REPO:-https://github.com/lzfse/lzfse.git}"

if [[ -d "$REF_DIR/.git" ]]; then
  git -C "$REF_DIR" pull --ff-only
elif [[ -e "$REF_DIR" ]]; then
  printf 'error: %s exists but is not a git repository\n' "$REF_DIR" >&2
  exit 1
else
  git clone "$REF_REPO" "$REF_DIR"
fi

make -C "$REF_DIR"

if [[ ! -x "$REF_DIR/build/bin/lzfse" ]]; then
  printf 'error: reference lzfse binary was not built at %s/build/bin/lzfse\n' "$REF_DIR" >&2
  exit 1
fi

if [[ ! -f "$REF_DIR/src/lzvn_decode_base.c" ]]; then
  printf 'error: reference LZVN source is missing at %s/src/lzvn_decode_base.c\n' "$REF_DIR" >&2
  exit 1
fi

printf 'Reference LZFSE ready at %s\n' "$REF_DIR"
