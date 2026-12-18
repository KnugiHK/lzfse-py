"""Pure-Python LZFSE compression and decompression."""

from ._decode import decompress
from ._encode import compress
from ._fse import LZFSEError

__all__ = ["compress", "decompress", "LZFSEError"]
