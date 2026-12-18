"""Pure-Python LZFSE decompression."""

from ._decode import decompress
from ._fse import LZFSEError

__all__ = ["decompress", "LZFSEError"]
