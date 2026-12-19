"""LZVN block decoder and shared LZ match copy helper."""

from __future__ import annotations

from ._fse import BufferLike, LZFSEError, as_byte_view

_OPC_SML_D = 0
_OPC_MED_D = 1
_OPC_LRG_D = 2
_OPC_PRE_D = 3
_OPC_SML_M = 4
_OPC_LRG_M = 5
_OPC_SML_L = 6
_OPC_LRG_L = 7
_OPC_NOP = 8
_OPC_EOS = 9
_OPC_UDEF = 10


def _build_opc_table() -> tuple[int, ...]:
    table = [_OPC_UDEF] * 256
    for opc in range(256):
        hi = opc >> 4
        lo = opc & 0x0F
        if opc == 0x06:
            table[opc] = _OPC_EOS
        elif opc in (0x0E, 0x16):
            table[opc] = _OPC_NOP
        elif opc in (0x1E, 0x26, 0x2E, 0x36, 0x3E) or hi in (0x7, 0xD):
            table[opc] = _OPC_UDEF
        elif hi in (0xA, 0xB):
            table[opc] = _OPC_MED_D
        elif opc == 0xE0:
            table[opc] = _OPC_LRG_L
        elif hi == 0xE:
            table[opc] = _OPC_SML_L
        elif opc == 0xF0:
            table[opc] = _OPC_LRG_M
        elif hi == 0xF:
            table[opc] = _OPC_SML_M
        elif (opc & 7) == 6:
            table[opc] = _OPC_PRE_D
        elif (opc & 7) == 7:
            table[opc] = _OPC_LRG_D
        else:
            table[opc] = _OPC_SML_D
    return tuple(table)


_OPC_TABLE = _build_opc_table()


def copy_match(dst: bytearray, distance: int, length: int) -> None:
    """Copy an LZ match of length bytes from distance bytes back, handling overlap."""
    if length == 0:
        return
    if distance <= 0 or distance > len(dst):
        raise LZFSEError("Invalid match distance")
    if distance >= length:
        start = len(dst) - distance
        dst.extend(dst[start : start + length])
    elif distance == 1:
        dst.extend(dst[-1:] * length)
    else:
        pattern = dst[-distance:]
        q, r = divmod(length, distance)
        dst.extend(pattern * q)
        if r:
            dst.extend(pattern[:r])


def decode_lzvn(
    src: BufferLike,
    src_start: int,
    src_end: int,
    dst: bytearray,
    n_raw_bytes: int | None,
    *,
    max_dst_len: int | None = None,
) -> None:
    """Decode an LZVN-compressed block or raw stream from src[src_start:src_end] into dst."""
    if src_start >= src_end or (n_raw_bytes is not None and n_raw_bytes == 0):
        raise LZFSEError("Invalid empty LZVN block")
    if max_dst_len is not None and len(dst) >= max_dst_len:
        return

    dst_limit = None if n_raw_bytes is None else len(dst) + n_raw_bytes
    p = src_start
    d = 0
    end_of_stream = False
    opc_table = _OPC_TABLE

    while p < src_end:
        opc = src[p]
        rem = src_end - p
        kind = opc_table[opc]

        if kind <= _OPC_PRE_D:
            if kind == _OPC_SML_D:
                lit_len = (opc >> 6) & 3
                match_len = ((opc >> 3) & 7) + 3
                if rem <= 2 + lit_len:
                    raise LZFSEError("Truncated LZVN small-distance instruction")
                d = ((opc & 7) << 8) | src[p + 1]
                p += 2
            elif kind == _OPC_MED_D:
                lit_len = (opc >> 3) & 3
                if rem <= 3 + lit_len:
                    raise LZFSEError("Truncated LZVN medium-distance instruction")
                opc23 = src[p + 1] | (src[p + 2] << 8)
                match_len = (((opc & 7) << 2) | (opc23 & 3)) + 3
                d = opc23 >> 2
                p += 3
            elif kind == _OPC_LRG_D:
                lit_len = (opc >> 6) & 3
                match_len = ((opc >> 3) & 7) + 3
                if rem <= 3 + lit_len:
                    raise LZFSEError("Truncated LZVN large-distance instruction")
                d = src[p + 1] | (src[p + 2] << 8)
                p += 3
            else:
                lit_len = (opc >> 6) & 3
                match_len = ((opc >> 3) & 7) + 3
                if rem <= 1 + lit_len:
                    raise LZFSEError("Truncated LZVN previous-distance instruction")
                p += 1

            if lit_len:
                if dst_limit is not None and len(dst) + lit_len > dst_limit:
                    raise LZFSEError("LZVN literal exceeds block raw byte count")
                if max_dst_len is not None and len(dst) + lit_len >= max_dst_len:
                    dst.extend(src[p : p + (max_dst_len - len(dst))])
                    return
                dst.extend(src[p : p + lit_len])
                p += lit_len
            if (
                d <= 0
                or d > len(dst)
                or (dst_limit is not None and len(dst) + match_len > dst_limit)
            ):
                raise LZFSEError("LZVN match out of bounds")
            if max_dst_len is not None and len(dst) + match_len >= max_dst_len:
                copy_match(dst, d, max_dst_len - len(dst))
                return
            copy_match(dst, d, match_len)

        elif kind == _OPC_SML_M:
            if rem <= 1:
                raise LZFSEError("Truncated LZVN small-match instruction")
            match_len = opc & 0x0F
            p += 1
            if (
                d <= 0
                or d > len(dst)
                or (dst_limit is not None and len(dst) + match_len > dst_limit)
            ):
                raise LZFSEError("LZVN match out of bounds")
            if max_dst_len is not None and len(dst) + match_len >= max_dst_len:
                copy_match(dst, d, max_dst_len - len(dst))
                return
            copy_match(dst, d, match_len)

        elif kind == _OPC_LRG_M:
            if rem <= 2:
                raise LZFSEError("Truncated LZVN large-match instruction")
            match_len = src[p + 1] + 16
            p += 2
            if (
                d <= 0
                or d > len(dst)
                or (dst_limit is not None and len(dst) + match_len > dst_limit)
            ):
                raise LZFSEError("LZVN match out of bounds")
            if max_dst_len is not None and len(dst) + match_len >= max_dst_len:
                copy_match(dst, d, max_dst_len - len(dst))
                return
            copy_match(dst, d, match_len)

        elif kind == _OPC_SML_L:
            lit_len = opc & 0x0F
            if rem <= 1 + lit_len:
                raise LZFSEError("Truncated LZVN small-literal instruction")
            if dst_limit is not None and len(dst) + lit_len > dst_limit:
                raise LZFSEError("LZVN literal exceeds block raw byte count")
            if max_dst_len is not None and len(dst) + lit_len >= max_dst_len:
                dst.extend(src[p + 1 : p + 1 + (max_dst_len - len(dst))])
                return
            dst.extend(src[p + 1 : p + 1 + lit_len])
            p += 1 + lit_len

        elif kind == _OPC_LRG_L:
            if rem <= 2:
                raise LZFSEError("Truncated LZVN large-literal instruction")
            lit_len = src[p + 1] + 16
            if rem <= 2 + lit_len:
                raise LZFSEError("Truncated LZVN large-literal instruction")
            if dst_limit is not None and len(dst) + lit_len > dst_limit:
                raise LZFSEError("LZVN literal exceeds block raw byte count")
            if max_dst_len is not None and len(dst) + lit_len >= max_dst_len:
                dst.extend(src[p + 2 : p + 2 + (max_dst_len - len(dst))])
                return
            dst.extend(src[p + 2 : p + 2 + lit_len])
            p += 2 + lit_len

        elif kind == _OPC_NOP:
            if rem <= 1:
                raise LZFSEError("Truncated LZVN nop instruction")
            p += 1

        elif kind == _OPC_EOS:
            if rem < 8:
                raise LZFSEError("Truncated LZVN end-of-stream instruction")
            p += 8
            end_of_stream = True
            break

        else:
            raise LZFSEError(f"Undefined LZVN opcode: 0x{opc:02x}")

    if (
        not end_of_stream
        or p != src_end
        or (dst_limit is not None and len(dst) != dst_limit)
    ):
        raise LZFSEError("Invalid LZVN block termination or byte count mismatch")


_LZVN_MAX_DISTANCE = 0xFFFF
_LZVN_MAX_LITERAL_BACKLOG = 400


def _emit_lzvn_literal(out: bytearray, src: bytes, p: int, lit_len: int) -> None:
    """Emit literal-only LZVN instructions for lit_len bytes starting at src[p]."""
    while lit_len > 15:
        x = 271 if lit_len > 271 else lit_len
        out.append(0xE0)
        out.append(x - 16)
        out.extend(src[p : p + x])
        p += x
        lit_len -= x
    if lit_len > 0:
        out.append(0xE0 + lit_len)
        out.extend(src[p : p + lit_len])


def _emit_lzvn_match(
    out: bytearray,
    src: bytes,
    p: int,
    lit_len: int,
    match_len: int,
    dist: int,
    d_prev: int,
) -> None:
    """Emit (lit_len, match_len, dist) LZVN instructions with match_len >= 3."""
    while lit_len > 15:
        x = 271 if lit_len > 271 else lit_len
        out.append(0xE0)
        out.append(x - 16)
        out.extend(src[p : p + x])
        p += x
        lit_len -= x
    if lit_len > 3:
        out.append(0xE0 + lit_len)
        out.extend(src[p : p + lit_len])
        p += lit_len
        lit_len = 0

    max_x = 10 - 2 * lit_len
    x = match_len if match_len <= max_x else max_x
    rem_m = match_len - x
    x_enc = x - 3

    if dist == d_prev:
        if lit_len == 0:
            out.append(0xF0 + x)
        else:
            out.append((lit_len << 6) | (x_enc << 3) | 6)
            out.extend(src[p : p + lit_len])
    elif dist < 0x600:
        out.append((lit_len << 6) | (x_enc << 3) | (dist >> 8))
        out.append(dist & 0xFF)
        if lit_len:
            out.extend(src[p : p + lit_len])
    elif dist >= 16384 or rem_m == 0 or x + rem_m > 34:
        out.append((lit_len << 6) | (x_enc << 3) | 7)
        out.append(dist & 0xFF)
        out.append((dist >> 8) & 0xFF)
        if lit_len:
            out.extend(src[p : p + lit_len])
    else:
        x_med = x_enc + rem_m
        rem_m = 0
        out.append(0xA0 | (lit_len << 3) | (x_med >> 2))
        opc23 = (dist << 2) | (x_med & 3)
        out.append(opc23 & 0xFF)
        out.append((opc23 >> 8) & 0xFF)
        if lit_len:
            out.extend(src[p : p + lit_len])

    while rem_m > 15:
        xm = 271 if rem_m > 271 else rem_m
        out.append(0xF0)
        out.append(xm - 16)
        rem_m -= xm
    if rem_m > 0:
        out.append(0xF0 + rem_m)


def _eval_lzvn_candidate(
    src: bytes,
    src_len: int,
    src_literal: int,
    ref: int,
    pos: int,
    is_prev: bool,
) -> tuple[int, int, int, int] | None:
    """Evaluate a 3+ byte LZVN match candidate, returning (m_begin, m_end, dist, gain)."""
    dist = pos - ref
    if dist <= 0 or dist > _LZVN_MAX_DISTANCE:
        return None
    if src[ref : ref + 3] != src[pos : pos + 3]:
        return None

    m_end = pos + 3
    ref_end = ref + 3
    while m_end + 32 <= src_len and src[ref_end : ref_end + 32] == src[m_end : m_end + 32]:
        m_end += 32
        ref_end += 32
    while m_end + 8 <= src_len and src[ref_end : ref_end + 8] == src[m_end : m_end + 8]:
        m_end += 8
        ref_end += 8
    while m_end < src_len and src[ref_end] == src[m_end]:
        m_end += 1
        ref_end += 1

    m_begin = pos
    while ref > 0 and m_begin > src_literal and src[ref - 1] == src[m_begin - 1]:
        ref -= 1
        m_begin -= 1

    m_len = m_end - m_begin
    if is_prev:
        gain = m_len - 1
    elif dist < 0x600:
        gain = m_len - 2
    else:
        gain = m_len - 3

    if gain <= 0:
        return None
    return m_begin, m_end, dist, gain


def encode_lzvn(src: bytes) -> bytes:
    """Compress src using LZVN and return the LZVN block payload (including EOS)."""
    src_len = len(src)
    out = bytearray()
    src_literal = 0
    d_prev = 0
    table: dict[bytes, list[int]] = {}
    pending: tuple[int, int, int, int] | None = None

    pos = 0
    while pos <= src_len - 3:
        key = src[pos : pos + 3]
        refs = table.get(key)

        incoming: tuple[int, int, int, int] | None = None
        if refs is not None:
            for ref in refs:
                cand = _eval_lzvn_candidate(src, src_len, src_literal, ref, pos, False)
                if cand is not None and (
                    incoming is None
                    or cand[3] > incoming[3]
                    or (cand[3] == incoming[3] and cand[1] > incoming[1] + 1)
                ):
                    incoming = cand

        if d_prev != 0 and pos >= d_prev:
            cand = _eval_lzvn_candidate(
                src, src_len, src_literal, pos - d_prev, pos, True
            )
            if cand is not None and (
                incoming is None
                or cand[3] > incoming[3]
                or (cand[3] == incoming[3] and cand[1] > incoming[1] + 1)
            ):
                incoming = cand

        if refs is None:
            if len(table) >= 65536:
                table.clear()
            table[key] = [pos]
        else:
            refs.insert(0, pos)
            if len(refs) > 4:
                del refs[4:]

        if incoming is None:
            if pos - src_literal >= _LZVN_MAX_LITERAL_BACKLOG:
                if pending is not None:
                    _emit_lzvn_match(
                        out,
                        src,
                        src_literal,
                        pending[0] - src_literal,
                        pending[1] - pending[0],
                        pending[2],
                        d_prev,
                    )
                    d_prev = pending[2]
                    src_literal = pending[1]
                    pending = None
                    pos = max(pos + 1, src_literal)
                    continue
                _emit_lzvn_literal(out, src, src_literal, 271)
                src_literal += 271
            pos += 1
            continue

        if pending is None:
            pending = incoming
            pos += 1
        elif pending[1] <= incoming[0]:
            _emit_lzvn_match(
                out,
                src,
                src_literal,
                pending[0] - src_literal,
                pending[1] - pending[0],
                pending[2],
                d_prev,
            )
            d_prev = pending[2]
            src_literal = pending[1]
            pending = incoming
            pos += 1
        else:
            best = incoming if incoming[3] > pending[3] else pending
            _emit_lzvn_match(
                out,
                src,
                src_literal,
                best[0] - src_literal,
                best[1] - best[0],
                best[2],
                d_prev,
            )
            d_prev = best[2]
            src_literal = best[1]
            pending = None
            pos = max(pos + 1, src_literal)

    if pending is not None:
        _emit_lzvn_match(
            out,
            src,
            src_literal,
            pending[0] - src_literal,
            pending[1] - pending[0],
            pending[2],
            d_prev,
        )
        src_literal = pending[1]

    if src_literal < src_len:
        _emit_lzvn_literal(out, src, src_literal, src_len - src_literal)

    out.extend(b"\x06\x00\x00\x00\x00\x00\x00\x00")
    return bytes(out)


def lzvn_compress(data: BufferLike) -> bytes:
    """Compress data into a standalone raw LZVN stream ending with EOS."""
    mv = as_byte_view(data)
    return encode_lzvn(mv.tobytes())


def lzvn_decompress(
    data: BufferLike,
    *,
    max_length: int | None = None,
) -> bytes:
    """Decompress a standalone raw LZVN stream and return the uncompressed bytes.

    If ``max_length`` is given, raise ``LZFSEError`` as soon as decompressed
    output exceeds ``max_length`` bytes.
    """
    if max_length is not None:
        if isinstance(max_length, bool) or not isinstance(max_length, int):
            raise TypeError("max_length must be an int or None")
        if max_length < 0:
            raise ValueError("max_length must be non-negative")
    mv = as_byte_view(data)
    dst = bytearray()
    decode_lzvn(
        mv,
        0,
        len(mv),
        dst,
        None,
        max_dst_len=None if max_length is None else max_length + 1,
    )
    if max_length is not None and len(dst) > max_length:
        raise LZFSEError("Decompressed output exceeds max_length")
    return bytes(dst)
