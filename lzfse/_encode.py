"""Core LZFSE stream and block encoder."""

from __future__ import annotations

import struct
from collections.abc import Sequence

from ._decode import (
    _D_BASE_VALUE,
    _D_EXTRA_BITS,
    _D_STATES,
    _D_SYMBOLS,
    _L_BASE_VALUE,
    _L_EXTRA_BITS,
    _L_STATES,
    _L_SYMBOLS,
    _LITERAL_STATES,
    _LITERAL_SYMBOLS,
    _LITERALS_PER_BLOCK,
    _M_BASE_VALUE,
    _M_EXTRA_BITS,
    _M_STATES,
    _M_SYMBOLS,
    _MAGIC_COMPRESSED_LZVN,
    _MAGIC_COMPRESSED_V2,
    _MAGIC_ENDOFSTREAM,
    _MAGIC_UNCOMPRESSED,
    _MATCHES_PER_BLOCK,
    _V2_PREFIX_STRUCT,
)
from ._fse import (
    BufferLike,
    FSEOutStream,
    as_byte_view,
    init_encoder_table,
    normalize_freq,
)
from ._lzvn import encode_lzvn

_LZVN_MIN_SRC_SIZE = 8
_LZVN_THRESHOLD = 4096
_GOOD_MATCH = 40
_MAX_L_VALUE = 315
_MAX_M_VALUE = 2359
_MAX_D_VALUE = 262139
_MAX_MATCH_LENGTH = 100 * _MAX_M_VALUE
_MAX_UNCOMPRESSED_BLOCK = 0x7FFFFFFF
_RAW_ABORT_THRESHOLD = 2048
_RAW_PROBE_STEP = 32

_U32_STRUCT = struct.Struct("<I")

_SMALL_FREQ_CODE = (
    (0, 2),
    (2, 2),
    (1, 3),
    (5, 3),
    (3, 5),
    (11, 5),
    (19, 5),
    (27, 5),
)


def _build_value_sym_table(
    base_values: Sequence[int], extra_bits: Sequence[int], max_val: int
) -> tuple[int, ...]:
    table = [0] * (max_val + 1)
    for sym, (base, ebits) in enumerate(zip(base_values, extra_bits)):
        hi = min(base + (1 << ebits), max_val + 1)
        for v in range(base, hi):
            table[v] = sym
    return tuple(table)


_L_SYM_TABLE = _build_value_sym_table(_L_BASE_VALUE, _L_EXTRA_BITS, _MAX_L_VALUE)
_M_SYM_TABLE = _build_value_sym_table(_M_BASE_VALUE, _M_EXTRA_BITS, _MAX_M_VALUE)


def _d_sym_from_value(v: int) -> int:
    if v < 4:
        return v
    u = v + 4
    e = u.bit_length() - 3
    return (e << 2) + (u >> e) - 4


def _encode_v2_freq_table(freqs: Sequence[int]) -> bytes:
    """Encode 360 normalized FSE frequencies using the LZFSE v2 Huffman code."""
    out = bytearray()
    accum = 0
    accum_nbits = 0

    for val in freqs:
        if val < 8:
            bits, nbits = _SMALL_FREQ_CODE[val]
        elif val < 24:
            bits = 7 | ((val - 8) << 4)
            nbits = 8
        else:
            bits = 15 | ((val - 24) << 4)
            nbits = 14

        accum |= bits << accum_nbits
        accum_nbits += nbits

        while accum_nbits >= 8:
            out.append(accum & 0xFF)
            accum >>= 8
            accum_nbits -= 8

    if accum_nbits > 0:
        out.append(accum & 0xFF)

    return bytes(out)


def _emit_uncompressed_blocks(out: bytearray, data: bytes) -> None:
    """Append one or more uncompressed (bvx-) blocks covering data."""
    n = len(data)
    pos = 0
    while pos < n:
        chunk = n - pos
        if chunk > _MAX_UNCOMPRESSED_BLOCK:
            chunk = _MAX_UNCOMPRESSED_BLOCK
        out.extend(struct.pack("<II", _MAGIC_UNCOMPRESSED, chunk))
        out.extend(data[pos : pos + chunk])
        pos += chunk


def _encode_lzfse_block(
    src: bytes,
    block_raw_start: int,
    literals: bytearray,
    l_values: list[int],
    m_values: list[int],
    d_values: list[int],
) -> bytes:
    """Encode one accumulated LZFSE v2 block, falling back to bvx- if larger."""
    if not literals and not l_values:
        return b""

    while len(literals) & 3:
        literals.append(0)

    n_literals = len(literals)
    n_matches = len(l_values)
    n_raw_bytes = sum(l_values) + sum(m_values)

    d_encoded = [0] * n_matches
    d_prev = 0
    for i, d in enumerate(d_values):
        if d == d_prev:
            d_encoded[i] = 0
        else:
            d_encoded[i] = d
            d_prev = d

    l_occ = [0] * _L_SYMBOLS
    m_occ = [0] * _M_SYMBOLS
    d_occ = [0] * _D_SYMBOLS
    literal_occ = [0] * _LITERAL_SYMBOLS

    l_syms = [_L_SYM_TABLE[l] for l in l_values]
    m_syms = [_M_SYM_TABLE[m] for m in m_values]
    d_syms = [_d_sym_from_value(d) for d in d_encoded]

    for sym in l_syms:
        l_occ[sym] += 1
    for sym in m_syms:
        m_occ[sym] += 1
    for sym in d_syms:
        d_occ[sym] += 1
    for b in literals:
        literal_occ[b] += 1

    l_freq = normalize_freq(_L_STATES, _L_SYMBOLS, l_occ)
    m_freq = normalize_freq(_M_STATES, _M_SYMBOLS, m_occ)
    d_freq = normalize_freq(_D_STATES, _D_SYMBOLS, d_occ)
    literal_freq = normalize_freq(_LITERAL_STATES, _LITERAL_SYMBOLS, literal_occ)

    lit_s0, lit_k, lit_d0, lit_d1 = init_encoder_table(_LITERAL_STATES, literal_freq)
    l_s0, l_k, l_d0, l_d1 = init_encoder_table(_L_STATES, l_freq)
    m_s0, m_k, m_d0, m_d1 = init_encoder_table(_M_STATES, m_freq)
    d_s0, d_k, d_d0, d_d1 = init_encoder_table(_D_STATES, d_freq)

    # Encode 4 interleaved literal streams backwards
    lit_out = FSEOutStream()
    state0 = state1 = state2 = state3 = 0
    for i in range(n_literals - 4, -1, -4):
        sym3 = literals[i + 3]
        nb3 = lit_k[sym3] if state3 >= lit_s0[sym3] else lit_k[sym3] - 1
        d3 = lit_d0[sym3] if state3 >= lit_s0[sym3] else lit_d1[sym3]
        lit_out.push(nb3, state3 & ((1 << nb3) - 1))
        state3 = d3 + (state3 >> nb3)

        sym2 = literals[i + 2]
        nb2 = lit_k[sym2] if state2 >= lit_s0[sym2] else lit_k[sym2] - 1
        d2 = lit_d0[sym2] if state2 >= lit_s0[sym2] else lit_d1[sym2]
        lit_out.push(nb2, state2 & ((1 << nb2) - 1))
        state2 = d2 + (state2 >> nb2)

        sym1 = literals[i + 1]
        nb1 = lit_k[sym1] if state1 >= lit_s0[sym1] else lit_k[sym1] - 1
        d1 = lit_d0[sym1] if state1 >= lit_s0[sym1] else lit_d1[sym1]
        lit_out.push(nb1, state1 & ((1 << nb1) - 1))
        state1 = d1 + (state1 >> nb1)

        sym0 = literals[i]
        nb0 = lit_k[sym0] if state0 >= lit_s0[sym0] else lit_k[sym0] - 1
        d0 = lit_d0[sym0] if state0 >= lit_s0[sym0] else lit_d1[sym0]
        lit_out.push(nb0, state0 & ((1 << nb0) - 1))
        state0 = d0 + (state0 >> nb0)

        lit_out.flush()

    lit_payload, literal_bits = lit_out.finish()

    # Encode L, M, D triplets backwards (prefixed by 8 zero padding bytes)
    lmd_out = FSEOutStream(b"\x00" * 8)
    l_state = m_state = d_state = 0
    for i in range(n_matches - 1, -1, -1):
        d_sym = d_syms[i]
        lmd_out.push(_D_EXTRA_BITS[d_sym], d_encoded[i] - _D_BASE_VALUE[d_sym])
        nb_d = d_k[d_sym] if d_state >= d_s0[d_sym] else d_k[d_sym] - 1
        dd = d_d0[d_sym] if d_state >= d_s0[d_sym] else d_d1[d_sym]
        lmd_out.push(nb_d, d_state & ((1 << nb_d) - 1))
        d_state = dd + (d_state >> nb_d)

        m_sym = m_syms[i]
        lmd_out.push(_M_EXTRA_BITS[m_sym], m_values[i] - _M_BASE_VALUE[m_sym])
        nb_m = m_k[m_sym] if m_state >= m_s0[m_sym] else m_k[m_sym] - 1
        dm = m_d0[m_sym] if m_state >= m_s0[m_sym] else m_d1[m_sym]
        lmd_out.push(nb_m, m_state & ((1 << nb_m) - 1))
        m_state = dm + (m_state >> nb_m)

        l_sym = l_syms[i]
        lmd_out.push(_L_EXTRA_BITS[l_sym], l_values[i] - _L_BASE_VALUE[l_sym])
        nb_l = l_k[l_sym] if l_state >= l_s0[l_sym] else l_k[l_sym] - 1
        dl = l_d0[l_sym] if l_state >= l_s0[l_sym] else l_d1[l_sym]
        lmd_out.push(nb_l, l_state & ((1 << nb_l) - 1))
        l_state = dl + (l_state >> nb_l)

        lmd_out.flush()

    lmd_payload, lmd_bits = lmd_out.finish()

    freq_bytes = _encode_v2_freq_table(l_freq + m_freq + d_freq + literal_freq)
    header_size = 32 + len(freq_bytes)

    if header_size + len(lit_payload) + len(lmd_payload) >= 8 + n_raw_bytes:
        raw_out = bytearray()
        _emit_uncompressed_blocks(
            raw_out, src[block_raw_start : block_raw_start + n_raw_bytes]
        )
        return bytes(raw_out)

    v0 = (
        n_literals
        | (len(lit_payload) << 20)
        | (n_matches << 40)
        | ((7 + literal_bits) << 60)
    )
    v1 = (
        state0
        | (state1 << 10)
        | (state2 << 20)
        | (state3 << 30)
        | (len(lmd_payload) << 40)
        | ((7 + lmd_bits) << 60)
    )
    v2 = header_size | (l_state << 32) | (m_state << 42) | (d_state << 52)

    prefix = _V2_PREFIX_STRUCT.pack(_MAGIC_COMPRESSED_V2, n_raw_bytes, v0, v1, v2)
    return prefix + freq_bytes + lit_payload + lmd_payload


def _encode_lzfse(src: bytes) -> bytes:
    """Compress src (>= 4096 bytes) into LZFSE v2 / raw blocks + EOS."""
    src_len = len(src)
    out = bytearray()

    literals = bytearray()
    l_values: list[int] = []
    m_values: list[int] = []
    d_values: list[int] = []
    block_raw_start = 0
    src_literal = 0
    block_has_match = False

    def flush_block() -> None:
        nonlocal block_raw_start, block_has_match
        if literals or l_values:
            out.extend(
                _encode_lzfse_block(
                    src, block_raw_start, literals, l_values, m_values, d_values
                )
            )
            literals.clear()
            l_values.clear()
            m_values.clear()
            d_values.clear()
            block_raw_start = src_literal
            block_has_match = False

    def push_match(m_pos: int, m_ref: int, m_len: int) -> None:
        nonlocal src_literal, block_has_match
        lit_len = m_pos - src_literal
        dist = m_pos - m_ref

        parts: list[tuple[int, int, int]] = []
        rem_l = lit_len
        while rem_l > _MAX_L_VALUE:
            parts.append((_MAX_L_VALUE, 0, 1))
            rem_l -= _MAX_L_VALUE

        rem_m = m_len
        cur_l = rem_l
        while rem_m > _MAX_M_VALUE:
            parts.append((cur_l, _MAX_M_VALUE, dist))
            cur_l = 0
            rem_m -= _MAX_M_VALUE

        if cur_l > 0 or rem_m > 0:
            parts.append((cur_l, rem_m, dist))

        if (
            len(l_values) + len(parts) + 8 > _MATCHES_PER_BLOCK
            or len(literals) + lit_len + 16 > _LITERALS_PER_BLOCK
        ):
            flush_block()

        if lit_len:
            literals.extend(src[src_literal:m_pos])
        for lp, mp, dp in parts:
            l_values.append(lp)
            m_values.append(mp)
            d_values.append(dp)
        if m_len > 0:
            block_has_match = True
        src_literal = m_pos + m_len

    def push_literals(count: int) -> None:
        while count > 0:
            chunk = _MAX_L_VALUE if count > _MAX_L_VALUE else count
            push_match(src_literal + chunk, src_literal + chunk - 1, 0)
            count -= chunk

    table: dict[int, list[int]] = {}
    table_get = table.get
    unpack_u32 = _U32_STRUCT.unpack_from
    pending: tuple[int, int, int] | None = None
    pos = 0
    encode_end = src_len - 4
    miss_streak = 0
    skip_counter = 0

    while pos <= encode_end:
        key = unpack_u32(src, pos)[0]
        refs = table_get(key)

        best_len = 0
        best_ref = 0
        if refs is not None:
            max_len = src_len - pos
            if max_len > _MAX_MATCH_LENGTH:
                max_len = _MAX_MATCH_LENGTH
            for ref in refs:
                if pos - ref > _MAX_D_VALUE:
                    continue
                length = 4
                while (
                    length + 64 <= max_len
                    and src[ref + length : ref + length + 64]
                    == src[pos + length : pos + length + 64]
                ):
                    length += 64
                while (
                    length + 8 <= max_len
                    and src[ref + length : ref + length + 8]
                    == src[pos + length : pos + length + 8]
                ):
                    length += 8
                while length < max_len and src[ref + length] == src[pos + length]:
                    length += 1
                if length > best_len:
                    best_len = length
                    best_ref = ref

        if refs is None:
            if len(table) >= 65536:
                table.clear()
            table[key] = [pos]
        else:
            refs.insert(0, pos)
            if len(refs) > 4:
                del refs[4:]

        if best_len == 0:
            if pending is None:
                skip_counter += 1
                step = 1 + (skip_counter >> 5)
                if step > 4:
                    step = 4
            else:
                step = 1
            miss_streak += step
            if pending is None and miss_streak >= _RAW_ABORT_THRESHOLD:
                if block_has_match:
                    flush_block()
                else:
                    literals.clear()
                    l_values.clear()
                    m_values.clear()
                    d_values.clear()
                    src_literal = block_raw_start

                probe = pos + step
                found_pos = -1
                while probe <= encode_end:
                    pkey = unpack_u32(src, probe)[0]
                    prefs = table_get(pkey)
                    if prefs is not None:
                        if any(probe - r <= _MAX_D_VALUE for r in prefs):
                            found_pos = probe
                            break
                        prefs.insert(0, probe)
                        if len(prefs) > 4:
                            del prefs[4:]
                    else:
                        if len(table) >= 65536:
                            table.clear()
                        table[pkey] = [probe]
                    probe += _RAW_PROBE_STEP

                if found_pos < 0:
                    _emit_uncompressed_blocks(out, src[block_raw_start:src_len])
                    block_raw_start = src_literal = pos = src_len
                    break
                _emit_uncompressed_blocks(out, src[block_raw_start:found_pos])
                block_raw_start = src_literal = found_pos
                pos = found_pos
                miss_streak = 0
                skip_counter = 0
                continue

            if pos - src_literal > 8 * _MAX_L_VALUE:
                if pending is not None:
                    push_match(*pending)
                    pending = None
                    skip_counter = 0
                    pos = max(pos + 1, src_literal)
                    continue
                push_literals(_MAX_L_VALUE)
            pos += step
            continue

        miss_streak = 0
        skip_counter = 0
        m_pos = pos
        m_ref = best_ref
        while m_pos > src_literal and m_ref > 0 and src[m_ref - 1] == src[m_pos - 1]:
            m_pos -= 1
            m_ref -= 1
        m_len = best_len + (pos - m_pos)

        if m_len >= _GOOD_MATCH:
            if pending is not None and pending[0] + pending[2] <= m_pos:
                push_match(*pending)
            push_match(m_pos, m_ref, m_len)
            pending = None
            pos = max(pos + 1, src_literal)
        elif pending is None:
            pending = (m_pos, m_ref, m_len)
            pos += 1
        elif pending[0] + pending[2] <= m_pos:
            push_match(*pending)
            pending = (m_pos, m_ref, m_len)
            pos += 1
        else:
            best = (m_pos, m_ref, m_len) if m_len > pending[2] else pending
            push_match(*best)
            pending = None
            pos = max(pos + 1, src_literal)

    if pending is not None:
        push_match(*pending)

    if src_literal < src_len:
        push_literals(src_len - src_literal)

    flush_block()
    out.extend(struct.pack("<I", _MAGIC_ENDOFSTREAM))
    return bytes(out)


def compress(data: BufferLike) -> bytes:
    """Compress data using LZFSE and return the encoded bytes."""
    mv = as_byte_view(data)
    src = mv.tobytes()
    src_len = len(src)

    if src_len == 0:
        return struct.pack("<I", _MAGIC_ENDOFSTREAM)

    if src_len < _LZVN_MIN_SRC_SIZE:
        out = bytearray()
        _emit_uncompressed_blocks(out, src)
        out.extend(struct.pack("<I", _MAGIC_ENDOFSTREAM))
        return bytes(out)

    if src_len < _LZVN_THRESHOLD:
        lzvn_payload = encode_lzvn(src)
        if 0 < len(lzvn_payload) < src_len - 4:
            return (
                struct.pack("<III", _MAGIC_COMPRESSED_LZVN, src_len, len(lzvn_payload))
                + lzvn_payload
                + struct.pack("<I", _MAGIC_ENDOFSTREAM)
            )
        out = bytearray()
        _emit_uncompressed_blocks(out, src)
        out.extend(struct.pack("<I", _MAGIC_ENDOFSTREAM))
        return bytes(out)

    return _encode_lzfse(src)
