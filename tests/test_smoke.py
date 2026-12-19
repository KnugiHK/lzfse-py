"""Smoke test using the lzfse_block.bin fixture."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from lzfse import compress, decompress

def _find_ref_dir() -> Path:
    env_dir = os.environ.get("LZFSE_REF_DIR")
    if env_dir:
        return Path(env_dir)
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    cache_root = Path(xdg_cache) if xdg_cache else Path.home() / ".cache"
    candidates = (
        cache_root / "lzfse-ref",
        Path("/tmp/lzfse-ref"),
    )
    for candidate in candidates:
        if (candidate / "build" / "bin" / "lzfse").is_file() or (
            candidate / "src" / "lzvn_decode_base.c"
        ).is_file():
            return candidate
    return candidates[0]


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "lzfse_block.bin"
REF_BIN = _find_ref_dir() / "build" / "bin" / "lzfse"


@pytest.mark.smoke
def test_lzfse_block_fixture_smoke() -> None:
    data = FIXTURE_PATH.read_bytes()
    output = decompress(data)

    expected = b"SQLite format 3\x00" + b"backup data " * 200
    assert len(output) == 2416
    assert output.startswith(b"SQLite format 3\x00")
    assert output == expected

    recompressed = compress(output)
    assert len(recompressed) < len(output)
    assert decompress(recompressed) == output

    if REF_BIN.is_file() and os.access(REF_BIN, os.X_OK):
        proc = subprocess.run(
            [str(REF_BIN), "-decode"],
            input=data,
            capture_output=True,
            check=True,
        )
        assert output == proc.stdout
        proc_re = subprocess.run(
            [str(REF_BIN), "-decode"],
            input=recompressed,
            capture_output=True,
            check=True,
        )
        assert proc_re.stdout == output
