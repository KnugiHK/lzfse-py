"""Tests for the lzfse-py command-line interface."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from lzfse import compress, decompress
from lzfse._cli import main

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = Path(__file__).parent / "fixtures" / "lzfse_block.bin"


@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("empty.bin", b""),
        ("small.txt", b"ABCD1234" * 20),
        ("large.txt", b"The quick brown fox jumps over the lazy dog.\n" * 400),
        ("archive.tar.gz", b"Header-" * 300 + bytes(range(256))),
    ],
)
def test_cli_compress_and_decompress_roundtrip(
    tmp_path: Path, filename: str, payload: bytes
) -> None:
    src = tmp_path / filename
    src.write_bytes(payload)

    rc = main(["c", str(src)])
    assert rc == 0

    compressed_path = tmp_path / f"{filename}.lzfse"
    assert compressed_path.is_file()
    assert src.read_bytes() == payload
    assert decompress(compressed_path.read_bytes()) == payload

    src.unlink()
    rc = main(["d", str(compressed_path)])
    assert rc == 0
    assert src.is_file()
    assert src.read_bytes() == payload


def test_cli_explicit_output_and_fixture(tmp_path: Path) -> None:
    restored = tmp_path / "restored.bin"
    assert main(["d", str(FIXTURE_PATH), "-o", str(restored)]) == 0
    expected = b"SQLite format 3\x00" + b"backup data " * 200
    assert restored.read_bytes() == expected

    recompressed = tmp_path / "recompressed.custom"
    assert main(["c", str(restored), "--output", str(recompressed)]) == 0
    assert decompress(recompressed.read_bytes()) == expected


def test_cli_overwrite_protection_and_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "sample.txt"
    src.write_bytes(b"hello lzfse " * 50)
    out = tmp_path / "sample.txt.lzfse"
    out.write_bytes(b"existing-content")

    assert main(["c", str(src)]) == 1
    captured = capsys.readouterr()
    assert "already exists" in captured.err
    assert out.read_bytes() == b"existing-content"

    assert main(["c", str(src), "-f"]) == 0
    assert decompress(out.read_bytes()) == src.read_bytes()

    # In-place overwrite with -o <same-file> -f
    assert main(["d", str(out), "-o", str(out), "--force"]) == 0
    assert out.read_bytes() == src.read_bytes()


@pytest.mark.parametrize("filename", ["data.bin", ".lzfse"])
def test_cli_decompress_requires_lzfse_suffix_without_output(
    tmp_path: Path, filename: str, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / filename
    src.write_bytes(compress(b"payload"))

    assert main(["d", str(src)]) == 1
    captured = capsys.readouterr()
    assert "cannot determine output path" in captured.err


def test_cli_error_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Nonexistent input file
    missing = tmp_path / "missing.txt"
    assert main(["c", str(missing)]) == 1
    assert "does not exist" in capsys.readouterr().err

    # Directory input
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    assert main(["c", str(subdir)]) == 1
    assert "is a directory" in capsys.readouterr().err

    # Corrupt LZFSE input must fail and not create or clobber output even with -f
    corrupt = tmp_path / "corrupt.lzfse"
    corrupt.write_bytes(b"not-valid-lzfse")
    new_out = tmp_path / "corrupt"
    assert main(["d", str(corrupt)]) == 1
    assert "error:" in capsys.readouterr().err
    assert not new_out.exists()

    existing_out = tmp_path / "keep.bin"
    existing_out.write_bytes(b"keep-me")
    assert main(["d", str(corrupt), "-o", str(existing_out), "-f"]) == 1
    assert "error:" in capsys.readouterr().err
    assert existing_out.read_bytes() == b"keep-me"

    # Invalid mode rejected by argparse with SystemExit(2)
    with pytest.raises(SystemExit) as exc_info:
        main(["x", str(corrupt)])
    assert exc_info.value.code == 2


def test_cli_subprocess_stdin_stdout_and_help(tmp_path: Path) -> None:
    help_proc = subprocess.run(
        [sys.executable, "-m", "lzfse", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "lzfse-py" in help_proc.stdout

    raw = b"Streamed payload via stdin/stdout! " * 150
    comp_proc = subprocess.run(
        [sys.executable, "-m", "lzfse", "c", "-"],
        cwd=ROOT,
        input=raw,
        capture_output=True,
        check=True,
    )
    assert decompress(comp_proc.stdout) == raw

    decomp_proc = subprocess.run(
        [sys.executable, "-m", "lzfse", "d", "-"],
        cwd=ROOT,
        input=comp_proc.stdout,
        capture_output=True,
        check=True,
    )
    assert decomp_proc.stdout == raw

    # File -> stdout with -o -
    src = tmp_path / "input.bin"
    src.write_bytes(raw)
    to_stdout = subprocess.run(
        [sys.executable, "-m", "lzfse", "c", str(src), "-o", "-"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    assert decompress(to_stdout.stdout) == raw

    # stdin -> file with -o <file>
    out_file = tmp_path / "restored.bin"
    subprocess.run(
        [sys.executable, "-m", "lzfse", "d", "-", "-o", str(out_file)],
        cwd=ROOT,
        input=to_stdout.stdout,
        capture_output=True,
        check=True,
    )
    assert out_file.read_bytes() == raw


def test_pyproject_script_entrypoint() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["name"] == "lzfse-py"
    assert pyproject["project"]["scripts"]["lzfse-py"] == "lzfse._cli:main"
