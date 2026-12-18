"""Pure-Python LZFSE compression and decompression."""

from ._decode import decompress
from ._encode import compress
from ._fse import LZFSEError
from ._lzvn import lzvn_compress, lzvn_decompress

__all__ = [
    "LZFSEError",
    "compress",
    "decompress",
    "lzvn_compress",
    "lzvn_decompress",
]
