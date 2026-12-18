# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

### Added
- Incremental streaming API: `LZFSECompressor`, `LZFSEDecompressor`, `compress_iter`, and `decompress_iter`.
- Binary stream and file helpers: `compress_stream`, `decompress_stream`, `compress_file`, and `decompress_file`.
- Standalone raw LZVN API: `lzvn_compress` and `lzvn_decompress`.
- Bounded decompression via `decompress(data, max_length=...)`.
- Header-only block inspection via `iter_blocks` and `BlockInfo`.
- Pure-Python `lzfse.compress` emitting `bvx$`, `bvx-`, `bvxn` (LZVN), and `bvx2` (LZFSE v2) blocks.
- FSE frequency normalization (`normalize_freq`), encoder tables (`init_encoder_table`), and 64-bit `FSEOutStream`.
- LZVN encoder (`encode_lzvn`) and LZFSE v2 block encoder.

## [0.1.0] - 2026-12-19

### Added
- Pure-Python `lzfse.decompress` supporting `bvx$`, `bvx-`, `bvx1`, `bvx2`, and `bvxn` blocks.
- `LZFSEError` exception class (`ValueError` subclass) for malformed or truncated streams.
- PEP 561 `py.typed` marker and type annotations across the package.
- Smoke test fixture (`tests/fixtures/lzfse_block.bin`) and test suite.
