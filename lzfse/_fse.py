"""Finite State Entropy (FSE) bit-stream and decoder tables for LZFSE."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

BufferLike = Union[bytes, bytearray, memoryview]


def as_byte_view(data: BufferLike) -> memoryview:
    """Return a 1-D C-contiguous unsigned byte memoryview over a buffer-like object."""
    mv = memoryview(data)
    if mv.ndim != 1 or mv.format != "B" or not mv.c_contiguous:
        return memoryview(mv.tobytes())
    return mv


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

    __slots__ = (
        "buf",
        "pos",
        "buf_start",
        "accum",
        "accum_nbits",
        "remaining_bits",
    )

    def __init__(
        self,
        buf: BufferLike,
        buf_end: int,
        buf_start: int,
        nbits: int,
        *,
        leading_pad_bytes: int = 0,
        bit_count: int | None = None,
    ) -> None:
        buf_len = len(buf)
        if (
            buf_start < 0
            or buf_end < buf_start
            or buf_end > buf_len
            or leading_pad_bytes < 0
            or buf_end - buf_start < leading_pad_bytes
        ):
            raise LZFSEError("FSE input stream out of range")
        if nbits < -7 or nbits > 0:
            raise LZFSEError("Invalid FSE stream header bits")

        avail = buf_end - buf_start
        max_real_bits = 8 * (avail - leading_pad_bytes) + nbits
        if max_real_bits < 0:
            raise LZFSEError("Invalid FSE stream bit count")
        if bit_count is None:
            real_bits = max_real_bits
        else:
            if bit_count < 0 or bit_count > max_real_bits:
                raise LZFSEError("Invalid FSE stream bit count")
            real_bits = bit_count

        window = 8 if nbits else 7
        take = avail if avail < window else window
        pos = buf_end - take
        raw = int.from_bytes(buf[pos:buf_end], "little") if take else 0

        self.buf = buf
        self.buf_start = buf_start
        self.pos = pos
        self.accum = raw << (8 * (window - take))
        self.accum_nbits = (nbits + 64) if nbits else 56
        self.remaining_bits = real_bits

        if (
            self.accum_nbits < 56
            or self.accum_nbits >= 64
            or (self.accum >> self.accum_nbits) != 0
        ):
            raise LZFSEError("Invalid FSE stream header bits")

    def flush(self, buf_start: int | None = None) -> None:
        """Refill accumulator from buffer backwards to maintain 56..63 bits."""
        limit = self.buf_start if buf_start is None else buf_start
        if limit < self.buf_start:
            raise LZFSEError("FSE input stream underflow")
        nbits = (63 - self.accum_nbits) & -8
        nbytes = nbits >> 3
        if nbytes:
            if self.pos < limit:
                raise LZFSEError("FSE input stream underflow")
            avail = self.pos - limit
            if avail >= nbytes:
                new_pos = self.pos - nbytes
                incoming = int.from_bytes(self.buf[new_pos : self.pos], "little")
                self.pos = new_pos
                self.accum = (self.accum << nbits) | incoming
            elif buf_start is not None:
                raise LZFSEError("FSE input stream underflow")
            else:
                if avail:
                    incoming = int.from_bytes(self.buf[limit : self.pos], "little")
                    self.pos = limit
                    self.accum = (self.accum << nbits) | (
                        incoming << (8 * (nbytes - avail))
                    )
                else:
                    self.accum <<= nbits
            self.accum_nbits += nbits

    def pull(self, n: int) -> int:
        """Consume and return the top n bits from the accumulator."""
        if n == 0:
            return 0
        if n < 0 or n > self.accum_nbits or n > self.remaining_bits:
            raise LZFSEError("FSE bit underflow")
        self.accum_nbits -= n
        self.remaining_bits -= n
        result = self.accum >> self.accum_nbits
        self.accum &= (1 << self.accum_nbits) - 1
        return result


def normalize_freq(nstates: int, nsymbols: int, occ: Sequence[int]) -> list[int]:
    """Normalize symbol occurrence counts to a frequency table summing to nstates."""
    s_count = sum(occ[:nsymbols])
    highprec_step = 0 if s_count == 0 else ((1 << 31) // s_count)
    shift = 31 - nstates.bit_length()

    freq = [0] * nsymbols
    remaining = nstates
    max_freq = 0
    max_freq_sym = 0

    for i in range(nsymbols):
        ti = occ[i]
        f = (((ti * highprec_step) >> shift) + 1) >> 1
        if f == 0 and ti != 0:
            f = 1
        freq[i] = f
        remaining -= f
        if f > max_freq:
            max_freq = f
            max_freq_sym = i

    if -remaining < (max_freq >> 2):
        freq[max_freq_sym] += remaining
    else:
        overrun = -remaining
        for adj_shift in (3, 2, 1, 0):
            if overrun == 0:
                break
            for sym in range(nsymbols):
                if freq[sym] > 1:
                    n = (freq[sym] - 1) >> adj_shift
                    if n > overrun:
                        n = overrun
                    freq[sym] -= n
                    overrun -= n
                    if overrun == 0:
                        break

    return freq


def init_encoder_table(
    nstates: int, freq: Sequence[int]
) -> tuple[list[int], list[int], list[int], list[int]]:
    """Build FSE symbol encoder tables (s0, k, delta0, delta1) of length len(freq)."""
    nsymbols = len(freq)
    s0_tbl = [0] * nsymbols
    k_tbl = [0] * nsymbols
    delta0_tbl = [0] * nsymbols
    delta1_tbl = [0] * nsymbols

    n_bits = nstates.bit_length()
    offset = 0

    for sym, f in enumerate(freq):
        if f == 0:
            continue
        k = n_bits - f.bit_length()
        s0_tbl[sym] = (f << k) - nstates
        k_tbl[sym] = k
        delta0_tbl[sym] = offset - f + (nstates >> k)
        delta1_tbl[sym] = 0 if k == 0 else offset - f + (nstates >> (k - 1))
        offset += f

    return s0_tbl, k_tbl, delta0_tbl, delta1_tbl


class FSEOutStream:
    """64-bit FSE output bit-stream matching fse_out_stream64."""

    __slots__ = ("accum", "accum_nbits", "buf")

    def __init__(self, initial_bytes: bytes = b"") -> None:
        self.accum = 0
        self.accum_nbits = 0
        self.buf = bytearray(initial_bytes)

    def push(self, n: int, b: int) -> None:
        """Append n bits from b to the accumulator."""
        if n:
            self.accum |= b << self.accum_nbits
            self.accum_nbits += n

    def flush(self) -> None:
        """Write full bytes from the accumulator, leaving 0..7 bits."""
        nbytes = self.accum_nbits >> 3
        if nbytes:
            nbits = nbytes << 3
            self.buf.extend((self.accum & ((1 << nbits) - 1)).to_bytes(nbytes, "little"))
            self.accum >>= nbits
            self.accum_nbits -= nbits

    def finish(self) -> tuple[bytes, int]:
        """Flush remaining bits (padded with 0) and return (bytes, final_bits in [-7, 0])."""
        nbits = (self.accum_nbits + 7) & -8
        nbytes = nbits >> 3
        if nbytes:
            self.buf.extend(self.accum.to_bytes(nbytes, "little"))
        final_bits = self.accum_nbits - nbits
        self.accum = 0
        self.accum_nbits = final_bits
        return bytes(self.buf), final_bits
