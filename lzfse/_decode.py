"""Core LZFSE stream and block decoder."""

from __future__ import annotations

import struct
from collections.abc import Sequence

from ._fse import (
    BufferLike,
    FSEInStream,
    LZFSEError,
    as_byte_view,
    check_freq,
    init_decoder_table,
    init_value_decoder_table,
)
from ._lzvn import copy_match, decode_lzvn

_MAGIC_ENDOFSTREAM = 0x24787662  # bvx$
_MAGIC_UNCOMPRESSED = 0x2D787662  # bvx-
_MAGIC_COMPRESSED_V1 = 0x31787662  # bvx1
_MAGIC_COMPRESSED_V2 = 0x32787662  # bvx2
_MAGIC_COMPRESSED_LZVN = 0x6E787662  # bvxn

_L_SYMBOLS = 20
_M_SYMBOLS = 20
_D_SYMBOLS = 64
_LITERAL_SYMBOLS = 256
_TOTAL_FREQ_SYMBOLS = _L_SYMBOLS + _M_SYMBOLS + _D_SYMBOLS + _LITERAL_SYMBOLS

_L_STATES = 64
_M_STATES = 64
_D_STATES = 256
_LITERAL_STATES = 1024

_MATCHES_PER_BLOCK = 10000
_LITERALS_PER_BLOCK = 4 * _MATCHES_PER_BLOCK

_L_EXTRA_BITS = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 3, 5, 8)
_L_BASE_VALUE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 20, 28, 60)

_M_EXTRA_BITS = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 5, 8, 11)
_M_BASE_VALUE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 24, 56, 312)

_D_EXTRA_BITS = (
    0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3,
    4, 4, 4, 4, 5, 5, 5, 5, 6, 6, 6, 6, 7, 7, 7, 7,
    8, 8, 8, 8, 9, 9, 9, 9, 10, 10, 10, 10, 11, 11, 11, 11,
    12, 12, 12, 12, 13, 13, 13, 13, 14, 14, 14, 14, 15, 15, 15, 15,
)
_D_BASE_VALUE = (
    0, 1, 2, 3, 4, 6, 8, 10, 12, 16,
    20, 24, 28, 36, 44, 52, 60, 76, 92, 108,
    124, 156, 188, 220, 252, 316, 380, 444, 508, 636,
    764, 892, 1020, 1276, 1532, 1788, 2044, 2556, 3068, 3580,
    4092, 5116, 6140, 7164, 8188, 10236, 12284, 14332, 16380, 20476,
    24572, 28668, 32764, 40956, 49148, 57340, 65532, 81916, 98300, 114684,
    131068, 163836, 196604, 229372,
)

_FREQ_NBITS = (
    2, 3, 2, 5, 2, 3, 2, 8, 2, 3, 2, 5, 2, 3, 2, 14,
    2, 3, 2, 5, 2, 3, 2, 8, 2, 3, 2, 5, 2, 3, 2, 14,
)
_FREQ_VALUE = (
    0, 2, 1, 4, 0, 3, 1, -1, 0, 2, 1, 5, 0, 3, 1, -1,
    0, 2, 1, 6, 0, 3, 1, -1, 0, 2, 1, 7, 0, 3, 1, -1,
)

_V1_PREFIX_STRUCT = struct.Struct("<7I")
_V1_HEADER_STRUCT = struct.Struct("<7Ii4Hi3H20H20H64H256H2x")
_V2_PREFIX_STRUCT = struct.Struct("<IIQQQ")


def _parse_v1_header(
    src: BufferLike, pos: int, src_len: int
) -> tuple[
    int,
    int,
    int,
    int,
    int,
    int,
    tuple[int, int, int, int],
    int,
    int,
    int,
    int,
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    int,
]:
    header_size = _V1_HEADER_STRUCT.size
    if pos + header_size > src_len:
        raise LZFSEError("Truncated LZFSE v1 block header")
    fields = _V1_HEADER_STRUCT.unpack_from(src, pos)
    # 0: magic, 1: n_raw_bytes, 2: n_payload_bytes
    n_raw_bytes = fields[1]
    n_literals = fields[3]
    n_matches = fields[4]
    n_literal_payload_bytes = fields[5]
    n_lmd_payload_bytes = fields[6]
    literal_bits = fields[7]
    literal_state = (fields[8], fields[9], fields[10], fields[11])
    lmd_bits = fields[12]
    l_state = fields[13]
    m_state = fields[14]
    d_state = fields[15]
    l_freq = fields[16:36]
    m_freq = fields[36:56]
    d_freq = fields[56:120]
    literal_freq = fields[120:376]
    return (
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
    )


def _parse_v2_header(
    src: BufferLike, pos: int, src_len: int
) -> tuple[
    int,
    int,
    int,
    int,
    int,
    int,
    tuple[int, int, int, int],
    int,
    int,
    int,
    int,
    list[int],
    list[int],
    list[int],
    list[int],
    int,
]:
    prefix_size = _V2_PREFIX_STRUCT.size
    if pos + prefix_size > src_len:
        raise LZFSEError("Truncated LZFSE v2 block header")
    _, n_raw_bytes, v0, v1, v2 = _V2_PREFIX_STRUCT.unpack_from(src, pos)

    n_literals = v0 & 0xFFFFF
    n_literal_payload_bytes = (v0 >> 20) & 0xFFFFF
    n_matches = (v0 >> 40) & 0xFFFFF
    literal_bits = ((v0 >> 60) & 7) - 7

    literal_state = (
        v1 & 0x3FF,
        (v1 >> 10) & 0x3FF,
        (v1 >> 20) & 0x3FF,
        (v1 >> 30) & 0x3FF,
    )
    n_lmd_payload_bytes = (v1 >> 40) & 0xFFFFF
    lmd_bits = ((v1 >> 60) & 7) - 7

    header_size = v2 & 0xFFFFFFFF
    l_state = (v2 >> 32) & 0x3FF
    m_state = (v2 >> 42) & 0x3FF
    d_state = (v2 >> 52) & 0x3FF

    if header_size < prefix_size or pos + header_size > src_len:
        raise LZFSEError("Invalid or truncated LZFSE v2 block header")

    freqs = [0] * _TOTAL_FREQ_SYMBOLS
    fp = pos + prefix_size
    freq_end = pos + header_size

    if fp != freq_end:
        accum = 0
        accum_nbits = 0
        for i in range(_TOTAL_FREQ_SYMBOLS):
            while fp < freq_end and accum_nbits + 8 <= 32:
                accum |= src[fp] << accum_nbits
                accum_nbits += 8
                fp += 1

            b = accum & 31
            nbits = _FREQ_NBITS[b]
            if nbits > accum_nbits:
                raise LZFSEError("Truncated frequency table in LZFSE v2 header")

            if nbits == 8:
                val = 8 + ((accum >> 4) & 0xF)
            elif nbits == 14:
                val = 24 + ((accum >> 4) & 0x3FF)
            else:
                val = _FREQ_VALUE[b]

            freqs[i] = val
            accum >>= nbits
            accum_nbits -= nbits

        if accum_nbits >= 8 or fp != freq_end:
            raise LZFSEError("Trailing data in LZFSE v2 frequency table")

    l_freq = freqs[0:20]
    m_freq = freqs[20:40]
    d_freq = freqs[40:104]
    literal_freq = freqs[104:360]

    return (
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
    )


def _validate_lzfse_header(
    n_literals: int,
    n_matches: int,
    literal_state: tuple[int, int, int, int],
    l_state: int,
    m_state: int,
    d_state: int,
    l_freq: Sequence[int],
    m_freq: Sequence[int],
    d_freq: Sequence[int],
    literal_freq: Sequence[int],
) -> None:
    if (
        n_literals > _LITERALS_PER_BLOCK
        or n_matches > _MATCHES_PER_BLOCK
        or literal_state[0] >= _LITERAL_STATES
        or literal_state[1] >= _LITERAL_STATES
        or literal_state[2] >= _LITERAL_STATES
        or literal_state[3] >= _LITERAL_STATES
        or l_state >= _L_STATES
        or m_state >= _M_STATES
        or d_state >= _D_STATES
        or not check_freq(l_freq, _L_STATES)
        or not check_freq(m_freq, _M_STATES)
        or not check_freq(d_freq, _D_STATES)
        or not check_freq(literal_freq, _LITERAL_STATES)
    ):
        raise LZFSEError("Invalid LZFSE block header parameters")


def _decode_lzfse_block(
    src: BufferLike,
    pos: int,
    src_len: int,
    dst: bytearray,
    is_v2: bool,
    *,
    max_dst_len: int | None = None,
) -> int:
    start_len = len(dst)
    if is_v2:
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
        ) = _parse_v2_header(src, pos, src_len)
    else:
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
        ) = _parse_v1_header(src, pos, src_len)

    lit_start = pos + header_size
    lit_end = lit_start + n_literal_payload_bytes
    lmd_start = lit_end
    lmd_end = lmd_start + n_lmd_payload_bytes

    if lmd_end > src_len:
        raise LZFSEError("Truncated LZFSE block payload")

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

    lit_k, lit_sym, lit_delta = init_decoder_table(_LITERAL_STATES, literal_freq)
    l_tbits, l_vbits, l_vmask, l_delta, l_vbase = init_value_decoder_table(
        _L_STATES, l_freq, _L_EXTRA_BITS, _L_BASE_VALUE
    )
    m_tbits, m_vbits, m_vmask, m_delta, m_vbase = init_value_decoder_table(
        _M_STATES, m_freq, _M_EXTRA_BITS, _M_BASE_VALUE
    )
    d_tbits, d_vbits, d_vmask, d_delta, d_vbase = init_value_decoder_table(
        _D_STATES, d_freq, _D_EXTRA_BITS, _D_BASE_VALUE
    )

    from_bytes = int.from_bytes

    # Decode literals (4 interleaved FSE streams reading backwards from lit_end)
    literals = bytearray((n_literals + 3) & ~3)
    if n_literals:
        lit_stream = FSEInStream(src, lit_end, lit_start, literal_bits)
        f_pos = lit_stream.pos
        f_start = lit_stream.buf_start
        accum = lit_stream.accum
        accum_nbits = lit_stream.accum_nbits
        rem_bits = lit_stream.remaining_bits
        state0, state1, state2, state3 = literal_state

        for i in range(0, n_literals, 4):
            if accum_nbits < 56:
                nbits = (63 - accum_nbits) & -8
                nbytes = nbits >> 3
                avail = f_pos - f_start
                if avail >= nbytes:
                    new_pos = f_pos - nbytes
                    accum = (accum << nbits) | from_bytes(
                        src[new_pos:f_pos], "little"
                    )
                    f_pos = new_pos
                elif avail:
                    accum = (accum << nbits) | (
                        from_bytes(src[f_start:f_pos], "little")
                        << (8 * (nbytes - avail))
                    )
                    f_pos = f_start
                else:
                    accum <<= nbits
                accum_nbits += nbits

            k = lit_k[state0]
            literals[i] = lit_sym[state0]
            if k:
                if k > accum_nbits or k > rem_bits:
                    raise LZFSEError("FSE bit underflow")
                accum_nbits -= k
                rem_bits -= k
                bits = accum >> accum_nbits
                accum ^= bits << accum_nbits
                state0 = lit_delta[state0] + bits
            else:
                state0 = lit_delta[state0]

            k = lit_k[state1]
            literals[i + 1] = lit_sym[state1]
            if k:
                if k > accum_nbits or k > rem_bits:
                    raise LZFSEError("FSE bit underflow")
                accum_nbits -= k
                rem_bits -= k
                bits = accum >> accum_nbits
                accum ^= bits << accum_nbits
                state1 = lit_delta[state1] + bits
            else:
                state1 = lit_delta[state1]

            k = lit_k[state2]
            literals[i + 2] = lit_sym[state2]
            if k:
                if k > accum_nbits or k > rem_bits:
                    raise LZFSEError("FSE bit underflow")
                accum_nbits -= k
                rem_bits -= k
                bits = accum >> accum_nbits
                accum ^= bits << accum_nbits
                state2 = lit_delta[state2] + bits
            else:
                state2 = lit_delta[state2]

            k = lit_k[state3]
            literals[i + 3] = lit_sym[state3]
            if k:
                if k > accum_nbits or k > rem_bits:
                    raise LZFSEError("FSE bit underflow")
                accum_nbits -= k
                rem_bits -= k
                bits = accum >> accum_nbits
                accum ^= bits << accum_nbits
                state3 = lit_delta[state3] + bits
            else:
                state3 = lit_delta[state3]

    # Decode L, M, D triplets and emit output
    if n_matches:
        lmd_stream = FSEInStream(
            src, lmd_end, lmd_start, lmd_bits, leading_pad_bytes=8
        )
        f_pos = lmd_stream.pos
        f_start = lmd_stream.buf_start
        accum = lmd_stream.accum
        accum_nbits = lmd_stream.accum_nbits
        rem_bits = lmd_stream.remaining_bits
        dst_extend = dst.extend
        _copy_match = copy_match

        lit_pos = 0
        lit_limit = len(literals)
        d_val = -1

        with memoryview(literals) as lit_view:
            for _ in range(n_matches):
                if accum_nbits < 56:
                    nbits = (63 - accum_nbits) & -8
                    nbytes = nbits >> 3
                    avail = f_pos - f_start
                    if avail >= nbytes:
                        new_pos = f_pos - nbytes
                        accum = (accum << nbits) | from_bytes(
                            src[new_pos:f_pos], "little"
                        )
                        f_pos = new_pos
                    elif avail:
                        accum = (accum << nbits) | (
                            from_bytes(src[f_start:f_pos], "little")
                            << (8 * (nbytes - avail))
                        )
                        f_pos = f_start
                    else:
                        accum <<= nbits
                    accum_nbits += nbits

                tb = l_tbits[l_state]
                if tb:
                    if tb > accum_nbits or tb > rem_bits:
                        raise LZFSEError("FSE bit underflow")
                    accum_nbits -= tb
                    rem_bits -= tb
                    bits = accum >> accum_nbits
                    accum ^= bits << accum_nbits
                else:
                    bits = 0
                l_val = l_vbase[l_state] + (bits & l_vmask[l_state])
                l_state = l_delta[l_state] + (bits >> l_vbits[l_state])

                if lit_pos + l_val > lit_limit:
                    raise LZFSEError("Literal length exceeds decoded literals buffer")

                tb = m_tbits[m_state]
                if tb:
                    if tb > accum_nbits or tb > rem_bits:
                        raise LZFSEError("FSE bit underflow")
                    accum_nbits -= tb
                    rem_bits -= tb
                    bits = accum >> accum_nbits
                    accum ^= bits << accum_nbits
                else:
                    bits = 0
                m_val = m_vbase[m_state] + (bits & m_vmask[m_state])
                m_state = m_delta[m_state] + (bits >> m_vbits[m_state])

                tb = d_tbits[d_state]
                if tb:
                    if tb > accum_nbits or tb > rem_bits:
                        raise LZFSEError("FSE bit underflow")
                    accum_nbits -= tb
                    rem_bits -= tb
                    bits = accum >> accum_nbits
                    accum ^= bits << accum_nbits
                else:
                    bits = 0
                new_d = d_vbase[d_state] + (bits & d_vmask[d_state])
                d_state = d_delta[d_state] + (bits >> d_vbits[d_state])
                if new_d:
                    d_val = new_d

                if d_val <= 0 or d_val > len(dst) + l_val:
                    raise LZFSEError("Invalid match distance in LZFSE block")

                if l_val:
                    if max_dst_len is not None and len(dst) + l_val >= max_dst_len:
                        dst_extend(lit_view[lit_pos : lit_pos + (max_dst_len - len(dst))])
                        return lmd_end
                    dst_extend(lit_view[lit_pos : lit_pos + l_val])
                    lit_pos += l_val

                if m_val:
                    if max_dst_len is not None and len(dst) + m_val >= max_dst_len:
                        _copy_match(dst, d_val, max_dst_len - len(dst))
                        return lmd_end
                    _copy_match(dst, d_val, m_val)

    decoded_len = len(dst) - start_len
    if decoded_len != n_raw_bytes:
        raise LZFSEError(
            f"LZFSE block raw size mismatch: decoded {decoded_len} bytes, "
            f"expected {n_raw_bytes}"
        )

    return lmd_end


def decompress(
    data: BufferLike,
    *,
    max_length: int | None = None,
) -> bytes:
    """Decompress LZFSE-encoded bytes and return the uncompressed payload.

    If ``max_length`` is given, stop once at least ``max_length`` bytes have
    been produced and return at most ``max_length`` bytes (``max_length=0``
    returns ``b""`` immediately without parsing the stream).

    When ``max_length=N`` returns exactly ``N`` bytes, the remainder of the
    stream is neither inspected nor validated: callers cannot tell from the
    return value alone whether the stream ended cleanly at ``N`` bytes, had
    more output truncated at the limit, or contains trailing corruption or a
    missing ``bvx$`` end-of-stream marker. Callers requiring full-stream
    integrity or completion validation should call ``decompress()`` without
    ``max_length`` or use ``LZFSEDecompressor`` with ``.finish()``.
    """
    if max_length is not None:
        if isinstance(max_length, bool) or not isinstance(max_length, int):
            raise TypeError("max_length must be an int or None")
        if max_length < 0:
            raise ValueError("max_length must be non-negative")

    src = as_byte_view(data)
    if max_length == 0:
        return b""

    src_len = len(src)
    pos = 0
    dst = bytearray()

    while True:
        if pos + 4 > src_len:
            raise LZFSEError("Truncated LZFSE stream (missing block magic)")

        magic = int.from_bytes(src[pos : pos + 4], "little")

        if magic == _MAGIC_ENDOFSTREAM:
            return bytes(dst)

        if magic == _MAGIC_UNCOMPRESSED:
            if pos + 8 > src_len:
                raise LZFSEError("Truncated uncompressed block header")
            n_raw = int.from_bytes(src[pos + 4 : pos + 8], "little")
            data_start = pos + 8
            if max_length is not None and len(dst) + n_raw >= max_length:
                need = max_length - len(dst)
                if data_start + need > src_len:
                    raise LZFSEError("Truncated uncompressed block payload")
                dst.extend(src[data_start : data_start + need])
                return bytes(dst)
            data_end = data_start + n_raw
            if data_end > src_len:
                raise LZFSEError("Truncated uncompressed block payload")
            dst.extend(src[data_start:data_end])
            pos = data_end

        elif magic == _MAGIC_COMPRESSED_LZVN:
            if pos + 12 > src_len:
                raise LZFSEError("Truncated LZVN block header")
            n_raw = int.from_bytes(src[pos + 4 : pos + 8], "little")
            n_payload = int.from_bytes(src[pos + 8 : pos + 12], "little")
            payload_start = pos + 12
            payload_end = payload_start + n_payload
            if max_length is not None and len(dst) + n_raw >= max_length:
                decode_lzvn(
                    src,
                    payload_start,
                    min(payload_end, src_len),
                    dst,
                    n_raw,
                    max_dst_len=max_length,
                )
                if len(dst) >= max_length:
                    return (
                        bytes(dst)
                        if len(dst) == max_length
                        else bytes(dst[:max_length])
                    )
            else:
                if payload_end > src_len:
                    raise LZFSEError("Truncated LZVN block payload")
                decode_lzvn(src, payload_start, payload_end, dst, n_raw)
            pos = payload_end

        elif magic in (_MAGIC_COMPRESSED_V1, _MAGIC_COMPRESSED_V2):
            pos = _decode_lzfse_block(
                src,
                pos,
                src_len,
                dst,
                is_v2=(magic == _MAGIC_COMPRESSED_V2),
                max_dst_len=max_length,
            )
            if max_length is not None and len(dst) >= max_length:
                return bytes(dst[:max_length])

        else:
            raise LZFSEError(f"Unknown LZFSE block magic: 0x{magic:08x}")
