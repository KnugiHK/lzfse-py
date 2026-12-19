"""Command-line interface for LZFSE compression and decompression."""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import secrets
import stat
import struct
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO

from . import __version__
from ._decode import (
    _MAGIC_COMPRESSED_LZVN,
    _MAGIC_COMPRESSED_V1,
    _MAGIC_COMPRESSED_V2,
    _MAGIC_ENDOFSTREAM,
    _MAGIC_UNCOMPRESSED,
    _V1_HEADER_STRUCT,
    _V1_PREFIX_STRUCT,
    _V2_PREFIX_STRUCT,
)
from ._fse import LZFSEError
from ._stream import _open_output_file, compress_stream, decompress_stream

PROG = "lzfse-py"
LZFSE_SUFFIX = ".lzfse"
DEFAULT_MAX_OUTPUT = 64 * 1024 * 1024
_V1_PRESCAN_REST = struct.Struct("<6I")
_V2_PRESCAN_REST = struct.Struct("<IQQQ")


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser for the CLI."""
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Compress or decompress files using Apple's LZFSE algorithm.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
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
        type=str,
        default=None,
        metavar="BYTES|unlimited",
        help=(
            "Maximum decompressed output size in bytes, or 'unlimited' "
            f"(mode 'd' only; default: {DEFAULT_MAX_OUTPUT})"
        ),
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


def _prescan_stream_raw_size(reader: BinaryIO, max_output: int) -> None:
    """Reject oversized seekable streams by summing block header raw sizes in O(1) memory."""
    try:
        if not reader.seekable():
            return
        start_pos = reader.tell()
    except OSError:
        return

    try:
        total_raw = 0
        v1_rest_size = _V1_PREFIX_STRUCT.size - 4
        v1_hdr_tail = _V1_HEADER_STRUCT.size - _V1_PREFIX_STRUCT.size
        v2_rest_size = _V2_PREFIX_STRUCT.size - 4

        while True:
            magic_bytes = reader.read(4)
            if len(magic_bytes) < 4:
                return
            magic = int.from_bytes(magic_bytes, "little")

            if magic == _MAGIC_ENDOFSTREAM:
                return

            if magic == _MAGIC_UNCOMPRESSED:
                raw_hdr = reader.read(4)
                if len(raw_hdr) < 4:
                    return
                n_raw = int.from_bytes(raw_hdr, "little")
                total_raw += n_raw
                if total_raw > max_output:
                    raise LZFSEError("Decompressed output exceeds max_length")
                reader.seek(n_raw, os.SEEK_CUR)

            elif magic == _MAGIC_COMPRESSED_LZVN:
                lzvn_hdr = reader.read(8)
                if len(lzvn_hdr) < 8:
                    return
                n_raw = int.from_bytes(lzvn_hdr[0:4], "little")
                n_payload = int.from_bytes(lzvn_hdr[4:8], "little")
                total_raw += n_raw
                if total_raw > max_output:
                    raise LZFSEError("Decompressed output exceeds max_length")
                reader.seek(n_payload, os.SEEK_CUR)

            elif magic == _MAGIC_COMPRESSED_V1:
                v1_hdr = reader.read(v1_rest_size)
                if len(v1_hdr) < v1_rest_size:
                    return
                n_raw_bytes, _, _, _, n_lit_payload, n_lmd_payload = (
                    _V1_PRESCAN_REST.unpack(v1_hdr)
                )
                total_raw += n_raw_bytes
                if total_raw > max_output:
                    raise LZFSEError("Decompressed output exceeds max_length")
                reader.seek(v1_hdr_tail + n_lit_payload + n_lmd_payload, os.SEEK_CUR)

            elif magic == _MAGIC_COMPRESSED_V2:
                v2_hdr = reader.read(v2_rest_size)
                if len(v2_hdr) < v2_rest_size:
                    return
                n_raw_bytes, v0, v1, v2 = _V2_PRESCAN_REST.unpack(v2_hdr)
                header_size = v2 & 0xFFFFFFFF
                if header_size < _V2_PREFIX_STRUCT.size:
                    return
                n_lit_payload = (v0 >> 20) & 0xFFFFF
                n_lmd_payload = (v1 >> 40) & 0xFFFFF
                total_raw += n_raw_bytes
                if total_raw > max_output:
                    raise LZFSEError("Decompressed output exceeds max_length")
                reader.seek(
                    (header_size - _V2_PREFIX_STRUCT.size)
                    + n_lit_payload
                    + n_lmd_payload,
                    os.SEEK_CUR,
                )

            else:
                return
    except OSError:
        return
    finally:
        try:
            reader.seek(start_pos)
        except OSError:
            pass


def _open_reader(file_arg: str) -> contextlib.AbstractContextManager[BinaryIO]:
    """Return a context manager yielding stdin or an opened input file."""
    if file_arg == "-":
        return contextlib.nullcontext(sys.stdin.buffer)
    return open(file_arg, "rb")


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

    if args.mode == "c":
        if args.max_output is not None:
            return _error("--max-output is only valid in decompress mode ('d')")
        effective_max_output: int | None = None
        using_default_limit = False
    elif args.max_output is None:
        effective_max_output = DEFAULT_MAX_OUTPUT
        using_default_limit = True
    elif args.max_output.strip().lower() == "unlimited":
        effective_max_output = None
        using_default_limit = False
    else:
        try:
            parsed_max = int(args.max_output)
        except ValueError:
            return _error(
                f"invalid --max-output value '{args.max_output}' "
                "(expected non-negative integer or 'unlimited')"
            )
        if parsed_max < 0:
            return _error("--max-output must be non-negative")
        effective_max_output = parsed_max
        using_default_limit = False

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

    tmp_path: Path | None = None
    created_path: Path | None = None

    try:
        if output_path is None:
            with _open_reader(args.file) as reader:
                if args.mode == "d" and effective_max_output is not None:
                    _prescan_stream_raw_size(reader, effective_max_output)
                _run_stream(
                    args.mode, reader, sys.stdout.buffer, effective_max_output
                )
                sys.stdout.buffer.flush()
            return 0

        if not args.force:
            with _open_reader(args.file) as reader:
                if args.mode == "d" and effective_max_output is not None:
                    _prescan_stream_raw_size(reader, effective_max_output)
                with _open_output_file(output_path, overwrite=False) as writer:
                    created_path = output_path
                    _run_stream(args.mode, reader, writer, effective_max_output)
            return 0

        try:
            st = os.lstat(output_path)
        except FileNotFoundError:
            with _open_reader(args.file) as reader:
                if args.mode == "d" and effective_max_output is not None:
                    _prescan_stream_raw_size(reader, effective_max_output)
                with _open_output_file(output_path, overwrite=True) as writer:
                    created_path = output_path
                    _run_stream(args.mode, reader, writer, effective_max_output)
            return 0

        if stat.S_ISLNK(st.st_mode):
            return _error(f"refusing to write through symlink '{output_path}'")
        if stat.S_ISDIR(st.st_mode):
            return _error(f"'{output_path}' is a directory")

        if stat.S_ISREG(st.st_mode):
            with _open_reader(args.file) as reader:
                if args.mode == "d" and effective_max_output is not None:
                    _prescan_stream_raw_size(reader, effective_max_output)
                tmp_path, writer = _open_temp_output(output_path)
                with writer:
                    _run_stream(args.mode, reader, writer, effective_max_output)
            os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
            _check_not_symlink_for_replace(output_path)
            os.replace(tmp_path, output_path)
            tmp_path = None
            return 0

        with _open_reader(args.file) as reader:
            if args.mode == "d" and effective_max_output is not None:
                _prescan_stream_raw_size(reader, effective_max_output)
            with _open_output_file(output_path, overwrite=True) as writer:
                _run_stream(args.mode, reader, writer, effective_max_output)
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
        if using_default_limit and "exceeds max_length" in str(exc):
            return _error(
                f"{exc} (default limit {DEFAULT_MAX_OUTPUT} bytes; "
                "use --max-output BYTES or --max-output unlimited to override)"
            )
        return _error(str(exc))
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if created_path is not None:
            created_path.unlink(missing_ok=True)
        if output_path is not None and _is_symlink_error(exc):
            return _error(f"refusing to write through symlink '{output_path}'")
        return _error(str(exc))
