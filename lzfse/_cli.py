"""Command-line interface for LZFSE compression and decompression."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from ._decode import decompress
from ._encode import compress
from ._fse import LZFSEError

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


def main(argv: Sequence[str] | None = None) -> int:
    """Run the lzfse-py CLI and return a process exit code."""
    args = _build_parser().parse_args(argv)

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

    if output_path is not None and not args.force and output_path.exists():
        return _error(
            f"output file '{output_path}' already exists (use -f/--force to overwrite)"
        )

    try:
        data = (
            sys.stdin.buffer.read()
            if args.file == "-"
            else Path(args.file).read_bytes()
        )
    except OSError as exc:
        return _error(str(exc))

    try:
        result = compress(data) if args.mode == "c" else decompress(data)
    except LZFSEError as exc:
        return _error(str(exc))

    try:
        if output_path is None:
            sys.stdout.buffer.write(result)
            sys.stdout.buffer.flush()
        elif args.force:
            output_path.write_bytes(result)
        else:
            with output_path.open("xb") as fh:
                fh.write(result)
    except FileExistsError:
        return _error(
            f"output file '{output_path}' already exists (use -f/--force to overwrite)"
        )
    except OSError as exc:
        return _error(str(exc))

    return 0
