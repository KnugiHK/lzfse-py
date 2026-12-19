"""Tests for pure-Python lzfse compress and decompress."""

from __future__ import annotations

import os
import random
import re
import struct
import subprocess
import time
from pathlib import Path

import pytest

import lzfse
from lzfse import LZFSEError, compress, decompress
from lzfse._decode import _D_BASE_VALUE, _D_EXTRA_BITS, _V1_HEADER_STRUCT, _parse_v2_header
from lzfse._encode import _d_sym_from_value
from lzfse._fse import (
    FSEInStream,
    FSEOutStream,
    init_decoder_table,
    init_encoder_table,
    normalize_freq,
)
from lzfse._lzvn import (
    _OPC_EOS,
    _OPC_LRG_D,
    _OPC_LRG_L,
    _OPC_LRG_M,
    _OPC_MED_D,
    _OPC_NOP,
    _OPC_PRE_D,
    _OPC_SML_D,
    _OPC_SML_L,
    _OPC_SML_M,
    _OPC_TABLE,
    _OPC_UDEF,
)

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


REF_DIR = _find_ref_dir()
REF_BIN = REF_DIR / "build" / "bin" / "lzfse"
REF_LZVN_C = REF_DIR / "src" / "lzvn_decode_base.c"

HAS_REF_BIN = REF_BIN.is_file() and os.access(REF_BIN, os.X_OK)
HAS_REF_SRC = REF_LZVN_C.is_file()

# Embedded compressed vectors produced by the reference Apple LZFSE encoder
VEC_EMPTY = b"bvx$"
VEC_UNCOMPRESSED_RAW = b"Hello, LZFSE!"
VEC_UNCOMPRESSED = b"bvx-\r\x00\x00\x00Hello, LZFSE!bvx$"
VEC_LZVN_RAW = b"ABCD1234" * 20
VEC_LZVN = b"bvxn\xa0\x00\x00\x00\x19\x00\x00\x00\xe8ABCD12348\x08\xf0{\xe3234\x06\x00\x00\x00\x00\x00\x00\x00bvx$"
VEC_V2_RAW = b"The quick brown fox jumps over the lazy dog. " * 200
VEC_V2 = bytes.fromhex(
    "62767832282300003400d0010005006005f9a7991e110020a10000003cbc400f"
    "ef00005c0100c0155700000000f01bbc20bf010000c06f000000000000000000"
    "0000000000000000000000c0fb020000c03f000000000000000000c0310000c0"
    "f1f1f13ff0231cff03ffc0f1f1f1f1f1f12b717cfc0f1c1fff03c7c7c7ffc031"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "000040e7a3e2518c33a894dc7827fd925ae67b6e8bed8dff75aeea40c1090000"
    "000000000000c00bff7fff1ffe1f0762767824"
)


def ref_encode(data: bytes) -> bytes:
    proc = subprocess.run(
        [str(REF_BIN), "-encode"],
        input=data,
        capture_output=True,
        check=True,
    )
    return proc.stdout


def ref_decode(data: bytes) -> bytes:
    proc = subprocess.run(
        [str(REF_BIN), "-decode"],
        input=data,
        capture_output=True,
        check=True,
    )
    return proc.stdout


def bvx2_to_bvx1_stream(v2_stream: bytes) -> bytes:
    """Convert a single-block bvx2 + bvx$ stream into a bvx1 + bvx$ stream."""
    assert v2_stream.startswith(b"bvx2")
    (
        n_raw_bytes,
        n_literals,
        n_matches,
        n_literal_payload_bytes,
        n_lmd_payload_bytes,
        literal_bits,
        literal_state,
        lmd_bits,
        l_state,
        m_state,
        d_state,
        l_freq,
        m_freq,
        d_freq,
        literal_freq,
        header_size,
    ) = _parse_v2_header(v2_stream, 0, len(v2_stream))

    v1_header = _V1_HEADER_STRUCT.pack(
        0x31787662,  # bvx1
        n_raw_bytes,
        n_literal_payload_bytes + n_lmd_payload_bytes,
        n_literals,
        n_matches,
        n_literal_payload_bytes,
        n_lmd_payload_bytes,
        literal_bits,
        *literal_state,
        lmd_bits,
        l_state,
        m_state,
        d_state,
        *l_freq,
        *m_freq,
        *d_freq,
        *literal_freq,
    )
    assert len(v1_header) == 772
    return v1_header + v2_stream[header_size:]


def extract_block_magics(stream: bytes) -> list[bytes]:
    """Walk an LZFSE stream and return the 4-byte magic of each block."""
    magics: list[bytes] = []
    pos = 0
    while pos < len(stream):
        magic = stream[pos : pos + 4]
        magics.append(magic)
        if magic == b"bvx$":
            break
        if magic == b"bvx-":
            n_raw = struct.unpack_from("<I", stream, pos + 4)[0]
            pos += 8 + n_raw
        elif magic == b"bvxn":
            n_payload = struct.unpack_from("<I", stream, pos + 8)[0]
            pos += 12 + n_payload
        elif magic == b"bvx1":
            n_lit, n_lmd = struct.unpack_from("<II", stream, pos + 20)
            pos += 772 + n_lit + n_lmd
        elif magic == b"bvx2":
            _, _, v0, v1, v2 = struct.unpack_from("<IIQQQ", stream, pos)
            n_lit = (v0 >> 20) & 0xFFFFF
            n_lmd = (v1 >> 40) & 0xFFFFF
            hdr_sz = v2 & 0xFFFFFFFF
            pos += hdr_sz + n_lit + n_lmd
        else:
            raise AssertionError(f"Unexpected magic {magic!r} at {pos}")
    return magics


def test_standalone_vectors() -> None:
    assert decompress(VEC_EMPTY) == b""
    assert decompress(b"bvx-\x00\x00\x00\x00bvx$") == b""
    assert decompress(VEC_UNCOMPRESSED) == VEC_UNCOMPRESSED_RAW
    assert decompress(VEC_LZVN) == VEC_LZVN_RAW
    assert decompress(VEC_V2) == VEC_V2_RAW


def test_standalone_bvx1_vector() -> None:
    v1_stream = bvx2_to_bvx1_stream(VEC_V2)
    assert v1_stream.startswith(b"bvx1")
    assert decompress(v1_stream) == VEC_V2_RAW
    if HAS_REF_BIN:
        assert ref_decode(v1_stream) == VEC_V2_RAW


def test_public_exports() -> None:
    import typing

    expected_all = [
        "BlockInfo",
        "LZFSECompressor",
        "LZFSEDecompressor",
        "LZFSEError",
        "compress",
        "compress_file",
        "compress_iter",
        "compress_stream",
        "decompress",
        "decompress_file",
        "decompress_iter",
        "decompress_stream",
        "iter_blocks",
        "lzvn_compress",
        "lzvn_decompress",
    ]
    assert lzfse.__all__ == expected_all
    for name in expected_all:
        assert hasattr(lzfse, name)
    assert issubclass(LZFSEError, ValueError)

    # Verify type annotations resolve cleanly under Python 3.11+
    for name in expected_all:
        obj = getattr(lzfse, name)
        if callable(obj) and not isinstance(obj, type):
            typing.get_type_hints(obj)
        elif isinstance(obj, type) and name != "LZFSEError":
            if hasattr(obj, "__annotations__"):
                typing.get_type_hints(obj)
            for attr_name in ("compress", "decompress", "finish"):
                method = getattr(obj, attr_name, None)
                if method is not None:
                    typing.get_type_hints(method)


def test_input_buffer_types() -> None:
    assert decompress(bytearray(VEC_V2)) == VEC_V2_RAW
    mv = memoryview(VEC_V2)
    assert decompress(mv) == VEC_V2_RAW

    padded = b"PADDING!" + VEC_V2 + b"!TAIL"
    sliced = memoryview(padded)[8:-5]
    assert decompress(sliced) == VEC_V2_RAW

    # Non-byte-format memoryview (e.g. uint16 view)
    u16 = memoryview(VEC_UNCOMPRESSED).cast("H") if len(VEC_UNCOMPRESSED) % 2 == 0 else None
    if u16 is not None:
        assert decompress(u16) == VEC_UNCOMPRESSED_RAW

    # Strided non-contiguous memoryview
    doubled = bytes(b for byte in VEC_UNCOMPRESSED for b in (byte, 0))
    strided = memoryview(doubled)[::2]
    assert not strided.c_contiguous
    assert decompress(strided) == VEC_UNCOMPRESSED_RAW

    for bad in ("bvx$", 123, None, object()):
        with pytest.raises(TypeError):
            decompress(bad)  # type: ignore[arg-type]


@pytest.mark.skipif(not HAS_REF_SRC, reason="Reference C source not available")
def test_lzvn_opcode_table_matches_c() -> None:
    text = REF_LZVN_C.read_text(encoding="utf-8")
    m = re.search(r"opc_tbl\[256\]\s*=\s*\{(.*?)\};", text, re.DOTALL)
    assert m is not None
    labels = re.findall(r"&&([a-z_]+)", m.group(1))
    assert len(labels) == 256
    label_map = {
        "sml_d": _OPC_SML_D,
        "med_d": _OPC_MED_D,
        "lrg_d": _OPC_LRG_D,
        "pre_d": _OPC_PRE_D,
        "sml_m": _OPC_SML_M,
        "lrg_m": _OPC_LRG_M,
        "sml_l": _OPC_SML_L,
        "lrg_l": _OPC_LRG_L,
        "nop": _OPC_NOP,
        "eos": _OPC_EOS,
        "udef": _OPC_UDEF,
    }
    for opc, lbl in enumerate(labels):
        assert _OPC_TABLE[opc] == label_map[lbl], f"Mismatch at opcode 0x{opc:02x}"


@pytest.mark.skipif(not HAS_REF_BIN, reason="Reference C binary not available")
def test_reference_roundtrips_all_block_types() -> None:
    rng = random.Random(42)
    observed_magics: set[bytes] = set()

    cases: list[bytes] = [
        # Tiny inputs -> bvx-
        b"A",
        b"AB",
        b"1234567",
        b"0123456789abcde",
        # Small compressible -> bvxn (LZVN)
        b"A" * 64,
        b"AB" * 200,
        b"XYZ1234" * 300,
        # Boundary around LZFSE_ENCODE_LZVN_THRESHOLD (4096)
        (b"Boundary test pattern 0123456789! " * 128)[:4095],
        (b"Boundary test pattern 0123456789! " * 128)[:4096],
        (b"Boundary test pattern 0123456789! " * 130)[:4100],
        # Overlap match distances D=1, 2, 3, 7
        b"X" * 5000,
        b"XY" * 3000,
        b"ABC" * 2500,
        b"1234567" * 1500,
        # Structured binary with varying entropy
        bytes((i * 17) & 0xFF for i in range(20000)),
        # Large multi-block mixed compressible + incompressible (produces bvx2 + bvx-)
        (b"Compressible header text repeated! " * 4000)
        + rng.randbytes(40000)
        + (b"Tail compressible text repeated! " * 4000),
        # Multi-block with >64K content and cross-block matches
        b"".join(
            f"Record-{i:05d}: payload={i % 97:02d}; ".encode()
            for i in range(12000)
        ),
    ]

    for raw in cases:
        compressed = ref_encode(raw)
        observed_magics.update(extract_block_magics(compressed))
        assert decompress(compressed) == raw

    assert {b"bvx-", b"bvxn", b"bvx2", b"bvx$"}.issubset(observed_magics)


@pytest.mark.skipif(not HAS_REF_BIN, reason="Reference C binary not available")
def test_reference_bvx2_converted_to_bvx1() -> None:
    raw = (b"Alpha Beta Gamma Delta Epsilon Zeta Eta Theta " * 500) + bytes(
        (i % 29) for i in range(8000)
    )
    compressed = ref_encode(raw)
    magics = extract_block_magics(compressed)
    assert magics == [b"bvx2", b"bvx$"]
    v1_stream = bvx2_to_bvx1_stream(compressed)
    assert ref_decode(v1_stream) == raw
    assert decompress(v1_stream) == raw


@pytest.mark.skipif(not HAS_REF_BIN, reason="Reference C binary not available")
def test_lzvn_all_opcodes_and_cross_block() -> None:
    """Exercise sml_l, lrg_l, sml_d, med_d, lrg_d, pre_d, sml_m, lrg_m, nop, eos."""
    # First block emits 300 bytes uncompressed ("A" * 290 + "0123456789") so LZVN can
    # reference cross-block distances (e.g. D=300, D=310, etc.) as well as intra-block.
    block1_raw = b"A" * 290 + b"0123456789"
    block1 = b"bvx-" + struct.pack("<I", len(block1_raw)) + block1_raw

    # Build LZVN payload:
    lzvn = bytearray()
    # 1. sml_l (L=5): 0xE5 + "HELLO"
    lzvn += bytes([0xE5]) + b"HELLO"
    # 2. nop (0x0E and 0x16)
    lzvn += bytes([0x0E, 0x16])
    # 3. lrg_l (L=20 -> 16 + 4): 0xE0, 0x04, 20 bytes "0123456789abcdefghij"
    lzvn += bytes([0xE0, 4]) + b"0123456789abcdefghij"
    # 4. sml_d (L=2, M=4 -> M_field=1, D=5): opc = (2<<6)|(1<<3)|0 = 0x88, byte1 = 5, lit="!!"
    lzvn += bytes([0x88, 5]) + b"!!"
    # 5. pre_d (L=1, M=3 -> M_field=0, reuse D=5): opc = (1<<6)|(0<<3)|6 = 0x46, lit="?"
    lzvn += bytes([0x46]) + b"?"
    # 6. sml_m (M=4, reuse D=5): 0xF4
    lzvn += bytes([0xF4])
    # 7. lrg_m (M=18 -> 16 + 2, reuse D=5): 0xF0, 2 (overlapping copy since D=5 < M=18!)
    lzvn += bytes([0xF0, 2])
    # 8. med_d (L=2, M=7 -> M_field=4 -> (1<<2)|0, D=12 -> 12<<2 = 48):
    #    opc = 0xA0 | (2<<3) | 1 = 0xB1; opc23 = (12<<2) | 0 = 48 = 0x0030; lit="XY"
    lzvn += bytes([0xB1, 0x30, 0x00]) + b"XY"
    # 9. lrg_d (L=1, M=5 -> M_field=2, D=350 -> cross-block into block1!):
    #    opc = (1<<6)|(2<<3)|7 = 0x57; D=350 = 0x015E LE; lit="Z"
    lzvn += bytes([0x57, 0x5E, 0x01]) + b"Z"
    # 10. eos (8 bytes): 0x06 + 7 zero bytes
    lzvn += bytes([0x06]) + b"\x00" * 7

    # Compute expected output size by decoding with reference binary
    # First get n_raw by simulating or using a big enough raw header; actually let's calculate:
    # 5 + 20 + (2+4) + (1+3) + 4 + 18 + (2+7) + (1+5) = 5 + 20 + 6 + 4 + 4 + 18 + 9 + 6 = 72
    n_raw_lzvn = 72
    block2 = b"bvxn" + struct.pack("<II", n_raw_lzvn, len(lzvn)) + bytes(lzvn)
    stream = block1 + block2 + b"bvx$"

    expected = ref_decode(stream)
    assert len(expected) == len(block1_raw) + n_raw_lzvn
    assert decompress(stream) == expected


@pytest.mark.skipif(not HAS_REF_BIN, reason="Reference C binary not available")
def test_1mb_performance_and_correctness() -> None:
    chunk = (
        b"0123456789abcdef" * 4
        + b"The quick brown fox jumps over the lazy dog.\n" * 8
    )
    raw = (chunk * ((1024 * 1024) // len(chunk) + 1))[: 1024 * 1024]
    compressed = ref_encode(raw)

    t0 = time.perf_counter()
    out = decompress(compressed)
    elapsed = time.perf_counter() - t0

    assert out == raw
    assert elapsed < 5.0


@pytest.mark.parametrize(
    "bad_input",
    [
        b"",
        b"bvx",
        b"XXXX",
        b"bvx-",
        b"bvx-\x05\x00\x00\x00abc",
        b"bvx-\x00\x00\x00\x00",  # missing bvx$
        b"bvxn",
        b"bvxn\x01\x00\x00\x00\x00\x00\x00\x00bvx$",  # empty lzvn payload
        b"bvxn\x04\x00\x00\x00\x08\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00bvx$",  # n_raw mismatch
        b"bvxn\x04\x00\x00\x00\x09\x00\x00\x00\x70\x06\x00\x00\x00\x00\x00\x00\x00bvx$",  # udef opcode 0x70
        b"bvxn\x04\x00\x00\x00\x0a\x00\x00\x00\x46\x06\x00\x00\x00\x00\x00\x00\x00\x00bvx$",  # pre_d with D=0
        b"bvx1" + b"\x00" * 100,  # truncated v1 header
        b"bvx2" + b"\x00" * 10,  # truncated v2 header
    ],
)
def test_malformed_and_truncated_inputs(bad_input: bytes) -> None:
    with pytest.raises(LZFSEError):
        decompress(bad_input)


def test_truncated_valid_streams() -> None:
    for vec in (VEC_UNCOMPRESSED, VEC_LZVN, VEC_V2):
        for cut in (1, 4, 8, 12, len(vec) // 2, len(vec) - 1):
            with pytest.raises(LZFSEError):
                decompress(vec[:cut])


def test_corrupt_header_fields_raise_lzfse_error() -> None:
    # Corrupt v2 header_size to be smaller than 32
    bad_v2 = bytearray(VEC_V2)
    struct.pack_into("<I", bad_v2, 24, 16)
    with pytest.raises(LZFSEError):
        decompress(bad_v2)

    # Corrupt v2 n_literals > 40000
    bad_v2 = bytearray(VEC_V2)
    v0 = struct.unpack_from("<Q", bad_v2, 8)[0]
    v0 = (v0 & ~0xFFFFF) | 40001
    struct.pack_into("<Q", bad_v2, 8, v0)
    with pytest.raises(LZFSEError):
        decompress(bad_v2)

    # Corrupt v1 frequency sum > nstates
    bad_v1 = bytearray(bvx2_to_bvx1_stream(VEC_V2))
    # l_freq[0] is at offset 50
    struct.pack_into("<H", bad_v1, 50, 65)
    with pytest.raises(LZFSEError):
        decompress(bad_v1)

    # Corrupt LZVN trailing garbage / unconsumed bytes
    bad_lzvn = bytearray(VEC_LZVN)
    # Increase n_payload_bytes by 1 and insert a byte before bvx$
    n_payload = struct.unpack_from("<I", bad_lzvn, 8)[0]
    struct.pack_into("<I", bad_lzvn, 8, n_payload + 1)
    bad_lzvn = bad_lzvn[:-4] + b"\x00bvx$"
    with pytest.raises(LZFSEError):
        decompress(bad_lzvn)


def test_fse_encode_decode_roundtrip() -> None:
    occ = [100, 40, 20, 5, 1, 0, 12, 33] + [0] * 248
    freq = normalize_freq(1024, 256, occ)
    assert sum(freq) == 1024

    s0_tbl, k_tbl, d0_tbl, d1_tbl = init_encoder_table(1024, freq)
    dec_k, dec_sym, dec_delta = init_decoder_table(1024, freq)

    symbols = [0, 1, 2, 3, 4, 6, 7, 0, 0, 7, 2, 1, 4, 0, 6, 3]
    out = FSEOutStream()
    state = 0
    for sym in reversed(symbols):
        k = k_tbl[sym]
        nbits = k if state >= s0_tbl[sym] else k - 1
        delta = d0_tbl[sym] if state >= s0_tbl[sym] else d1_tbl[sym]
        out.push(nbits, state & ((1 << nbits) - 1))
        state = delta + (state >> nbits)
        out.flush()
    payload, final_bits = out.finish()

    # Decode directly with strict lower bound (no buf_start override)
    stream = FSEInStream(payload, len(payload), 0, final_bits)
    state_direct = state
    decoded = []
    for _ in range(len(symbols)):
        stream.flush()
        decoded.append(dec_sym[state_direct])
        state_direct = dec_delta[state_direct] + stream.pull(dec_k[state_direct])
    assert decoded == symbols
    assert stream.remaining_bits == 0

    # Decode with leading pad bytes (matching LMD stream framing)
    padded = b"\x00" * 8 + payload
    padded_stream = FSEInStream(
        padded, len(padded), 0, final_bits, leading_pad_bytes=8
    )
    state_padded = state
    decoded_padded = []
    for _ in range(len(symbols)):
        padded_stream.flush()
        decoded_padded.append(dec_sym[state_padded])
        state_padded = dec_delta[state_padded] + padded_stream.pull(
            dec_k[state_padded]
        )
    assert decoded_padded == symbols
    assert padded_stream.remaining_bits == 0


def test_fse_in_stream_bounds_and_bit_tracking() -> None:
    # Short payloads wrapped with 0xFF guards must never read before buf_start
    for payload, nbits in (
        (b"", 0),
        (bytes([0b0000_0010]), -6),
        (bytes([0xAB, 0xCD, 0x05]), -4),
        (bytes([0x12, 0x34, 0x56, 0x78, 0x9A]), 0),
    ):
        guard = b"\xff" * 16
        buf = guard + payload + guard
        start = len(guard)
        end = start + len(payload)
        stream = FSEInStream(buf, end, start, nbits)
        expected_bits = 8 * len(payload) + nbits
        assert stream.remaining_bits == expected_bits
        raw_val = int.from_bytes(payload, "little")
        assert stream.pull(expected_bits) == raw_val
        assert stream.remaining_bits == 0
        # Calling flush() after exhausting real bits pads virtually with zeros
        stream.flush()
        assert stream.pull(0) == 0
        # Pulling beyond real bits raises LZFSEError
        with pytest.raises(LZFSEError):
            stream.pull(1)

    # Explicit buf_start in flush() rejects underflow rather than virtual-padding
    short = b"\xff" * 8 + b"\x01\x02"
    stream = FSEInStream(short, len(short), 8, 0)
    assert stream.pull(16) == 0x0201
    with pytest.raises(LZFSEError):
        stream.flush(buf_start=8)

    # Negative pull raises LZFSEError
    with pytest.raises(LZFSEError):
        stream.pull(-1)

    # Lowering buf_start below stream.buf_start in flush() raises LZFSEError
    with pytest.raises(LZFSEError):
        stream.flush(buf_start=0)

    # Invalid init bounds / header bits / leading_pad_bytes / bit_count
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 8, -1, 0)
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 3, 4, 0)
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 9, 0, 0)
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 7, 7, 0, 0, leading_pad_bytes=8)
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 8, 0, -8)
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 8, 0, 1)
    with pytest.raises(LZFSEError):
        FSEInStream(b"", 0, 0, -1)
    with pytest.raises(LZFSEError):
        FSEInStream(bytes([0xFF]), 1, 0, -6)  # non-zero upper padding bits
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 8, 0, 0, bit_count=65)
    with pytest.raises(LZFSEError):
        FSEInStream(b"\x00" * 8, 8, 0, 0, bit_count=-1)


def test_short_literal_payload_streams_roundtrip() -> None:
    cases = [
        b"A" * 4096,  # n_literal_payload_bytes=1, literal_bits=-6
        b"A" * 100000,  # n_literal_payload_bytes=1, literal_bits=-6
        b"\x00" * 4096,  # n_literal_payload_bytes=0, literal_bits=0, n_literals=4
        b"ABCDEFGH" * 2000,  # n_literals=8, n_literal_payload_bytes=3
    ]
    for raw in cases:
        v2_stream = compress(raw)
        assert v2_stream.startswith(b"bvx2")
        assert decompress(v2_stream) == raw
        v1_stream = bvx2_to_bvx1_stream(v2_stream)
        assert v1_stream.startswith(b"bvx1")
        assert decompress(v1_stream) == raw
        if HAS_REF_BIN:
            assert ref_decode(v2_stream) == raw
            assert ref_decode(v1_stream) == raw


def test_malformed_fse_payloads_v1_and_v2() -> None:
    def _build_v1_from_v2(
        v2_stream: bytes,
        *,
        lit_payload: bytes | None = None,
        lmd_payload: bytes | None = None,
        literal_bits: int | None = None,
        lmd_bits: int | None = None,
        n_literals: int | None = None,
        n_matches: int | None = None,
    ) -> bytes:
        n_raw = struct.unpack_from("<I", v2_stream, 4)[0]
        hdr = _parse_v2_header(v2_stream, 0, len(v2_stream))
        (
            _,
            orig_n_lit,
            orig_n_match,
            orig_n_lit_b,
            orig_n_lmd_b,
            orig_lit_bits,
            lit_state,
            orig_lmd_bits,
            l_state,
            m_state,
            d_state,
            l_freq,
            m_freq,
            d_freq,
            lit_freq,
            header_size,
        ) = hdr
        lit_start = header_size
        lit_end = lit_start + orig_n_lit_b
        lmd_end = lit_end + orig_n_lmd_b
        lit_bytes = v2_stream[lit_start:lit_end] if lit_payload is None else lit_payload
        lmd_bytes = v2_stream[lit_end:lmd_end] if lmd_payload is None else lmd_payload
        v1_hdr = _V1_HEADER_STRUCT.pack(
            0x31787662,
            n_raw,
            len(lit_bytes) + len(lmd_bytes),
            orig_n_lit if n_literals is None else n_literals,
            orig_n_match if n_matches is None else n_matches,
            len(lit_bytes),
            len(lmd_bytes),
            orig_lit_bits if literal_bits is None else literal_bits,
            *lit_state,
            orig_lmd_bits if lmd_bits is None else lmd_bits,
            l_state,
            m_state,
            d_state,
            *l_freq,
            *m_freq,
            *d_freq,
            *lit_freq,
        )
        return v1_hdr + lit_bytes + lmd_bytes + b"bvx$"

    def _build_v2_mutated(
        v2_stream: bytes,
        *,
        lit_payload: bytes | None = None,
        lmd_payload: bytes | None = None,
        literal_bits: int | None = None,
        lmd_bits: int | None = None,
    ) -> bytes:
        _, n_raw, v0, v1, v2 = struct.unpack_from("<IIQQQ", v2_stream, 0)
        n_lit = v0 & 0xFFFFF
        orig_n_lit_b = (v0 >> 20) & 0xFFFFF
        n_match = (v0 >> 40) & 0xFFFFF
        orig_lit_bits = ((v0 >> 60) & 7) - 7
        orig_n_lmd_b = (v1 >> 40) & 0xFFFFF
        orig_lmd_bits = ((v1 >> 60) & 7) - 7
        hdr_size = v2 & 0xFFFFFFFF
        lit_bytes = (
            v2_stream[hdr_size : hdr_size + orig_n_lit_b]
            if lit_payload is None
            else lit_payload
        )
        lmd_bytes = (
            v2_stream[hdr_size + orig_n_lit_b : hdr_size + orig_n_lit_b + orig_n_lmd_b]
            if lmd_payload is None
            else lmd_payload
        )
        lb = orig_lit_bits if literal_bits is None else literal_bits
        mb = orig_lmd_bits if lmd_bits is None else lmd_bits
        new_v0 = n_lit | (len(lit_bytes) << 20) | (n_match << 40) | ((7 + lb) << 60)
        new_v1 = (
            (v1 & ((1 << 40) - 1))
            | (len(lmd_bytes) << 40)
            | ((7 + mb) << 60)
        )
        prefix = struct.pack("<IIQQQ", 0x32787662, n_raw, new_v0, new_v1, v2)
        return prefix + v2_stream[32:hdr_size] + lit_bytes + lmd_bytes + b"bvx$"

    hdr = _parse_v2_header(VEC_V2, 0, len(VEC_V2))
    orig_lit_b = hdr[3]
    orig_lmd_b = hdr[4]
    hdr_sz = hdr[15]
    orig_lit = VEC_V2[hdr_sz : hdr_sz + orig_lit_b]
    orig_lmd = VEC_V2[hdr_sz + orig_lit_b : hdr_sz + orig_lit_b + orig_lmd_b]

    # 1. Truncated literal payload (exhausts real bits)
    with pytest.raises(LZFSEError):
        decompress(_build_v2_mutated(VEC_V2, lit_payload=orig_lit[1:]))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lit_payload=orig_lit[1:]))
    with pytest.raises(LZFSEError):
        decompress(_build_v2_mutated(VEC_V2, lit_payload=b""))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lit_payload=b""))

    # 2. LMD payload shorter than 8 leading zero pad bytes when n_matches > 0
    with pytest.raises(LZFSEError):
        decompress(_build_v2_mutated(VEC_V2, lmd_payload=orig_lmd[-7:]))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lmd_payload=orig_lmd[-7:]))

    # 3. LMD payload >= 8 bytes but too few real bits for n_matches
    with pytest.raises(LZFSEError):
        decompress(_build_v2_mutated(VEC_V2, lmd_payload=b"\x00" * 8 + orig_lmd[-2:]))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lmd_payload=b"\x00" * 8 + orig_lmd[-2:]))

    # 4. Corrupt literal_bits / lmd_bits out of [-7, 0] in v1
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, literal_bits=-8))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, literal_bits=1))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lmd_bits=-8))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lmd_bits=1))

    # 5. Non-zero unused top bits in last literal / LMD byte
    bad_lit_top = orig_lit[:-1] + bytes([orig_lit[-1] | 0x80])
    with pytest.raises(LZFSEError):
        decompress(_build_v2_mutated(VEC_V2, lit_payload=bad_lit_top))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lit_payload=bad_lit_top))

    bad_lmd_top = orig_lmd[:-1] + bytes([orig_lmd[-1] | 0x80])
    with pytest.raises(LZFSEError):
        decompress(_build_v2_mutated(VEC_V2, lmd_payload=bad_lmd_top))
    with pytest.raises(LZFSEError):
        decompress(_build_v1_from_v2(VEC_V2, lmd_payload=bad_lmd_top))

    # 6. Empty n_literals=0 / n_matches=0 block does not fail spurious init checks
    empty_v1 = _V1_HEADER_STRUCT.pack(
        0x31787662,
        0,  # n_raw_bytes
        0,  # n_payload_bytes
        0,  # n_literals
        0,  # n_matches
        0,  # n_literal_payload_bytes
        0,  # n_lmd_payload_bytes
        0,  # literal_bits
        0, 0, 0, 0,  # literal_state
        0,  # lmd_bits
        0, 0, 0,  # l/m/d state
        *([0] * 20),
        *([0] * 20),
        *([0] * 64),
        *([0] * 256),
    ) + b"bvx$"
    assert decompress(empty_v1) == b""


def test_n_raw_bytes_validation_v1_and_v2() -> None:
    v1_stream = bvx2_to_bvx1_stream(VEC_V2)
    orig_raw_len = len(VEC_V2_RAW)

    for stream in (VEC_V2, v1_stream):
        for delta in (-1, 1):
            mutated = bytearray(stream)
            struct.pack_into("<I", mutated, 4, orig_raw_len + delta)
            with pytest.raises(LZFSEError, match="raw size mismatch"):
                decompress(mutated)

            dec = lzfse.LZFSEDecompressor()
            with pytest.raises(LZFSEError, match="raw size mismatch"):
                dec.decompress(mutated)

            # Bounded early return skips n_raw_bytes validation
            assert decompress(mutated, max_length=16) == VEC_V2_RAW[:16]

            # Bounded limit beyond block completion still validates n_raw_bytes
            with pytest.raises(LZFSEError, match="raw size mismatch"):
                decompress(mutated, max_length=orig_raw_len + 10)


def test_incompressible_early_abort_and_mixed_boundaries() -> None:
    rng = random.Random(2026)

    # Pure random data collapses to a single bvx- block + bvx$
    for size in (32768, 131072):
        raw = rng.randbytes(size)
        comp = compress(raw)
        assert decompress(comp) == raw
        assert extract_block_magics(comp) == [b"bvx-", b"bvx$"]

    # Random prefix followed by compressible tail
    raw_prefix = rng.randbytes(12000) + b"TAIL_REPEAT_" * 500
    comp_prefix = compress(raw_prefix)
    assert decompress(comp_prefix) == raw_prefix
    magics_prefix = set(extract_block_magics(comp_prefix))
    assert {b"bvx-", b"bvx2", b"bvx$"}.issubset(magics_prefix)

    # Compressible header + random middle + compressible tail
    raw_mixed = (
        b"HEAD_REPEAT_" * 500
        + rng.randbytes(20000)
        + b"TAIL_REPEAT_" * 500
    )
    comp_mixed = compress(raw_mixed)
    assert decompress(comp_mixed) == raw_mixed
    assert len(comp_mixed) < len(raw_mixed)
    magics_mixed = set(extract_block_magics(comp_mixed))
    assert {b"bvx2", b"bvx-", b"bvx$"}.issubset(magics_mixed)

    # Streaming roundtrip on mixed compressible/incompressible data
    with lzfse.LZFSECompressor(chunk_size=16384) as comp_stream:
        streamed = comp_stream.compress(raw_mixed) + comp_stream.finish()
    with lzfse.LZFSEDecompressor() as dec_stream:
        decoded = (
            dec_stream.decompress(streamed[:500])
            + dec_stream.decompress(streamed[500:])
            + dec_stream.finish()
        )
    assert decoded == raw_mixed


def test_fse_normalize_freq_edge_cases() -> None:
    # All-zero occurrences
    freq_zero = normalize_freq(64, 20, [0] * 20)
    assert sum(freq_zero) == 64
    assert freq_zero[0] == 64

    # Single active symbol -> k == 0 in init_encoder_table
    occ_single = [0] * 20
    occ_single[7] = 500
    freq_single = normalize_freq(64, 20, occ_single)
    assert freq_single[7] == 64
    assert sum(freq_single) == 64
    s0_tbl, k_tbl, d0_tbl, d1_tbl = init_encoder_table(64, freq_single)
    assert k_tbl[7] == 0
    assert s0_tbl[7] == 0
    assert d1_tbl[7] == 0

    # Uniform & skewed overrun adjustment (triggers adjust_freqs path)
    occ_many = [1] * 256
    freq_many = normalize_freq(1024, 256, occ_many)
    assert sum(freq_many) == 1024
    assert all(f >= 1 for f in freq_many)

    occ_overrun = [2] * 32 + [1] * 32
    freq_overrun = normalize_freq(64, 64, occ_overrun)
    assert sum(freq_overrun) == 64
    assert all(f >= 1 for f in freq_overrun)


def test_d_sym_from_value() -> None:
    for sym in range(64):
        base = _D_BASE_VALUE[sym]
        span = 1 << _D_EXTRA_BITS[sym]
        assert _d_sym_from_value(base) == sym
        assert _d_sym_from_value(base + span - 1) == sym
        if span > 2:
            assert _d_sym_from_value(base + span // 2) == sym


def test_compress_roundtrip_all_sizes_and_patterns() -> None:
    rng = random.Random(12345)
    observed_magics: set[bytes] = set()

    cases: list[bytes] = [
        b"",
        b"x",
        b"1234567",
        rng.randbytes(7),
        rng.randbytes(200),
        b"ABCD1234" * 25,  # LZVN
        b"A" * 300,  # LZVN D=1 overlap
        (b"Boundary-0123456789-" * 210)[:4095],
        (b"Boundary-0123456789-" * 210)[:4096],
        (b"Boundary-0123456789-" * 210)[:4097],
        b"Z" * 5000,  # D=1 + long match > 2359
        b"XY" * 3000,  # D=2
        b"ABC" * 2500,  # D=3
        b"1234567" * 1500,  # D=7
        # Long literal run > 315 + match
        rng.randbytes(700) + (b"MATCH_BLOCK_" * 400),
        # Pure incompressible >= 4096 -> bvx- fallback
        rng.randbytes(8192),
        # Mixed multi-block with cross-block references
        (b"Header repeated text! " * 3000)
        + rng.randbytes(20000)
        + (b"Tail repeated text! " * 3000),
        # > 100 KB structured text spanning multiple LZFSE blocks
        b"".join(f"Row-{i:05d}: val={i % 113:03d}\n".encode() for i in range(6000)),
    ]

    for raw in cases:
        compressed = compress(raw)
        observed_magics.update(extract_block_magics(compressed))
        assert decompress(compressed) == raw

    assert {b"bvx$", b"bvx-", b"bvxn", b"bvx2"}.issubset(observed_magics)

    # Verify buffer input types for compress
    sample = b"Hello LZFSE compress! " * 300
    expected_compressed = compress(sample)
    assert compress(bytearray(sample)) == expected_compressed
    assert compress(memoryview(sample)) == expected_compressed
    padded = b"PAD" + sample + b"END"
    assert compress(memoryview(padded)[3:-3]) == expected_compressed
    u16 = memoryview(sample[:100]).cast("H")
    assert decompress(compress(u16)) == sample[:100]
    doubled = bytes(b for byte in sample[:50] for b in (byte, 0))
    assert decompress(compress(memoryview(doubled)[::2])) == sample[:50]

    for bad in ("abc", 123, None, object()):
        with pytest.raises(TypeError):
            compress(bad)  # type: ignore[arg-type]


@pytest.mark.skipif(not HAS_REF_BIN, reason="Reference C binary not available")
def test_compress_decoded_by_reference_c() -> None:
    rng = random.Random(99)
    cases = [
        b"A",
        b"1234567",
        rng.randbytes(50),
        b"SQLite format 3\x00" + b"backup data " * 200,
        b"ABCD1234" * 400,
        (b"Compressible block A " * 500)
        + rng.randbytes(16384)
        + (b"Compressible block B " * 500),
        b"".join(f"Line {i:04d} some repeating payload.\n".encode() for i in range(4000)),
    ]

    for raw in cases:
        compressed = compress(raw)
        assert ref_decode(compressed) == raw


def test_decompress_max_length() -> None:
    # max_length=0 returns b"" without parsing/validating input bytes
    assert decompress(b"", max_length=0) == b""
    assert decompress(b"XXXX", max_length=0) == b""
    assert decompress(VEC_V2, max_length=0) == b""

    # Non-buffer input still raises TypeError even with max_length=0
    with pytest.raises(TypeError):
        decompress("bvx$", max_length=0)  # type: ignore[arg-type]

    # Validation errors checked before input parsing
    for bad_limit in (-1, -100):
        with pytest.raises(ValueError):
            decompress(b"invalid", max_length=bad_limit)
    for bad_type in (True, False, 1.5, "10"):
        with pytest.raises(TypeError):
            decompress(b"invalid", max_length=bad_type)  # type: ignore[arg-type]

    # Raw (bvx-), LZVN (bvxn), v1 (bvx1), and v2 (bvx2) blocks at multiple bounds
    v1_stream = bvx2_to_bvx1_stream(VEC_V2)
    vectors = [
        (VEC_UNCOMPRESSED, VEC_UNCOMPRESSED_RAW),
        (VEC_LZVN, VEC_LZVN_RAW),
        (v1_stream, VEC_V2_RAW),
        (VEC_V2, VEC_V2_RAW),
    ]
    for encoded, raw in vectors:
        assert decompress(encoded, max_length=1) == raw[:1]
        assert decompress(encoded, max_length=len(raw) // 2) == raw[: len(raw) // 2]
        assert decompress(encoded, max_length=len(raw)) == raw
        assert decompress(encoded, max_length=len(raw) + 500) == raw

    # Empty stream with positive max_length
    assert decompress(VEC_EMPTY, max_length=10) == b""

    # Raw block exceeding max_length, including truncated tail after limit
    raw_payload = b"0123456789ABCDEF" * 4
    raw_stream = b"bvx-" + struct.pack("<I", len(raw_payload)) + raw_payload + b"bvx$"
    assert decompress(raw_stream, max_length=10) == raw_payload[:10]
    truncated_raw = b"bvx-" + struct.pack("<I", len(raw_payload)) + raw_payload[:12]
    assert decompress(truncated_raw, max_length=10) == raw_payload[:10]
    with pytest.raises(LZFSEError):
        decompress(truncated_raw, max_length=20)

    # Multi-block cross-block stream: truncate after first block vs beyond it
    block1 = b"bvx-" + struct.pack("<I", 20) + b"A" * 20
    multi_valid = compress(
        (b"Block1-header-" * 1000) + b"!" * 10 + (b"Block1-header-" * 1000)
    )
    multi_raw = decompress(multi_valid)
    assert decompress(multi_valid, max_length=17) == multi_raw[:17]
    assert decompress(multi_valid, max_length=len(multi_raw) - 5) == multi_raw[:-5]

    # Truncated multi-block stream: limit reached in complete block 1 succeeds without bvx$
    b1_stream = b"bvx-" + struct.pack("<I", 20) + b"0123456789abcdefghij"
    assert decompress(b1_stream, max_length=15) == b"0123456789abcde"
    assert decompress(b1_stream, max_length=20) == b"0123456789abcdefghij"
    with pytest.raises(LZFSEError):
        decompress(b1_stream, max_length=21)

    # Cross-block LZVN followed by truncated third block
    cross_stream = block1 + VEC_LZVN[:-4] + b"bvx$"
    cross_raw = decompress(cross_stream)
    assert decompress(cross_stream[:-4], max_length=len(cross_raw)) == cross_raw
    with pytest.raises(LZFSEError):
        decompress(cross_stream[:-4], max_length=len(cross_raw) + 1)

    # Truncated bvxn where output reaches max_length before truncation point
    bvxn_trunc = VEC_LZVN[:-4]  # missing bvx$, payload intact
    assert decompress(bvxn_trunc, max_length=5) == VEC_LZVN_RAW[:5]
    assert decompress(bvxn_trunc, max_length=len(VEC_LZVN_RAW)) == VEC_LZVN_RAW
    with pytest.raises(LZFSEError):
        decompress(bvxn_trunc, max_length=len(VEC_LZVN_RAW) + 1)

    # Truncated bvxn payload mid-stream: prefix up to max_length still succeeds
    bvxn_mid_trunc = VEC_LZVN[:-14]
    assert decompress(bvxn_mid_trunc, max_length=8) == VEC_LZVN_RAW[:8]
    with pytest.raises(LZFSEError):
        decompress(bvxn_mid_trunc, max_length=len(VEC_LZVN_RAW))
