"""Pure-Python LZFSE compression and decompression."""

__version__ = "0.1.0"

from ._blocks import BlockInfo, iter_blocks
from ._decode import decompress
from ._encode import compress
from ._fse import LZFSEError
from ._lzvn import lzvn_compress, lzvn_decompress
from ._stream import (
    LZFSECompressor,
    LZFSEDecompressor,
    compress_file,
    compress_iter,
    compress_stream,
    decompress_file,
    decompress_iter,
    decompress_stream,
)

__all__ = [
    "BlockInfo",
    "LZFSECompressor",
    "LZFSEDecompressor",
    "LZFSEError",
    "compress",
    "compress_file",
    "compress_iter",
    "compress_stream",
    "decompress",
    "decompress_file",
    "decompress_iter",
    "decompress_stream",
    "iter_blocks",
    "lzvn_compress",
    "lzvn_decompress",
]
