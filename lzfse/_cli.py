"""Command-line interface for LZFSE compression and decompression."""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import secrets
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO

from ._fse import LZFSEError
from ._stream import _open_output_file, compress_stream, decompress_stream

PROG = "lzfse-py"
LZFSE_SUFFIX = ".lzfse"


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser for the CLI."""
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Compress or decompress files using Apple's LZFSE algorithm.",
    )
    parser.add_argument(
        "mode",
        choices=("c", "d"),
        help="c to compress, d to decompress",
    )
    parser.add_argument(
        "file",
        metavar="FILE",
        help="Input file path (use '-' for stdin)",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="OUTPUT",
        default=None,
        help="Output file path (use '-' for stdout)",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Overwrite output file if it already exists",
    )
    parser.add_argument(
        "--max-output",
        type=int,
        default=None,
        metavar="BYTES",
        help="Maximum decompressed output size in bytes (mode 'd' only)",
    )
    return parser


def _resolve_output_path(
    mode: str,
    input_arg: str,
    output_arg: str | None,
) -> Path | None:
    """Determine the destination path, or None to write to stdout."""
    if output_arg == "-" or (output_arg is None and input_arg == "-"):
        return None
    if output_arg is not None:
        return Path(output_arg)
    if mode == "c":
        return Path(f"{input_arg}{LZFSE_SUFFIX}")

    input_path = Path(input_arg)
    if input_path.name.endswith(LZFSE_SUFFIX) and len(input_path.name) > len(
        LZFSE_SUFFIX
    ):
        return input_path.with_name(input_path.name[: -len(LZFSE_SUFFIX)])
    raise ValueError(
        f"cannot determine output path for '{input_arg}' "
        f"(expected '{LZFSE_SUFFIX}' suffix); specify -o/--output"
    )


def _error(message: str) -> int:
    """Print a formatted CLI error to stderr and return exit code 1."""
    print(f"{PROG}: error: {message}", file=sys.stderr)
    return 1


def _is_symlink_error(exc: OSError) -> bool:
    """Return True if an OSError indicates a symlink refusal."""
    return exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1))


def _open_temp_output(target: Path) -> tuple[Path, BinaryIO]:
    """Create a private sibling temp file without following symlinks."""
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    parent = target.parent
    for _ in range(32):
        tmp_path = parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(tmp_path, flags, 0o600)
        except FileExistsError:
            continue
        try:
            return tmp_path, os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            tmp_path.unlink(missing_ok=True)
            raise
    raise FileExistsError(f"failed to create temporary file in '{parent}'")


def _check_not_symlink_for_replace(path: Path) -> None:
    """Verify path is still not a symlink before replacing it."""
    if path.is_symlink():
        raise OSError(errno.ELOOP, "Refusing to write through symlink", os.fspath(path))
    if hasattr(os, "O_NOFOLLOW"):
        fd = os.open(
            path,
            os.O_WRONLY | os.O_NOFOLLOW | getattr(os, "O_BINARY", 0),
        )
        os.close(fd)


def _run_stream(
    mode: str,
    reader: BinaryIO,
    writer: BinaryIO,
    max_output: int | None,
) -> None:
    """Stream compress or decompress from reader to writer."""
    if mode == "c":
        compress_stream(reader, writer)
    else:
        decompress_stream(reader, writer, max_length=max_output)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the lzfse-py CLI and return a process exit code."""
    args = _build_parser().parse_args(argv)

    if args.max_output is not None and args.max_output < 0:
        return _error("--max-output must be non-negative")

    if args.file != "-":
        input_path = Path(args.file)
        if not input_path.exists():
            return _error(f"input file '{input_path}' does not exist")
        if input_path.is_dir():
            return _error(f"'{input_path}' is a directory")

    try:
        output_path = _resolve_output_path(args.mode, args.file, args.output)
    except ValueError as exc:
        return _error(str(exc))

    if output_path is not None:
        if output_path.is_symlink():
            return _error(f"refusing to write through symlink '{output_path}'")
        if not args.force and output_path.exists():
            return _error(
                f"output file '{output_path}' already exists (use -f/--force to overwrite)"
            )

    reader_cm = (
        contextlib.nullcontext(sys.stdin.buffer)
        if args.file == "-"
        else open(args.file, "rb")
    )

    tmp_path: Path | None = None
    created_path: Path | None = None

    try:
        if output_path is None:
            with reader_cm as reader:
                _run_stream(args.mode, reader, sys.stdout.buffer, args.max_output)
                sys.stdout.buffer.flush()
            return 0

        if not args.force:
            with reader_cm as reader:
                with _open_output_file(output_path, overwrite=False) as writer:
                    created_path = output_path
                    _run_stream(args.mode, reader, writer, args.max_output)
            return 0

        try:
            st = os.lstat(output_path)
        except FileNotFoundError:
            with reader_cm as reader:
                with _open_output_file(output_path, overwrite=True) as writer:
                    created_path = output_path
                    _run_stream(args.mode, reader, writer, args.max_output)
            return 0

        if stat.S_ISLNK(st.st_mode):
            return _error(f"refusing to write through symlink '{output_path}'")
        if stat.S_ISDIR(st.st_mode):
            return _error(f"'{output_path}' is a directory")

        if stat.S_ISREG(st.st_mode):
            with reader_cm as reader:
                tmp_path, writer = _open_temp_output(output_path)
                with writer:
                    _run_stream(args.mode, reader, writer, args.max_output)
            _check_not_symlink_for_replace(output_path)
            os.replace(tmp_path, output_path)
            tmp_path = None
            return 0

        with reader_cm as reader:
            with _open_output_file(output_path, overwrite=True) as writer:
                _run_stream(args.mode, reader, writer, args.max_output)
        return 0

    except FileExistsError:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if created_path is not None:
            created_path.unlink(missing_ok=True)
        return _error(
            f"output file '{output_path}' already exists (use -f/--force to overwrite)"
        )
    except LZFSEError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if created_path is not None:
            created_path.unlink(missing_ok=True)
        return _error(str(exc))
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if created_path is not None:
            created_path.unlink(missing_ok=True)
        if output_path is not None and _is_symlink_error(exc):
            return _error(f"refusing to write through symlink '{output_path}'")
        return _error(str(exc))
