"""Tests for the lzfse-py command-line interface."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import lzfse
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
    assert lzfse.__version__ == pyproject["project"]["version"]
    assert pyproject["project"]["license"] == "BSD-3-Clause"
    assert (
        pyproject["project"]["urls"]["Repository"]
        == "https://github.com/KnugiHK/lzfse-py"
    )


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    expected = f"lzfse-py {lzfse.__version__}"
    for flag in ("--version", "-V"):
        with pytest.raises(SystemExit) as exc_info:
            main([flag])
        assert exc_info.value.code == 0
        assert capsys.readouterr().out.strip() == expected

    proc = subprocess.run(
        [sys.executable, "-m", "lzfse", "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == expected


def test_cli_refuses_symlinks_live_and_dangling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Decompress target symlink (live and dangling)
    evil_lzfse = tmp_path / "evil.lzfse"
    evil_lzfse.write_bytes(compress(b"decoded payload " * 10))
    live_target = tmp_path / "secret.txt"
    live_target.write_bytes(b"DO-NOT-OVERWRITE")
    decomp_out = tmp_path / "evil"
    decomp_out.symlink_to(live_target)

    for extra_args in ([], ["-f"]):
        assert main(["d", str(evil_lzfse), *extra_args]) == 1
        assert "symlink" in capsys.readouterr().err.lower()
        assert decomp_out.is_symlink()
        assert live_target.read_bytes() == b"DO-NOT-OVERWRITE"

    decomp_out.unlink()
    dangling_target = tmp_path / "missing_decomp_target.txt"
    decomp_out.symlink_to(dangling_target)
    for extra_args in ([], ["-f"]):
        assert main(["d", str(evil_lzfse), *extra_args]) == 1
        assert "symlink" in capsys.readouterr().err.lower()
        assert decomp_out.is_symlink()
        assert not dangling_target.exists()

    # Compress target symlink (live and dangling)
    evil_txt = tmp_path / "evil.txt"
    evil_txt.write_bytes(b"plaintext payload " * 10)
    comp_out = tmp_path / "evil.txt.lzfse"
    comp_out.symlink_to(live_target)

    for extra_args in ([], ["-f"]):
        assert main(["c", str(evil_txt), *extra_args]) == 1
        assert "symlink" in capsys.readouterr().err.lower()
        assert comp_out.is_symlink()
        assert live_target.read_bytes() == b"DO-NOT-OVERWRITE"

    comp_out.unlink()
    dangling_comp_target = tmp_path / "missing_comp_target.lzfse"
    comp_out.symlink_to(dangling_comp_target)
    for extra_args in ([], ["-f"]):
        assert main(["c", str(evil_txt), *extra_args]) == 1
        assert "symlink" in capsys.readouterr().err.lower()
        assert comp_out.is_symlink()
        assert not dangling_comp_target.exists()


def test_cli_max_output_streaming_and_cleanup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import struct

    # Negative --max-output rejected
    src_ok = tmp_path / "ok.lzfse"
    src_ok.write_bytes(compress(b"hello world"))
    assert main(["d", str(src_ok), "--max-output", "-1"]) == 1
    assert "non-negative" in capsys.readouterr().err

    # Within limit succeeds
    ok_out = tmp_path / "ok.out"
    assert main(["d", str(src_ok), "-o", str(ok_out), "--max-output", "11"]) == 0
    assert ok_out.read_bytes() == b"hello world"

    # ~100 KB -> ~13.55 MB amplifying stream fails with rc=1 and removes partial output
    lzvn_payload = (
        b"\xe1A\x00\x01" + (b"\xf0\xff" * 50000) + b"\x06\x00\x00\x00\x00\x00\x00\x00"
    )
    raw_len = 4 + 50000 * 271
    bomb = b"bvxn" + struct.pack("<II", raw_len, len(lzvn_payload)) + lzvn_payload + b"bvx$"
    bomb_path = tmp_path / "bomb.lzfse"
    bomb_path.write_bytes(bomb)

    new_out = tmp_path / "bomb.out"
    assert main(["d", str(bomb_path), "-o", str(new_out), "--max-output", "4096"]) == 1
    assert "exceeds max_length" in capsys.readouterr().err
    assert not new_out.exists()

    # With -f on an existing file, exceeding --max-output leaves existing file untouched
    keep_out = tmp_path / "keep.out"
    keep_out.write_bytes(b"original-content")
    assert (
        main(["d", str(bomb_path), "-o", str(keep_out), "-f", "--max-output", "4096"])
        == 1
    )
    assert "exceeds max_length" in capsys.readouterr().err
    assert keep_out.read_bytes() == b"original-content"

    # Subprocess streaming mode check with --max-output
    proc = subprocess.run(
        [sys.executable, "-m", "lzfse", "d", "-", "--max-output", "4096"],
        cwd=ROOT,
        input=bomb,
        capture_output=True,
    )
    assert proc.returncode == 1
    assert b"exceeds max_length" in proc.stderr
    assert len(proc.stdout) <= 4096


def test_cli_max_output_mode_validation_and_default_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import tracemalloc

    # Reject --max-output in compress mode without creating output
    src_txt = tmp_path / "sample.txt"
    src_txt.write_bytes(b"hello lzfse")
    comp_out = tmp_path / "sample.txt.lzfse"
    for val in ("1024", "unlimited"):
        assert main(["c", str(src_txt), "--max-output", val]) == 1
        assert "only valid in decompress mode" in capsys.readouterr().err
        assert not comp_out.exists()

    # Reject non-integer --max-output values
    src_lzfse = tmp_path / "sample.lzfse"
    src_lzfse.write_bytes(compress(b"hello lzfse"))
    assert main(["d", str(src_lzfse), "--max-output", "abc"]) == 1
    assert "invalid --max-output" in capsys.readouterr().err

    # 102 MiB compact bvx2 bomb
    single_block = compress(b"\x00" * 262_144)[:-4]
    bomb = single_block * 408 + b"bvx$"
    bomb_path = tmp_path / "bomb102.lzfse"
    bomb_path.write_bytes(bomb)
    default_out = tmp_path / "bomb102"

    # Default CLI path (no --max-output) rejects via header pre-scan with zero output file
    tracemalloc.start()
    try:
        assert main(["d", str(bomb_path)]) == 1
        _, default_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    err = capsys.readouterr().err
    assert "exceeds max_length" in err
    assert "default limit" in err
    assert "--max-output" in err
    assert not default_out.exists()
    assert default_peak < 4 * 1024 * 1024

    # Default CLI path via stdin (non-seekable) also fails cleanly
    proc = subprocess.run(
        [sys.executable, "-m", "lzfse", "d", "-"],
        cwd=ROOT,
        input=bomb,
        capture_output=True,
    )
    assert proc.returncode == 1
    assert b"default limit" in proc.stderr

    # Explicit --max-output unlimited succeeds in bounded memory
    unlimited_out = tmp_path / "unlimited.bin"
    tracemalloc.start()
    try:
        assert (
            main(
                [
                    "d",
                    str(bomb_path),
                    "-o",
                    str(unlimited_out),
                    "--max-output",
                    "unlimited",
                ]
            )
            == 0
        )
        _, unlimited_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert unlimited_out.stat().st_size == 408 * 262_144
    assert unlimited_peak < 8 * 1024 * 1024


def test_cli_reader_errors_fd_cleanup_and_force_mode_preservation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import stat

    # Output path is a directory with -f (must return 1 cleanly without leaking reader FD)
    src = tmp_path / "input.txt"
    src.write_bytes(b"hello lzfse")
    out_dir = tmp_path / "outdir"
    out_dir.mkdir()
    assert main(["c", str(src), "-o", str(out_dir), "-f"]) == 1
    assert "is a directory" in capsys.readouterr().err

    if os.name == "posix":
        # -f overwrite on existing regular file preserves its permissions
        existing = tmp_path / "existing.lzfse"
        existing.write_bytes(b"old")
        os.chmod(existing, 0o640)
        assert main(["c", str(src), "-o", str(existing), "-f"]) == 0
        assert stat.S_IMODE(existing.stat().st_mode) == 0o640
        assert decompress(existing.read_bytes()) == b"hello lzfse"

        # Unreadable input file returns clean rc=1 error instead of unhandled PermissionError
        if os.geteuid() != 0:
            unreadable = tmp_path / "unreadable.txt"
            unreadable.write_bytes(b"secret")
            os.chmod(unreadable, 0)
            try:
                assert main(["c", str(unreadable)]) == 1
                assert "error:" in capsys.readouterr().err
            finally:
                os.chmod(unreadable, 0o600)
