"""Pure-Python LZFSE compression and decompression."""

from ._blocks import BlockInfo, iter_blocks
from ._decode import decompress
from ._encode import compress
from ._fse import LZFSEError
from ._lzvn import lzvn_compress, lzvn_decompress

__all__ = [
    "BlockInfo",
    "LZFSEError",
    "compress",
    "decompress",
    "iter_blocks",
    "lzvn_compress",
    "lzvn_decompress",
]
