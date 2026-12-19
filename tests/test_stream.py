"""Tests for streaming compressor/decompressor, iterators, and stream/file helpers."""

from __future__ import annotations

import io
import os
import random
import struct
from pathlib import Path

import pytest

from lzfse import (
    LZFSECompressor,
    LZFSEDecompressor,
    LZFSEError,
    compress,
    compress_file,
    compress_iter,
    compress_stream,
    decompress,
    decompress_file,
    decompress_iter,
    decompress_stream,
    iter_blocks,
)
from tests.test_lzfse import (
    HAS_REF_BIN,
    VEC_EMPTY,
    VEC_LZVN,
    VEC_UNCOMPRESSED,
    VEC_V2,
    bvx2_to_bvx1_stream,
    ref_decode,
    ref_encode,
)


def _iter_slices(data: bytes, sizes: tuple[int, ...]) -> list[bytes]:
    chunks: list[bytes] = []
    pos = 0
    idx = 0
    while pos < len(data):
        step = sizes[idx % len(sizes)]
        chunks.append(data[pos : pos + step])
        pos += step
        idx += 1
    return chunks


# ---------------------------------------------------------------------------
# LZFSECompressor
# ---------------------------------------------------------------------------


def test_compressor_empty_and_finish_semantics() -> None:
    comp = LZFSECompressor()
    assert comp.finish() == b"bvx$"
    assert comp.finish() == b""
    assert comp.finish() == b""

    with pytest.raises(ValueError):
        comp.compress(b"more data")

    comp_empty_feeds = LZFSECompressor()
    assert comp_empty_feeds.compress(b"") == b""
    assert comp_empty_feeds.compress(bytearray()) == b""
    assert comp_empty_feeds.finish() == b"bvx$"


@pytest.mark.parametrize("feed_sizes", [(1,), (3, 7, 13), (32, 772, 100), (8192,)])
def test_compressor_chunk_patterns_and_block_structure(
    feed_sizes: tuple[int, ...],
) -> None:
    raw = (b"Streaming LZFSE payload 0123456789! " * 600) + b"TAIL"
    comp = LZFSECompressor(chunk_size=4096)
    parts: list[bytes] = []

    for piece in _iter_slices(raw, feed_sizes):
        out = comp.compress(piece)
        if out:
            assert not out.endswith(b"bvx$")
            parts.append(out)

    # Buffered tail should remain bounded below chunk_size
    assert len(comp._buf) < 4096

    tail = comp.finish()
    assert tail.endswith(b"bvx$")
    parts.append(tail)

    stream = b"".join(parts)
    assert decompress(stream) == raw

    blocks = list(iter_blocks(stream))
    assert blocks[-1].magic == b"bvx$"
    assert all(blk.magic != b"bvx$" for blk in blocks[:-1])

    if HAS_REF_BIN:
        assert ref_decode(stream) == raw


def test_compressor_context_manager_and_validation() -> None:
    # Context manager calls finish() without error even if already finished
    with LZFSECompressor(chunk_size=64) as comp:
        out = comp.compress(b"hello " * 30)
        tail = comp.finish()
    assert decompress(out + tail) == b"hello " * 30

    # Context manager calls finish() automatically if not called manually
    comp_auto = LZFSECompressor(chunk_size=64)
    with comp_auto as c:
        c.compress(b"auto finish data")
    assert comp_auto._finished is True
    with pytest.raises(ValueError):
        comp_auto.compress(b"after exit")

    # Invalid chunk_size
    for bad_size in (0, -1, -4096):
        with pytest.raises(ValueError):
            LZFSECompressor(chunk_size=bad_size)
    for bad_type in (True, False, 1.5, "64", None):
        with pytest.raises(TypeError):
            LZFSECompressor(chunk_size=bad_type)  # type: ignore[arg-type]

    # Buffer types and invalid data types
    c_buf = LZFSECompressor(chunk_size=32)
    sample = b"BufferInput-" * 10
    p1 = c_buf.compress(bytearray(sample[:40]))
    p2 = c_buf.compress(memoryview(sample)[40:])
    p3 = c_buf.finish()
    assert decompress(p1 + p2 + p3) == sample

    c_invalid = LZFSECompressor()
    for bad_data in ("text", 123, None, [1, 2]):
        with pytest.raises(TypeError):
            c_invalid.compress(bad_data)  # type: ignore[arg-type]


def test_compressor_small_chunk_and_multi_mb_bounded_buffering() -> None:
    # Small chunk_size = 64
    small_raw = b"SmallChunkPattern-" * 40
    comp_small = LZFSECompressor(chunk_size=64)
    chunks_small = [comp_small.compress(small_raw[i : i + 17]) for i in range(0, len(small_raw), 17)]
    assert len(comp_small._buf) < 64
    chunks_small.append(comp_small.finish())
    assert decompress(b"".join(chunks_small)) == small_raw

    # Multi-MB input (> 2 MiB) verifying bounded buffer and roundtrip
    unit = b"MultiMBStreamRecord-0123456789ABCDEF-payload!\n"
    raw_2mb = (unit * ((2 * 1024 * 1024) // len(unit) + 1))[: 2 * 1024 * 1024]
    comp = LZFSECompressor(chunk_size=262144)
    out_parts: list[bytes] = []
    for offset in range(0, len(raw_2mb), 100000):
        piece = raw_2mb[offset : offset + 100000]
        out = comp.compress(piece)
        assert len(comp._buf) < 262144
        if out:
            out_parts.append(out)
    out_parts.append(comp.finish())
    compressed = b"".join(out_parts)
    assert len(compressed) < len(raw_2mb)
    assert decompress(compressed) == raw_2mb


# ---------------------------------------------------------------------------
# LZFSEDecompressor
# ---------------------------------------------------------------------------


def test_decompressor_byte_by_byte_and_arbitrary_slices() -> None:
    v1_stream = bvx2_to_bvx1_stream(VEC_V2)
    rng = random.Random(55)
    multi_raw = (
        (b"Alpha block header text! " * 2500)
        + rng.randbytes(45000)
        + (b"Omega block footer text! " * 2500)
    )
    multi_stream = compress(multi_raw)

    vectors = [
        (VEC_EMPTY, b""),
        (VEC_UNCOMPRESSED, decompress(VEC_UNCOMPRESSED)),
        (VEC_LZVN, decompress(VEC_LZVN)),
        (v1_stream, decompress(v1_stream)),
        (VEC_V2, decompress(VEC_V2)),
        (multi_stream, multi_raw),
    ]

    for encoded, expected in vectors:
        # 1 byte at a time
        dec1 = LZFSEDecompressor()
        out1 = bytearray()
        for i in range(len(encoded)):
            assert not dec1.finished
            out1.extend(dec1.decompress(encoded[i : i + 1]))
        assert dec1.finished
        assert dec1.finish() == b""
        assert bytes(out1) == expected

        # Arbitrary slices
        dec2 = LZFSEDecompressor()
        out2 = bytearray()
        for piece in _iter_slices(encoded, (1, 2, 3, 5, 11, 29, 100, 773)):
            out2.extend(dec2.decompress(piece))
        assert dec2.finished
        assert dec2.finish() == b""
        assert bytes(out2) == expected


def test_decompressor_cross_block_lzvn_and_lzfse_with_history_trimming() -> None:
    # 1. Cross-block LZVN referencing an earlier bvx- block
    block1_raw = b"A" * 290 + b"0123456789"
    block1 = b"bvx-" + struct.pack("<I", len(block1_raw)) + block1_raw
    lzvn = bytearray()
    lzvn += bytes([0x57, 44, 1]) + b"Z"  # D = 300 -> references block1_raw[0:5]
    lzvn += bytes([0x06]) + b"\x00" * 7
    block2 = b"bvxn" + struct.pack("<II", 6, len(lzvn)) + bytes(lzvn)
    lzvn_cross = block1 + block2 + b"bvx$"

    dec = LZFSEDecompressor()
    out = bytearray()
    for piece in _iter_slices(lzvn_cross, (5, 7, 3, 19)):
        out.extend(dec.decompress(piece))
    assert dec.finish() == b""
    assert bytes(out) == block1_raw + b"ZAAAAA"

    # 2. Multi-block LZFSE > 512 KiB exercising history trimming (<= 262139 bytes)
    pattern = b"CrossBlockHistory-" * 2000  # 36,000 bytes
    rng = random.Random(101)
    # Mix compressible and incompressible segments > 600 KiB total
    long_raw = b"".join(
        [
            pattern * 6,
            rng.randbytes(45000),
            pattern * 6,
            rng.randbytes(45000),
            pattern * 6,
        ]
    )
    long_stream = compress(long_raw)
    assert len(list(iter_blocks(long_stream))) >= 4

    dec_long = LZFSEDecompressor()
    decoded_parts: list[bytes] = []
    max_hist_seen = 0
    for piece in _iter_slices(long_stream, (1024, 4096, 513)):
        decoded_parts.append(dec_long.decompress(piece))
        max_hist_seen = max(max_hist_seen, len(dec_long._history))
    assert dec_long.finish() == b""
    assert max_hist_seen <= 262139
    assert b"".join(decoded_parts) == long_raw


@pytest.mark.skipif(not HAS_REF_BIN, reason="Reference C binary not available")
def test_decompressor_reference_c_multi_block() -> None:
    rng = random.Random(303)
    raw = (
        (b"RefHeader-" * 5000)
        + rng.randbytes(45000)
        + (b"RefMiddle-" * 5000)
        + rng.randbytes(45000)
        + (b"RefFooter-" * 5000)
    )
    encoded = ref_encode(raw)
    dec = LZFSEDecompressor()
    out = bytearray()
    for piece in _iter_slices(encoded, (7, 64, 512, 4096)):
        out.extend(dec.decompress(piece))
    assert dec.finish() == b""
    assert bytes(out) == raw


def test_decompressor_errors_trailing_and_context_manager() -> None:
    # Truncated / missing EOS does not raise during decompress(), raises in finish()
    for vec in (VEC_UNCOMPRESSED, VEC_LZVN, VEC_V2):
        for cut in (1, 3, 4, 8, 12, len(vec) - 4, len(vec) - 1):
            dec = LZFSEDecompressor()
            dec.decompress(vec[:cut])
            assert not dec.finished
            with pytest.raises(LZFSEError):
                dec.finish()

    # Empty feed never finished -> finish() raises LZFSEError
    with pytest.raises(LZFSEError):
        LZFSEDecompressor().finish()

    # Invalid magic raises immediately
    dec_bad_magic = LZFSEDecompressor()
    with pytest.raises(LZFSEError):
        dec_bad_magic.decompress(b"XXXX")

    # Corrupt v2 header_size < 32 raises immediately once prefix arrives
    bad_v2 = bytearray(VEC_V2)
    struct.pack_into("<I", bad_v2, 24, 16)
    dec_bad_hdr = LZFSEDecompressor()
    assert dec_bad_hdr.decompress(bad_v2[:20]) == b""
    with pytest.raises(LZFSEError):
        dec_bad_hdr.decompress(bad_v2[20:32])

    # Trailing bytes after bvx$ ignored; repeated decompress/finish return b""
    dec_trail = LZFSEDecompressor()
    out = dec_trail.decompress(VEC_UNCOMPRESSED + b"IGNORED_TRAILING")
    assert out == decompress(VEC_UNCOMPRESSED)
    assert dec_trail.finished
    assert dec_trail.decompress(b"MORE_IGNORED") == b""
    assert dec_trail.finish() == b""
    assert dec_trail.finish() == b""

    # TypeError for invalid inputs even after finished
    for bad in ("bvx$", 123, None, object()):
        with pytest.raises(TypeError):
            LZFSEDecompressor().decompress(bad)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            dec_trail.decompress(bad)  # type: ignore[arg-type]

    # Context manager: successful exit on complete stream
    with LZFSEDecompressor() as dec_ctx_ok:
        ctx_out = dec_ctx_ok.decompress(VEC_V2)
        assert dec_ctx_ok.finished
    assert ctx_out == decompress(VEC_V2)

    # Context manager: clean exit on incomplete stream raises LZFSEError
    with pytest.raises(LZFSEError):
        with LZFSEDecompressor() as dec_ctx:
            dec_ctx.decompress(VEC_V2[:-4])

    # Context manager: never masks body exception
    class CustomError(RuntimeError):
        pass

    with pytest.raises(CustomError):
        with LZFSEDecompressor() as dec_ctx:
            dec_ctx.decompress(VEC_V2[:-4])
            raise CustomError("boom")


# ---------------------------------------------------------------------------
# Iterators
# ---------------------------------------------------------------------------


def test_compress_and_decompress_iter() -> None:
    assert list(compress_iter([])) == [b"bvx$"]
    with pytest.raises(LZFSEError):
        list(decompress_iter([]))

    raw = (b"IteratorPayload-12345-" * 500) + b"END"
    chunks = _iter_slices(raw, (13, 97, 500, 1024))
    compressed_chunks = list(compress_iter(chunks, chunk_size=2048))
    assert all(len(c) > 0 for c in compressed_chunks)
    stream = b"".join(compressed_chunks)
    assert decompress(stream) == raw

    decompressed_chunks = list(decompress_iter(_iter_slices(stream, (1, 17, 128))))
    assert all(len(c) > 0 for c in decompressed_chunks)
    assert b"".join(decompressed_chunks) == raw

    # Invalid chunk element raises TypeError during iteration
    with pytest.raises(TypeError):
        list(compress_iter([b"ok", "bad"]))  # type: ignore[list-item]
    with pytest.raises(TypeError):
        list(decompress_iter([VEC_V2[:-4], 123]))  # type: ignore[list-item]

    # Incomplete stream raises LZFSEError at end of decompress_iter
    with pytest.raises(LZFSEError):
        list(decompress_iter([VEC_V2[:-4]]))


def test_decompress_iter_yields_incrementally() -> None:
    # Build a multi-block stream and verify output is yielded before all input chunks are consumed
    stream = compress(b"ChunkOne-" * 1000)[:-4] + compress(b"ChunkTwo-" * 1000)
    consumed = 0

    def lazy_source() -> object:
        nonlocal consumed
        for slice_size_offset in range(0, len(stream), 32):
            consumed += 1
            yield stream[slice_size_offset : slice_size_offset + 32]

    total_chunks = (len(stream) + 31) // 32
    it = decompress_iter(lazy_source())  # type: ignore[arg-type]
    first_out = next(it)
    assert len(first_out) > 0
    assert consumed < total_chunks
    rest = b"".join(it)
    assert consumed == total_chunks
    assert decompress(stream) == first_out + rest


# ---------------------------------------------------------------------------
# Stream and file helpers
# ---------------------------------------------------------------------------


class _TrackCloseBytesIO(io.BytesIO):
    def __init__(self, initial_bytes: bytes = b"") -> None:
        super().__init__(initial_bytes)
        self.was_closed = False

    def close(self) -> None:
        self.was_closed = True
        super().close()


def test_compress_and_decompress_stream() -> None:
    for raw in (b"", b"short", b"StreamHelperData-" * 1500):
        src = _TrackCloseBytesIO(raw)
        dst_comp = _TrackCloseBytesIO()
        compress_stream(src, dst_comp, chunk_size=1024)
        assert not src.was_closed
        assert not dst_comp.was_closed

        compressed = dst_comp.getvalue()
        assert decompress(compressed) == raw

        comp_reader = _TrackCloseBytesIO(compressed)
        decomp_writer = _TrackCloseBytesIO()
        decompress_stream(comp_reader, decomp_writer, chunk_size=256)
        assert not comp_reader.was_closed
        assert not decomp_writer.was_closed
        assert decomp_writer.getvalue() == raw

    # Missing EOS raises LZFSEError
    with pytest.raises(LZFSEError):
        decompress_stream(io.BytesIO(VEC_V2[:-4]), io.BytesIO())

    # Invalid chunk_size
    for bad in (0, -1):
        with pytest.raises(ValueError):
            compress_stream(io.BytesIO(), io.BytesIO(), chunk_size=bad)
        with pytest.raises(ValueError):
            decompress_stream(io.BytesIO(), io.BytesIO(), chunk_size=bad)
    for bad_t in (True, False, "10"):
        with pytest.raises(TypeError):
            compress_stream(io.BytesIO(), io.BytesIO(), chunk_size=bad_t)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            decompress_stream(io.BytesIO(), io.BytesIO(), chunk_size=bad_t)  # type: ignore[arg-type]

    # Non-buffer falsy reads must raise TypeError rather than being treated as EOF
    class _ChunkReader:
        def __init__(self, items: list[object]) -> None:
            self._items = iter(items)

        def read(self, _size: int = -1) -> object:
            return next(self._items, b"")

    for bad_eof in (None, "", [], 0):
        with pytest.raises(TypeError):
            compress_stream(_ChunkReader([bad_eof]), io.BytesIO())  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            decompress_stream(_ChunkReader([VEC_UNCOMPRESSED[:-4], bad_eof]), io.BytesIO())  # type: ignore[arg-type]

    # Empty buffer-like EOF values (bytearray / memoryview) terminate cleanly
    for eof_buf in (bytearray(), memoryview(b"")):
        comp_out = io.BytesIO()
        compress_stream(_ChunkReader([b"ok", eof_buf]), comp_out)  # type: ignore[arg-type]
        assert decompress(comp_out.getvalue()) == b"ok"

        decomp_out = io.BytesIO()
        decompress_stream(_ChunkReader([VEC_UNCOMPRESSED, eof_buf]), decomp_out)  # type: ignore[arg-type]
        assert decomp_out.getvalue() == decompress(VEC_UNCOMPRESSED)


class _CustomPath:
    def __init__(self, path: Path) -> None:
        self._path = path

    def __fspath__(self) -> str:
        return os.fspath(self._path)


def test_compress_and_decompress_file(tmp_path: Path) -> None:
    raw = b"FileHelperPayload-" * 2000
    src_file = tmp_path / "input.bin"
    comp_file = tmp_path / "output.lzfse"
    restored_file = tmp_path / "restored.bin"
    src_file.write_bytes(raw)

    # Path objects
    compress_file(src_file, comp_file, chunk_size=4096)
    assert decompress(comp_file.read_bytes()) == raw
    decompress_file(comp_file, restored_file, chunk_size=512)
    assert restored_file.read_bytes() == raw

    # str and custom os.PathLike + overwrite allowed
    comp_file.write_bytes(b"old")
    compress_file(str(src_file), _CustomPath(comp_file))
    restored_file.write_bytes(b"old")
    decompress_file(_CustomPath(comp_file), str(restored_file))
    assert restored_file.read_bytes() == raw

    # Invalid chunk_size does not create dst
    never_created = tmp_path / "never.bin"
    with pytest.raises(ValueError):
        compress_file(src_file, never_created, chunk_size=0)
    assert not never_created.exists()

    # Missing source file propagates FileNotFoundError
    with pytest.raises(FileNotFoundError):
        decompress_file(tmp_path / "missing.lzfse", never_created)

    # Missing source file must not truncate an existing destination file
    existing_dst = tmp_path / "existing.bin"
    existing_dst.write_bytes(b"preserve-me")
    with pytest.raises(FileNotFoundError):
        compress_file(tmp_path / "missing.bin", existing_dst)
    assert existing_dst.read_bytes() == b"preserve-me"
    with pytest.raises(FileNotFoundError):
        decompress_file(tmp_path / "missing.lzfse", existing_dst)
    assert existing_dst.read_bytes() == b"preserve-me"

    # Live and dangling symlinks at dst must be refused with ELOOP
    import errno

    sym_live = tmp_path / "dst_live"
    sym_live.symlink_to(existing_dst)
    with pytest.raises(OSError) as exc_c_live:
        compress_file(src_file, sym_live)
    assert exc_c_live.value.errno == errno.ELOOP
    assert existing_dst.read_bytes() == b"preserve-me"
    with pytest.raises(OSError) as exc_d_live:
        decompress_file(comp_file, sym_live)
    assert exc_d_live.value.errno == errno.ELOOP
    assert existing_dst.read_bytes() == b"preserve-me"

    missing_target = tmp_path / "dangling_target"
    sym_dangling = tmp_path / "dst_dangling"
    sym_dangling.symlink_to(missing_target)
    with pytest.raises(OSError) as exc_c_dang:
        compress_file(src_file, sym_dangling)
    assert exc_c_dang.value.errno == errno.ELOOP
    assert not missing_target.exists()
    with pytest.raises(OSError) as exc_d_dang:
        decompress_file(comp_file, sym_dangling)
    assert exc_d_dang.value.errno == errno.ELOOP
    assert not missing_target.exists()


def test_streaming_max_length_validation_and_bounds(tmp_path: Path) -> None:
    # Validation errors on LZFSEDecompressor, decompress_iter (eager), decompress_stream, decompress_file
    for bad_type in (True, False, 1.5, "10"):
        with pytest.raises(TypeError):
            LZFSEDecompressor(max_length=bad_type)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            decompress_iter([], max_length=bad_type)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            decompress_stream(io.BytesIO(), io.BytesIO(), max_length=bad_type)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            decompress_file(tmp_path / "in.lzfse", tmp_path / "out.bin", max_length=bad_type)  # type: ignore[arg-type]

    for bad_val in (-1, -100):
        with pytest.raises(ValueError):
            LZFSEDecompressor(max_length=bad_val)
        with pytest.raises(ValueError):
            decompress_iter([], max_length=bad_val)
        with pytest.raises(ValueError):
            decompress_stream(io.BytesIO(), io.BytesIO(), max_length=bad_val)
        never_dst = tmp_path / "never_created.bin"
        with pytest.raises(ValueError):
            decompress_file(tmp_path / "in.lzfse", never_dst, max_length=bad_val)
        assert not never_dst.exists()

    # max_length=0 allows empty stream and rejects non-empty output
    dec_empty = LZFSEDecompressor(max_length=0)
    assert dec_empty.decompress(VEC_EMPTY) == b""
    assert dec_empty.finish() == b""

    # Exact fit and off-by-one across all block types (bvx-, bvxn, bvx1, bvx2)
    v1_stream = bvx2_to_bvx1_stream(VEC_V2)
    vectors = [
        (VEC_UNCOMPRESSED, decompress(VEC_UNCOMPRESSED)),
        (VEC_LZVN, decompress(VEC_LZVN)),
        (v1_stream, decompress(v1_stream)),
        (VEC_V2, decompress(VEC_V2)),
    ]
    for encoded, expected in vectors:
        dec_ok = LZFSEDecompressor(max_length=len(expected))
        out = b"".join(dec_ok.decompress(piece) for piece in _iter_slices(encoded, (3, 17, 128)))
        assert dec_ok.finish() == b""
        assert out == expected

        dec_over = LZFSEDecompressor(max_length=len(expected) - 1)
        with pytest.raises(LZFSEError, match="exceeds max_length"):
            for piece in _iter_slices(encoded, (3, 17, 128)):
                dec_over.decompress(piece)

        dec_zero = LZFSEDecompressor(max_length=0)
        with pytest.raises(LZFSEError, match="exceeds max_length"):
            dec_zero.decompress(encoded)

    # Multi-block cumulative enforcement: remaining hits 0 then next non-empty block arrives
    b1 = b"bvx-" + struct.pack("<I", 4) + b"abcd"
    b2 = b"bvx-" + struct.pack("<I", 1) + b"e"
    dec_cum = LZFSEDecompressor(max_length=4)
    assert dec_cum.decompress(b1) == b"abcd"
    with pytest.raises(LZFSEError, match="exceeds max_length"):
        dec_cum.decompress(b2)

    # Lying header n_raw_bytes smaller than actual decoded LMD output stops early and raises
    mutated_v2 = bytearray(VEC_V2)
    struct.pack_into("<I", mutated_v2, 4, 0)
    dec_lie_zero = LZFSEDecompressor(max_length=0)
    with pytest.raises(LZFSEError, match="exceeds max_length"):
        dec_lie_zero.decompress(mutated_v2)

    struct.pack_into("<I", mutated_v2, 4, 8)
    dec_lie_small = LZFSEDecompressor(max_length=16)
    with pytest.raises(LZFSEError, match="exceeds max_length"):
        dec_lie_small.decompress(mutated_v2)


def test_streaming_max_length_amplifying_stream_stops_early(tmp_path: Path) -> None:
    import tracemalloc

    # ~100 KB LZVN payload expanding to ~13.55 MB (4 + 50,000 * 271 bytes)
    lzvn_payload = b"\xe1A\x00\x01" + (b"\xf0\xff" * 50000) + b"\x06\x00\x00\x00\x00\x00\x00\x00"
    raw_len = 4 + 50000 * 271
    assert raw_len > 13_000_000
    assert 95_000 < len(lzvn_payload) < 105_000

    bomb_stream = b"bvxn" + struct.pack("<II", raw_len, len(lzvn_payload)) + lzvn_payload + b"bvx$"
    limit = 4096

    # Also test a lying n_raw_bytes header (rejected by decode_lzvn bounds check without expanding)
    lying_bomb = b"bvxn" + struct.pack("<II", 1, len(lzvn_payload)) + lzvn_payload + b"bvx$"

    tracemalloc.start()
    try:
        dec = LZFSEDecompressor(max_length=limit)
        with pytest.raises(LZFSEError, match="exceeds max_length"):
            dec.decompress(bomb_stream)

        with pytest.raises(LZFSEError, match="exceeds max_length"):
            list(decompress_iter(_iter_slices(bomb_stream, (1024, 4096)), max_length=limit))

        out_buf = io.BytesIO()
        with pytest.raises(LZFSEError, match="exceeds max_length"):
            decompress_stream(io.BytesIO(bomb_stream), out_buf, chunk_size=2048, max_length=limit)
        assert len(out_buf.getvalue()) <= limit

        src_file = tmp_path / "bomb.lzfse"
        dst_file = tmp_path / "bomb.out"
        src_file.write_bytes(bomb_stream)
        with pytest.raises(LZFSEError, match="exceeds max_length"):
            decompress_file(src_file, dst_file, chunk_size=2048, max_length=limit)
        assert dst_file.stat().st_size <= limit

        # Lying n_raw_bytes must also abort early without materializing ~13.5 MB
        dec_lie = LZFSEDecompressor(max_length=limit)
        with pytest.raises(LZFSEError):
            dec_lie.decompress(lying_bomb)

        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 4 * 1024 * 1024


def test_streaming_per_block_emission_bounds_memory_on_102mb_bomb() -> None:
    import tracemalloc

    # Compact ~102 MiB bvx2 stream (408 x 256 KiB blocks)
    single_block = compress(b"\x00" * 262_144)[:-4]
    bomb = single_block * 408 + b"bvx$"
    expected_total = 408 * 262_144
    assert expected_total == 106_954_752
    assert len(bomb) < 200_000

    class _CountingSink:
        def __init__(self) -> None:
            self.total = 0

        def write(self, data: bytes) -> int:
            self.total += len(data)
            return len(data)

    # 1. decompress_stream with max_length=None stays bounded well under 8 MiB
    sink = _CountingSink()
    tracemalloc.start()
    try:
        decompress_stream(io.BytesIO(bomb), sink)  # type: ignore[arg-type]
        _, stream_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert sink.total == expected_total
    assert stream_peak < 8 * 1024 * 1024

    # 2. decompress_iter fed as a single chunk yields 408 individual blocks in O(block) memory
    block_count = 0
    iter_total = 0
    tracemalloc.start()
    try:
        for chunk in decompress_iter([bomb]):
            block_count += 1
            iter_total += len(chunk)
        _, iter_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert block_count == 408
    assert iter_total == expected_total
    assert iter_peak < 8 * 1024 * 1024
