"""Block-level header inspection for LZFSE streams."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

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
from ._fse import BufferLike, LZFSEError, as_byte_view


@dataclass(frozen=True, slots=True)
class BlockInfo:
    """Metadata describing a single block in an LZFSE stream."""

    offset: int
    magic: bytes
    size: int
    raw_size: int | None


def _iter_blocks(src: memoryview) -> Iterator[BlockInfo]:
    src_len = len(src)
    pos = 0

    while True:
        if pos + 4 > src_len:
            raise LZFSEError("Truncated LZFSE stream (missing block magic)")

        magic_bytes = bytes(src[pos : pos + 4])
        magic = int.from_bytes(magic_bytes, "little")

        if magic == _MAGIC_ENDOFSTREAM:
            yield BlockInfo(offset=pos, magic=magic_bytes, size=4, raw_size=None)
            return

        if magic == _MAGIC_UNCOMPRESSED:
            if pos + 8 > src_len:
                raise LZFSEError("Truncated uncompressed block header")
            n_raw = int.from_bytes(src[pos + 4 : pos + 8], "little")
            size = 8 + n_raw
            if pos + size > src_len:
                raise LZFSEError("Truncated uncompressed block payload")
            yield BlockInfo(offset=pos, magic=magic_bytes, size=size, raw_size=n_raw)
            pos += size

        elif magic == _MAGIC_COMPRESSED_LZVN:
            if pos + 12 > src_len:
                raise LZFSEError("Truncated LZVN block header")
            n_raw = int.from_bytes(src[pos + 4 : pos + 8], "little")
            n_payload = int.from_bytes(src[pos + 8 : pos + 12], "little")
            size = 12 + n_payload
            if pos + size > src_len:
                raise LZFSEError("Truncated LZVN block payload")
            yield BlockInfo(offset=pos, magic=magic_bytes, size=size, raw_size=n_raw)
            pos += size

        elif magic == _MAGIC_COMPRESSED_V1:
            header_size = _V1_HEADER_STRUCT.size
            if pos + header_size > src_len:
                raise LZFSEError("Truncated LZFSE v1 block header")
            _, n_raw_bytes, _, _, _, n_lit_payload, n_lmd_payload = (
                _V1_PREFIX_STRUCT.unpack_from(src, pos)
            )
            size = header_size + n_lit_payload + n_lmd_payload
            if pos + size > src_len:
                raise LZFSEError("Truncated LZFSE v1 block payload")
            yield BlockInfo(
                offset=pos, magic=magic_bytes, size=size, raw_size=n_raw_bytes
            )
            pos += size

        elif magic == _MAGIC_COMPRESSED_V2:
            prefix_size = _V2_PREFIX_STRUCT.size
            if pos + prefix_size > src_len:
                raise LZFSEError("Truncated LZFSE v2 block header")
            _, n_raw_bytes, v0, v1, v2 = _V2_PREFIX_STRUCT.unpack_from(src, pos)
            header_size = v2 & 0xFFFFFFFF
            if header_size < prefix_size or pos + header_size > src_len:
                raise LZFSEError("Invalid or truncated LZFSE v2 block header")
            n_lit_payload = (v0 >> 20) & 0xFFFFF
            n_lmd_payload = (v1 >> 40) & 0xFFFFF
            size = header_size + n_lit_payload + n_lmd_payload
            if pos + size > src_len:
                raise LZFSEError("Truncated LZFSE v2 block payload")
            yield BlockInfo(
                offset=pos, magic=magic_bytes, size=size, raw_size=n_raw_bytes
            )
            pos += size

        else:
            raise LZFSEError(f"Unknown LZFSE block magic: 0x{magic:08x}")


def iter_blocks(data: BufferLike) -> Iterator[BlockInfo]:
    """Yield :class:`BlockInfo` metadata for each block in an LZFSE stream."""
    return _iter_blocks(as_byte_view(data))
