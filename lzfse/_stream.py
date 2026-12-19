"""Incremental streaming compression, decompression, iterators, and I/O helpers."""

from __future__ import annotations

import errno
import os
import struct
from collections.abc import Iterable, Iterator
from typing import BinaryIO

from ._decode import (
    _MAGIC_COMPRESSED_LZVN,
    _MAGIC_COMPRESSED_V1,
    _MAGIC_COMPRESSED_V2,
    _MAGIC_ENDOFSTREAM,
    _MAGIC_UNCOMPRESSED,
    _V1_HEADER_STRUCT,
    _V2_PREFIX_STRUCT,
    _decode_lzfse_block,
    _parse_v1_header,
    _parse_v2_header,
    _validate_lzfse_header,
)
from ._encode import _MAX_D_VALUE, compress
from ._fse import BufferLike, LZFSEError, as_byte_view
from ._lzvn import decode_lzvn

_EOS_BYTES = struct.pack("<I", _MAGIC_ENDOFSTREAM)
_HISTORY_SIZE = _MAX_D_VALUE


def _validate_chunk_size(chunk_size: int) -> None:
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int):
        raise TypeError("chunk_size must be an int")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")


def _validate_max_length(max_length: int | None) -> None:
    if max_length is not None:
        if isinstance(max_length, bool) or not isinstance(max_length, int):
            raise TypeError("max_length must be an int or None")
        if max_length < 0:
            raise ValueError("max_length must be non-negative")


class LZFSECompressor:
    """Incremental LZFSE stream compressor."""

    def __init__(self, *, chunk_size: int = 262144) -> None:
        _validate_chunk_size(chunk_size)
        self._chunk_size = chunk_size
        self._buf = bytearray()
        self._finished = False

    def compress(self, data: BufferLike) -> bytes:
        """Feed input bytes and return any compressed stream bytes produced so far."""
        if self._finished:
            raise ValueError("Compressor has already been finished")

        mv = as_byte_view(data)
        n = len(mv)
        if n == 0:
            return b""

        chunk_size = self._chunk_size
        if len(self._buf) + n < chunk_size:
            self._buf.extend(mv)
            return b""

        out = bytearray()
        pos = 0

        if self._buf:
            take = chunk_size - len(self._buf)
            self._buf.extend(mv[:take])
            pos = take
            out.extend(compress(self._buf)[:-4])
            self._buf.clear()

        while n - pos >= chunk_size:
            out.extend(compress(mv[pos : pos + chunk_size])[:-4])
            pos += chunk_size

        if pos < n:
            self._buf.extend(mv[pos:])

        return bytes(out)

    def finish(self) -> bytes:
        """Flush any buffered data, emit the end-of-stream marker, and return final bytes."""
        if self._finished:
            return b""

        self._finished = True
        if self._buf:
            result = compress(self._buf)
            self._buf.clear()
            return result
        return _EOS_BYTES

    def __enter__(self) -> LZFSECompressor:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.finish()


class LZFSEDecompressor:
    """Incremental LZFSE stream decompressor supporting arbitrary input boundaries."""

    def __init__(self, *, max_length: int | None = None) -> None:
        _validate_max_length(max_length)
        self._max_length = max_length
        self._total_output = 0
        self._in_buf = bytearray()
        self._history = bytearray()
        self._finished = False
        self._pending_size: int | None = None

    @property
    def finished(self) -> bool:
        """Whether the end-of-stream marker (``bvx$``) has been consumed."""
        return self._finished

    def decompress(self, data: BufferLike) -> bytes:
        """Feed compressed bytes and return newly decoded output from complete blocks."""
        mv = as_byte_view(data)
        if self._finished or len(mv) == 0:
            return b""

        self._in_buf.extend(mv)
        if self._pending_size is not None and len(self._in_buf) < self._pending_size:
            return b""
        self._pending_size = None

        src = memoryview(self._in_buf)
        src_len = len(src)
        pos = 0
        start_len = len(self._history)
        max_length = self._max_length

        try:
            while True:
                avail = src_len - pos
                if avail < 4:
                    break

                magic = int.from_bytes(src[pos : pos + 4], "little")

                if magic == _MAGIC_ENDOFSTREAM:
                    pos += 4
                    self._finished = True
                    break

                if magic == _MAGIC_UNCOMPRESSED:
                    if avail < 8:
                        break
                    n_raw = int.from_bytes(src[pos + 4 : pos + 8], "little")
                    if max_length is not None and n_raw > max_length - self._total_output:
                        raise LZFSEError("Decompressed output exceeds max_length")
                    total = 8 + n_raw
                    if avail < total:
                        self._pending_size = total
                        break
                    self._history.extend(src[pos + 8 : pos + total])
                    self._total_output += n_raw
                    pos += total

                elif magic == _MAGIC_COMPRESSED_LZVN:
                    if avail < 12:
                        break
                    n_raw = int.from_bytes(src[pos + 4 : pos + 8], "little")
                    n_payload = int.from_bytes(src[pos + 8 : pos + 12], "little")
                    if n_raw == 0 or n_payload == 0:
                        raise LZFSEError("Invalid empty LZVN block")
                    if max_length is not None and n_raw > max_length - self._total_output:
                        raise LZFSEError("Decompressed output exceeds max_length")
                    total = 12 + n_payload
                    if avail < total:
                        self._pending_size = total
                        break
                    block_start = len(self._history)
                    remaining = (
                        None if max_length is None else max_length - self._total_output
                    )
                    decode_lzvn(
                        src,
                        pos + 12,
                        pos + total,
                        self._history,
                        n_raw,
                        max_dst_len=(
                            None
                            if remaining is None
                            else block_start + remaining + 1
                        ),
                    )
                    produced = len(self._history) - block_start
                    if remaining is not None and produced > remaining:
                        raise LZFSEError("Decompressed output exceeds max_length")
                    self._total_output += produced
                    pos += total

                elif magic == _MAGIC_COMPRESSED_V1:
                    header_size = _V1_HEADER_STRUCT.size
                    if avail < header_size:
                        break
                    (
                        n_raw_bytes,
                        n_literals,
                        n_matches,
                        n_lit_payload,
                        n_lmd_payload,
                        _,
                        literal_state,
                        _,
                        l_state,
                        m_state,
                        d_state,
                        l_freq,
                        m_freq,
                        d_freq,
                        literal_freq,
                        _,
                    ) = _parse_v1_header(src, pos, src_len)
                    _validate_lzfse_header(
                        n_literals,
                        n_matches,
                        literal_state,
                        l_state,
                        m_state,
                        d_state,
                        l_freq,
                        m_freq,
                        d_freq,
                        literal_freq,
                    )
                    if (
                        max_length is not None
                        and n_raw_bytes > max_length - self._total_output
                    ):
                        raise LZFSEError("Decompressed output exceeds max_length")
                    total = header_size + n_lit_payload + n_lmd_payload
                    if avail < total:
                        self._pending_size = total
                        break
                    block_start = len(self._history)
                    remaining = (
                        None if max_length is None else max_length - self._total_output
                    )
                    pos = _decode_lzfse_block(
                        src,
                        pos,
                        src_len,
                        self._history,
                        is_v2=False,
                        max_dst_len=(
                            None
                            if remaining is None
                            else block_start + remaining + 1
                        ),
                    )
                    produced = len(self._history) - block_start
                    if remaining is not None and produced > remaining:
                        raise LZFSEError("Decompressed output exceeds max_length")
                    self._total_output += produced

                elif magic == _MAGIC_COMPRESSED_V2:
                    prefix_size = _V2_PREFIX_STRUCT.size
                    if avail < prefix_size:
                        break
                    _, _, _, _, v2 = _V2_PREFIX_STRUCT.unpack_from(src, pos)
                    header_size = v2 & 0xFFFFFFFF
                    if header_size < prefix_size:
                        raise LZFSEError("Invalid LZFSE v2 block header size")
                    if avail < header_size:
                        break
                    (
                        n_raw_bytes,
                        n_literals,
                        n_matches,
                        n_lit_payload,
                        n_lmd_payload,
                        _,
                        literal_state,
                        _,
                        l_state,
                        m_state,
                        d_state,
                        l_freq,
                        m_freq,
                        d_freq,
                        literal_freq,
                        _,
                    ) = _parse_v2_header(src, pos, src_len)
                    _validate_lzfse_header(
                        n_literals,
                        n_matches,
                        literal_state,
                        l_state,
                        m_state,
                        d_state,
                        l_freq,
                        m_freq,
                        d_freq,
                        literal_freq,
                    )
                    if (
                        max_length is not None
                        and n_raw_bytes > max_length - self._total_output
                    ):
                        raise LZFSEError("Decompressed output exceeds max_length")
                    total = header_size + n_lit_payload + n_lmd_payload
                    if avail < total:
                        self._pending_size = total
                        break
                    block_start = len(self._history)
                    remaining = (
                        None if max_length is None else max_length - self._total_output
                    )
                    pos = _decode_lzfse_block(
                        src,
                        pos,
                        src_len,
                        self._history,
                        is_v2=True,
                        max_dst_len=(
                            None
                            if remaining is None
                            else block_start + remaining + 1
                        ),
                    )
                    produced = len(self._history) - block_start
                    if remaining is not None and produced > remaining:
                        raise LZFSEError("Decompressed output exceeds max_length")
                    self._total_output += produced

                else:
                    raise LZFSEError(f"Unknown LZFSE block magic: 0x{magic:08x}")
        finally:
            src.release()

        new_out = bytes(self._history[start_len:])
        if self._finished:
            self._in_buf.clear()
            self._history.clear()
            self._pending_size = None
        else:
            if pos:
                del self._in_buf[:pos]
            if len(self._history) > _HISTORY_SIZE:
                del self._history[:-_HISTORY_SIZE]

        return new_out

    def finish(self) -> bytes:
        """Validate that the stream reached ``bvx$`` and return any trailing bytes."""
        if not self._finished:
            raise LZFSEError("Truncated LZFSE stream (missing end-of-stream marker)")
        return b""

    def __enter__(self) -> LZFSEDecompressor:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        """Validate stream completion on clean exit; never mask exceptions."""
        if exc_type is None and not self._finished:
            self.finish()


def compress_iter(
    chunks: Iterable[BufferLike],
    *,
    chunk_size: int = 262144,
) -> Iterator[bytes]:
    """Lazily compress an iterable of buffer-like chunks into an LZFSE stream."""
    compressor = LZFSECompressor(chunk_size=chunk_size)

    def _generate() -> Iterator[bytes]:
        for chunk in chunks:
            out = compressor.compress(chunk)
            if out:
                yield out
        tail = compressor.finish()
        if tail:
            yield tail

    return _generate()


def decompress_iter(
    chunks: Iterable[BufferLike],
    *,
    max_length: int | None = None,
) -> Iterator[bytes]:
    """Lazily decompress an iterable of LZFSE-encoded chunks."""
    decompressor = LZFSEDecompressor(max_length=max_length)

    def _generate() -> Iterator[bytes]:
        for chunk in chunks:
            out = decompressor.decompress(chunk)
            if out:
                yield out
        tail = decompressor.finish()
        if tail:
            yield tail

    return _generate()


def compress_stream(
    reader: BinaryIO,
    writer: BinaryIO,
    *,
    chunk_size: int = 1 << 20,
) -> None:
    """Compress bytes read from reader into writer as a single LZFSE stream."""
    _validate_chunk_size(chunk_size)
    compressor = LZFSECompressor(chunk_size=chunk_size)
    while True:
        chunk = reader.read(chunk_size)
        mv = as_byte_view(chunk)
        if len(mv) == 0:
            break
        out = compressor.compress(mv)
        if out:
            writer.write(out)
    tail = compressor.finish()
    if tail:
        writer.write(tail)


def decompress_stream(
    reader: BinaryIO,
    writer: BinaryIO,
    *,
    chunk_size: int = 1 << 20,
    max_length: int | None = None,
) -> None:
    """Decompress an LZFSE stream from reader into writer."""
    _validate_chunk_size(chunk_size)
    decompressor = LZFSEDecompressor(max_length=max_length)
    while True:
        chunk = reader.read(chunk_size)
        mv = as_byte_view(chunk)
        if len(mv) == 0:
            break
        out = decompressor.decompress(mv)
        if out:
            writer.write(out)
    tail = decompressor.finish()
    if tail:
        writer.write(tail)


def _open_output_file(
    path: str | os.PathLike[str],
    *,
    overwrite: bool,
) -> BinaryIO:
    """Open an output file while refusing to create or overwrite through symlinks."""
    p = os.fspath(path)
    if os.path.islink(p):
        raise OSError(errno.ELOOP, "Refusing to write through symlink", p)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    flags |= os.O_TRUNC if overwrite else os.O_EXCL
    fd = os.open(p, flags, 0o666)
    try:
        return os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise


def compress_file(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    chunk_size: int = 1 << 20,
) -> None:
    """Compress file at src to dst using LZFSE."""
    _validate_chunk_size(chunk_size)
    with open(src, "rb") as reader:
        with _open_output_file(dst, overwrite=True) as writer:
            compress_stream(reader, writer, chunk_size=chunk_size)


def decompress_file(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    chunk_size: int = 1 << 20,
    max_length: int | None = None,
) -> None:
    """Decompress LZFSE file at src to dst."""
    _validate_chunk_size(chunk_size)
    _validate_max_length(max_length)
    with open(src, "rb") as reader:
        with _open_output_file(dst, overwrite=True) as writer:
            decompress_stream(
                reader, writer, chunk_size=chunk_size, max_length=max_length
            )
