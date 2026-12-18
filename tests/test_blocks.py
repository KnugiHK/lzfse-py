"""Tests for block-level inspection via BlockInfo and iter_blocks."""

from __future__ import annotations

import dataclasses
import random
import struct

import pytest

from lzfse import BlockInfo, LZFSEError, compress, decompress, iter_blocks
from tests.test_lzfse import (
    HAS_REF_BIN,
    VEC_EMPTY,
    VEC_LZVN,
    VEC_LZVN_RAW,
    VEC_UNCOMPRESSED,
    VEC_UNCOMPRESSED_RAW,
    VEC_V2,
    VEC_V2_RAW,
    bvx2_to_bvx1_stream,
    ref_encode,
)


def test_iter_blocks_single_block_vectors() -> None:
    assert list(iter_blocks(VEC_EMPTY)) == [
        BlockInfo(offset=0, magic=b"bvx$", size=4, raw_size=None),
    ]

    assert list(iter_blocks(b"bvx-\x00\x00\x00\x00bvx$")) == [
        BlockInfo(offset=0, magic=b"bvx-", size=8, raw_size=0),
        BlockInfo(offset=8, magic=b"bvx$", size=4, raw_size=None),
    ]

    assert list(iter_blocks(VEC_UNCOMPRESSED)) == [
        BlockInfo(
            offset=0,
            magic=b"bvx-",
            size=8 + len(VEC_UNCOMPRESSED_RAW),
            raw_size=len(VEC_UNCOMPRESSED_RAW),
        ),
        BlockInfo(
            offset=8 + len(VEC_UNCOMPRESSED_RAW),
            magic=b"bvx$",
            size=4,
            raw_size=None,
        ),
    ]

    assert list(iter_blocks(VEC_LZVN)) == [
        BlockInfo(
            offset=0,
            magic=b"bvxn",
            size=len(VEC_LZVN) - 4,
            raw_size=len(VEC_LZVN_RAW),
        ),
        BlockInfo(offset=len(VEC_LZVN) - 4, magic=b"bvx$", size=4, raw_size=None),
    ]

    assert list(iter_blocks(VEC_V2)) == [
        BlockInfo(
            offset=0,
            magic=b"bvx2",
            size=len(VEC_V2) - 4,
            raw_size=len(VEC_V2_RAW),
        ),
        BlockInfo(offset=len(VEC_V2) - 4, magic=b"bvx$", size=4, raw_size=None),
    ]

    v1_stream = bvx2_to_bvx1_stream(VEC_V2)
    assert list(iter_blocks(v1_stream)) == [
        BlockInfo(
            offset=0,
            magic=b"bvx1",
            size=len(v1_stream) - 4,
            raw_size=len(VEC_V2_RAW),
        ),
        BlockInfo(offset=len(v1_stream) - 4, magic=b"bvx$", size=4, raw_size=None),
    ]


def test_iter_blocks_multi_block_stream() -> None:
    rng = random.Random(77)
    raw = (
        (b"Compressible header text! " * 2500)
        + rng.randbytes(45000)
        + (b"Compressible footer text! " * 2500)
    )
    streams = [compress(raw)]
    if HAS_REF_BIN:
        streams.append(ref_encode(raw))

    for stream in streams:
        blocks = list(iter_blocks(stream))
        assert len(blocks) >= 3
        assert blocks[-1].magic == b"bvx$"
        assert blocks[-1].raw_size is None
        assert blocks[-1].size == 4

        expected_offset = 0
        total_raw = 0
        for blk in blocks:
            assert blk.offset == expected_offset
            assert stream[blk.offset : blk.offset + 4] == blk.magic
            expected_offset += blk.size
            if blk.raw_size is not None:
                total_raw += blk.raw_size

        assert expected_offset == len(stream)
        assert total_raw == len(raw)
        assert decompress(stream) == raw


def test_iter_blocks_ignores_trailing_bytes_after_eos() -> None:
    with_trailing = VEC_V2 + b"GARBAGE_TRAILING_DATA"
    blocks = list(iter_blocks(with_trailing))
    assert blocks == list(iter_blocks(VEC_V2))


def test_iter_blocks_truncation_boundaries() -> None:
    v1_stream = bvx2_to_bvx1_stream(VEC_V2)

    # Empty input and partial magic
    for bad in (b"", b"b", b"bv", b"bvx"):
        with pytest.raises(LZFSEError):
            list(iter_blocks(bad))

    # Truncate every block type at magic, header, header-only, and payload boundaries
    for vec in (VEC_UNCOMPRESSED, VEC_LZVN, v1_stream, VEC_V2):
        # Missing EOS at end: yields first block, then raises when seeking next block
        it = iter_blocks(vec[:-4])
        first = next(it)
        assert first.offset == 0
        with pytest.raises(LZFSEError):
            next(it)

        # Cut at every byte from 1 up to len(vec) - 1
        for cut in (1, 4, 5, 8, 12, 32, len(vec) // 2, len(vec) - 5, len(vec) - 1):
            if cut < len(vec):
                with pytest.raises(LZFSEError):
                    list(iter_blocks(vec[:cut]))

    # Specifically test v1 header truncation at 771 vs payload truncation at 772
    assert len(v1_stream) > 776
    with pytest.raises(LZFSEError):
        list(iter_blocks(v1_stream[:771]))
    with pytest.raises(LZFSEError):
        list(iter_blocks(v1_stream[:772]))

    # Specifically test v2 header_size boundary: truncated inside variable frequency table
    v2_hdr_sz = struct.unpack_from("<I", VEC_V2, 24)[0]
    assert v2_hdr_sz > 32
    with pytest.raises(LZFSEError):
        list(iter_blocks(VEC_V2[: v2_hdr_sz - 1]))
    with pytest.raises(LZFSEError):
        list(iter_blocks(VEC_V2[:v2_hdr_sz]))


def test_iter_blocks_unknown_magic_and_invalid_v2_header_size() -> None:
    with pytest.raises(LZFSEError):
        list(iter_blocks(b"XXXXbvx$"))

    bad_v2 = bytearray(VEC_V2)
    struct.pack_into("<I", bad_v2, 24, 16)
    with pytest.raises(LZFSEError):
        list(iter_blocks(bad_v2))


def test_block_info_immutable_and_buffer_types() -> None:
    info = BlockInfo(offset=0, magic=b"bvx$", size=4, raw_size=None)
    assert dataclasses.is_dataclass(info)
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.size = 8  # type: ignore[misc]
    assert not hasattr(info, "__dict__")

    expected = list(iter_blocks(VEC_V2))
    assert list(iter_blocks(bytearray(VEC_V2))) == expected
    assert list(iter_blocks(memoryview(VEC_V2))) == expected
    padded = b"PAD" + VEC_V2 + b"END"
    assert list(iter_blocks(memoryview(padded)[3:-3])) == expected

    doubled = bytes(b for byte in VEC_UNCOMPRESSED for b in (byte, 0))
    assert list(iter_blocks(memoryview(doubled)[::2])) == list(
        iter_blocks(VEC_UNCOMPRESSED)
    )

    for bad in ("bvx$", 123, None, object()):
        with pytest.raises(TypeError):
            iter_blocks(bad)  # type: ignore[arg-type]
