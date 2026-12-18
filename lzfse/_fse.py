"""Finite State Entropy (FSE) bit-stream and decoder tables for LZFSE."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

BufferLike = Union[bytes, bytearray, memoryview]


class LZFSEError(ValueError):
    """Raised when LZFSE compressed data is invalid or truncated."""


def check_freq(freq: Sequence[int], nstates: int) -> bool:
    """Return True if the sum of normalized frequencies does not exceed nstates."""
    return sum(freq) <= nstates


def init_decoder_table(
    nstates: int, freq: Sequence[int]
) -> tuple[list[int], list[int], list[int]]:
    """Build FSE symbol decoder tables (k, symbol, delta) of length nstates."""
    if sum(freq) > nstates:
        raise LZFSEError("FSE frequency table sum exceeds number of states")

    k_tbl = [0] * nstates
    sym_tbl = [0] * nstates
    delta_tbl = [0] * nstates

    n_bits = nstates.bit_length()
    idx = 0

    for sym, f in enumerate(freq):
        if f == 0:
            continue
        k = n_bits - f.bit_length()
        j0 = ((2 * nstates) >> k) - f
        for j in range(f):
            sym_tbl[idx] = sym
            if j < j0:
                k_tbl[idx] = k
                delta_tbl[idx] = ((f + j) << k) - nstates
            else:
                k_tbl[idx] = k - 1
                delta_tbl[idx] = (j - j0) << (k - 1)
            idx += 1

    return k_tbl, sym_tbl, delta_tbl


def init_value_decoder_table(
    nstates: int,
    freq: Sequence[int],
    symbol_vbits: Sequence[int],
    symbol_vbase: Sequence[int],
) -> tuple[list[int], list[int], list[int], list[int], list[int]]:
    """Build FSE value decoder tables for L, M, and D streams."""
    if sum(freq) > nstates:
        raise LZFSEError("FSE value frequency table sum exceeds number of states")

    total_bits_tbl = [0] * nstates
    value_bits_tbl = [0] * nstates
    value_mask_tbl = [0] * nstates
    delta_tbl = [0] * nstates
    vbase_tbl = [0] * nstates

    n_bits = nstates.bit_length()
    idx = 0

    for sym, f in enumerate(freq):
        if f == 0:
            continue
        k = n_bits - f.bit_length()
        j0 = ((2 * nstates) >> k) - f
        vb = symbol_vbits[sym]
        vm = (1 << vb) - 1
        vbase = symbol_vbase[sym]
        for j in range(f):
            value_bits_tbl[idx] = vb
            value_mask_tbl[idx] = vm
            vbase_tbl[idx] = vbase
            if j < j0:
                total_bits_tbl[idx] = k + vb
                delta_tbl[idx] = ((f + j) << k) - nstates
            else:
                total_bits_tbl[idx] = (k - 1) + vb
                delta_tbl[idx] = (j - j0) << (k - 1)
            idx += 1

    return total_bits_tbl, value_bits_tbl, value_mask_tbl, delta_tbl, vbase_tbl


class FSEInStream:
    """64-bit backward FSE input bit-stream matching fse_in_stream64."""

    __slots__ = ("buf", "pos", "buf_start", "accum", "accum_nbits")

    def __init__(
        self,
        buf: BufferLike,
        buf_end: int,
        buf_start: int,
        nbits: int,
    ) -> None:
        self.buf = buf
        self.buf_start = buf_start
        if nbits:
            if buf_end < buf_start + 8:
                raise LZFSEError("FSE input stream out of range")
            pos = buf_end - 8
            self.accum = int.from_bytes(buf[pos:buf_end], "little")
            self.accum_nbits = nbits + 64
        else:
            if buf_end < buf_start + 7:
                raise LZFSEError("FSE input stream out of range")
            pos = buf_end - 7
            self.accum = int.from_bytes(buf[pos:buf_end], "little")
            self.accum_nbits = 56
        self.pos = pos

        if (
            self.accum_nbits < 56
            or self.accum_nbits >= 64
            or (self.accum >> self.accum_nbits) != 0
        ):
            raise LZFSEError("Invalid FSE stream header bits")

    def flush(self, buf_start: int | None = None) -> None:
        """Refill accumulator from buffer backwards to maintain 56..63 bits."""
        limit = self.buf_start if buf_start is None else buf_start
        nbits = (63 - self.accum_nbits) & -8
        nbytes = nbits >> 3
        if nbytes:
            new_pos = self.pos - nbytes
            if new_pos < limit:
                raise LZFSEError("FSE input stream underflow")
            incoming = int.from_bytes(self.buf[new_pos : self.pos], "little")
            self.pos = new_pos
            self.accum = (self.accum << nbits) | incoming
            self.accum_nbits += nbits

    def pull(self, n: int) -> int:
        """Consume and return the top n bits from the accumulator."""
        if n < 0 or n > self.accum_nbits:
            raise LZFSEError("FSE bit underflow")
        self.accum_nbits -= n
        result = self.accum >> self.accum_nbits
        self.accum &= (1 << self.accum_nbits) - 1
        return result
