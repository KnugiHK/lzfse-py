"""LZVN block decoder and shared LZ match copy helper."""

from __future__ import annotations

from ._fse import BufferLike, LZFSEError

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
    n_raw_bytes: int,
) -> None:
    """Decode an LZVN-compressed block from src[src_start:src_end] into dst."""
    if src_start >= src_end or n_raw_bytes == 0:
        raise LZFSEError("Invalid empty LZVN block")

    dst_limit = len(dst) + n_raw_bytes
    p = src_start
    d = 0
    end_of_stream = False
    opc_table = _OPC_TABLE

    while p < src_end:
        opc = src[p]
        rem = src_end - p
        kind = opc_table[opc]

        if kind == _OPC_SML_D:
            lit_len = (opc >> 6) & 3
            match_len = ((opc >> 3) & 7) + 3
            if rem <= 2 + lit_len:
                raise LZFSEError("Truncated LZVN small-distance instruction")
            d = ((opc & 7) << 8) | src[p + 1]
            p += 2
            if lit_len:
                if len(dst) + lit_len > dst_limit:
                    raise LZFSEError("LZVN literal exceeds block raw byte count")
                dst.extend(src[p : p + lit_len])
                p += lit_len
            if d <= 0 or d > len(dst) or len(dst) + match_len > dst_limit:
                raise LZFSEError("LZVN match out of bounds")
            copy_match(dst, d, match_len)

        elif kind == _OPC_MED_D:
            lit_len = (opc >> 3) & 3
            if rem <= 3 + lit_len:
                raise LZFSEError("Truncated LZVN medium-distance instruction")
            opc23 = src[p + 1] | (src[p + 2] << 8)
            match_len = (((opc & 7) << 2) | (opc23 & 3)) + 3
            d = opc23 >> 2
            p += 3
            if lit_len:
                if len(dst) + lit_len > dst_limit:
                    raise LZFSEError("LZVN literal exceeds block raw byte count")
                dst.extend(src[p : p + lit_len])
                p += lit_len
            if d <= 0 or d > len(dst) or len(dst) + match_len > dst_limit:
                raise LZFSEError("LZVN match out of bounds")
            copy_match(dst, d, match_len)

        elif kind == _OPC_LRG_D:
            lit_len = (opc >> 6) & 3
            match_len = ((opc >> 3) & 7) + 3
            if rem <= 3 + lit_len:
                raise LZFSEError("Truncated LZVN large-distance instruction")
            d = src[p + 1] | (src[p + 2] << 8)
            p += 3
            if lit_len:
                if len(dst) + lit_len > dst_limit:
                    raise LZFSEError("LZVN literal exceeds block raw byte count")
                dst.extend(src[p : p + lit_len])
                p += lit_len
            if d <= 0 or d > len(dst) or len(dst) + match_len > dst_limit:
                raise LZFSEError("LZVN match out of bounds")
            copy_match(dst, d, match_len)

        elif kind == _OPC_PRE_D:
            lit_len = (opc >> 6) & 3
            match_len = ((opc >> 3) & 7) + 3
            if rem <= 1 + lit_len:
                raise LZFSEError("Truncated LZVN previous-distance instruction")
            p += 1
            if lit_len:
                if len(dst) + lit_len > dst_limit:
                    raise LZFSEError("LZVN literal exceeds block raw byte count")
                dst.extend(src[p : p + lit_len])
                p += lit_len
            if d <= 0 or d > len(dst) or len(dst) + match_len > dst_limit:
                raise LZFSEError("LZVN match out of bounds")
            copy_match(dst, d, match_len)

        elif kind == _OPC_SML_M:
            if rem <= 1:
                raise LZFSEError("Truncated LZVN small-match instruction")
            match_len = opc & 0x0F
            p += 1
            if d <= 0 or d > len(dst) or len(dst) + match_len > dst_limit:
                raise LZFSEError("LZVN match out of bounds")
            copy_match(dst, d, match_len)

        elif kind == _OPC_LRG_M:
            if rem <= 2:
                raise LZFSEError("Truncated LZVN large-match instruction")
            match_len = src[p + 1] + 16
            p += 2
            if d <= 0 or d > len(dst) or len(dst) + match_len > dst_limit:
                raise LZFSEError("LZVN match out of bounds")
            copy_match(dst, d, match_len)

        elif kind == _OPC_SML_L:
            lit_len = opc & 0x0F
            if rem <= 1 + lit_len:
                raise LZFSEError("Truncated LZVN small-literal instruction")
            if len(dst) + lit_len > dst_limit:
                raise LZFSEError("LZVN literal exceeds block raw byte count")
            dst.extend(src[p + 1 : p + 1 + lit_len])
            p += 1 + lit_len

        elif kind == _OPC_LRG_L:
            if rem <= 2:
                raise LZFSEError("Truncated LZVN large-literal instruction")
            lit_len = src[p + 1] + 16
            if rem <= 2 + lit_len:
                raise LZFSEError("Truncated LZVN large-literal instruction")
            if len(dst) + lit_len > dst_limit:
                raise LZFSEError("LZVN literal exceeds block raw byte count")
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

    if not end_of_stream or p != src_end or len(dst) != dst_limit:
        raise LZFSEError("Invalid LZVN block termination or byte count mismatch")
