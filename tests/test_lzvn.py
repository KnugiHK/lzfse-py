"""Tests for the standalone raw LZVN compression and decompression API."""

from __future__ import annotations

import random

import pytest

from lzfse import LZFSEError, lzvn_compress, lzvn_decompress
from lzfse._lzvn import encode_lzvn

_LZVN_EOS = b"\x06\x00\x00\x00\x00\x00\x00\x00"


def test_lzvn_roundtrip_various_patterns() -> None:
    rng = random.Random(2026)

    cases: list[bytes] = [
        b"",
        b"a",
        b"ab",
        b"1234567",
        b"A" * 64,
        b"AB" * 200,
        b"ABC" * 300,
        b"1234567" * 500,
        b"ABCD1234" * 25,
        # Medium distance (0x600 .. 16383)
        b"MATCH_MED_" * 20 + b"!" * 2000 + b"MATCH_MED_" * 5,
        # Large distance (>= 16384)
        b"MATCH_LRG_" * 20 + rng.randbytes(20000) + b"MATCH_LRG_" * 5,
        # Long literal run (> 271) + matches
        rng.randbytes(600) + (b"REPEAT_PATTERN_" * 100),
        # Incompressible data (output larger than input)
        rng.randbytes(512),
        # Large input > 64 KiB
        b"".join(f"rec-{i:05d}:val={i % 73:02d};".encode() for i in range(5000)),
    ]

    for raw in cases:
        encoded = lzvn_compress(raw)
        assert encoded == encode_lzvn(raw)
        assert encoded.endswith(_LZVN_EOS)
        assert lzvn_decompress(encoded) == raw


def test_lzvn_empty_and_eos_only() -> None:
    encoded_empty = lzvn_compress(b"")
    assert encoded_empty == _LZVN_EOS
    assert lzvn_decompress(encoded_empty) == b""
    assert lzvn_decompress(_LZVN_EOS) == b""


def test_lzvn_all_opcodes_raw_stream() -> None:
    """Exercise sml_l, lrg_l, sml_d, med_d, lrg_d, pre_d, sml_m, lrg_m, nop, eos."""
    payload = bytearray()
    # 1. sml_l (L=5)
    payload += bytes([0xE5]) + b"HELLO"
    # 2. nop (0x0E, 0x16)
    payload += bytes([0x0E, 0x16])
    # 3. lrg_l (L=20 -> 16 + 4)
    payload += bytes([0xE0, 4]) + b"0123456789abcdefghij"
    # 4. sml_d (L=2, M=4, D=5)
    payload += bytes([0x88, 5]) + b"!!"
    # 5. pre_d (L=1, M=3, D=5)
    payload += bytes([0x46]) + b"?"
    # 6. sml_m (M=4, D=5)
    payload += bytes([0xF4])
    # 7. lrg_m (M=18 -> 16 + 2, D=5 overlapping)
    payload += bytes([0xF0, 2])
    # 8. med_d (L=2, M=7, D=12)
    payload += bytes([0xB1, 0x30, 0x00]) + b"XY"
    # 9. lrg_d (L=1, M=5, D=20)
    payload += bytes([0x57, 20, 0]) + b"Z"
    # 10. eos
    payload += _LZVN_EOS

    decoded = lzvn_decompress(payload)
    assert len(decoded) == 72
    assert decoded.startswith(b"HELLO0123456789abcdefghij")


def test_lzvn_buffer_types_and_type_errors() -> None:
    raw = b"Buffer-type-check " * 40
    expected = lzvn_compress(raw)

    assert lzvn_compress(bytearray(raw)) == expected
    assert lzvn_compress(memoryview(raw)) == expected
    padded = b"PAD" + raw + b"END"
    assert lzvn_compress(memoryview(padded)[3:-3]) == expected

    doubled = bytes(b for byte in raw[:30] for b in (byte, 0))
    strided_raw = memoryview(doubled)[::2]
    assert lzvn_decompress(lzvn_compress(strided_raw)) == raw[:30]

    assert lzvn_decompress(bytearray(expected)) == raw
    assert lzvn_decompress(memoryview(expected)) == raw
    padded_enc = b"XX" + expected + b"YY"
    assert lzvn_decompress(memoryview(padded_enc)[2:-2]) == raw

    doubled_enc = bytes(b for byte in expected for b in (byte, 0))
    assert lzvn_decompress(memoryview(doubled_enc)[::2]) == raw

    for bad in ("abc", 123, None, [1, 2, 3]):
        with pytest.raises(TypeError):
            lzvn_compress(bad)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            lzvn_decompress(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_stream",
    [
        b"",
        b"\x06\x00\x00\x00\x00\x00\x00",  # truncated EOS
        _LZVN_EOS + b"\x00",  # trailing byte after EOS
        b"\xe3abc",  # missing EOS
        b"\xe1a\x0e",  # truncated nop / missing EOS
        b"\x70" + _LZVN_EOS,  # udef opcode 0x70
        b"\xd0" + _LZVN_EOS,  # udef opcode 0xD0
        b"\x1e" + _LZVN_EOS,  # udef opcode 0x1E
        b"\x46\x00" + _LZVN_EOS,  # pre_d with d=0
        b"\xe2ab\x08\x05" + _LZVN_EOS,  # sml_d with distance > len(dst)
        b"\xf3" + _LZVN_EOS,  # sml_m with d=0
        b"\xf0\x02" + _LZVN_EOS,  # lrg_m with d=0
        b"\xe5abc",  # truncated sml_l
        b"\xe0",  # truncated lrg_l header
        b"\xe0\x05abcdef",  # truncated lrg_l payload
        b"\x00\x01",  # truncated sml_d
        b"\xa0\x00",  # truncated med_d
        b"\x07\x01",  # truncated lrg_d
        b"\x46",  # truncated pre_d
        b"\xf0",  # truncated lrg_m
    ],
)
def test_lzvn_invalid_streams_raise_lzfse_error(bad_stream: bytes) -> None:
    with pytest.raises(LZFSEError):
        lzvn_decompress(bad_stream)


def test_lzvn_decompress_max_length_and_bomb_protection() -> None:
    import tracemalloc

    # Validation errors
    for bad_type in (True, False, 1.5, "10"):
        with pytest.raises(TypeError):
            lzvn_decompress(_LZVN_EOS, max_length=bad_type)  # type: ignore[arg-type]
    for bad_val in (-1, -100):
        with pytest.raises(ValueError):
            lzvn_decompress(_LZVN_EOS, max_length=bad_val)

    # Empty EOS with max_length=0 succeeds; non-empty raises
    assert lzvn_decompress(_LZVN_EOS, max_length=0) == b""
    assert lzvn_decompress(lzvn_compress(b"A"), max_length=1) == b"A"
    with pytest.raises(LZFSEError, match="exceeds max_length"):
        lzvn_decompress(lzvn_compress(b"A"), max_length=0)

    # Exact fit succeeds only if EOS is valid
    sample = b"LZVN-exact-fit-" * 20
    encoded = lzvn_compress(sample)
    assert lzvn_decompress(encoded, max_length=len(sample)) == sample
    assert lzvn_decompress(encoded, max_length=len(sample) + 5) == sample
    with pytest.raises(LZFSEError, match="exceeds max_length"):
        lzvn_decompress(encoded, max_length=len(sample) - 1)
    # Missing EOS on exact fit must still fail integrity validation
    with pytest.raises(LZFSEError):
        lzvn_decompress(encoded[:-8], max_length=len(sample))

    # ~100 KB -> ~13.55 MB amplifying raw LZVN stream stops early
    bomb = b"\xe1A\x00\x01" + (b"\xf0\xff" * 50000) + _LZVN_EOS
    assert 95_000 < len(bomb) < 105_000
    tracemalloc.start()
    try:
        with pytest.raises(LZFSEError, match="exceeds max_length"):
            lzvn_decompress(bomb, max_length=4096)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024
