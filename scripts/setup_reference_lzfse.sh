#!/usr/bin/env bash
set -euo pipefail

REF_DIR="${LZFSE_REF_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/lzfse-ref}"
REF_REPO="${LZFSE_REF_REPO:-https://github.com/lzfse/lzfse.git}"

if [[ -L "$REF_DIR" ]]; then
  printf 'error: %s must not be a symlink\n' "$REF_DIR" >&2
  exit 1
elif [[ -d "$REF_DIR/.git" ]]; then
  ORIGIN_URL="$(git -C "$REF_DIR" config --get remote.origin.url || true)"
  if [[ "$ORIGIN_URL" != "$REF_REPO" ]]; then
    printf 'error: %s has unexpected remote.origin.url (%s != %s)\n' "$REF_DIR" "$ORIGIN_URL" "$REF_REPO" >&2
    exit 1
  fi
  git -C "$REF_DIR" pull --ff-only
elif [[ -e "$REF_DIR" ]]; then
  printf 'error: %s exists but is not a git repository\n' "$REF_DIR" >&2
  exit 1
else
  mkdir -p "$(dirname "$REF_DIR")"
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
