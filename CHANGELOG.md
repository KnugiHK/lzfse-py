# Changelog

All notable changes to this project are documented in this file.

## [0.1.0] - 2026-12-19

### Added
- Pure-Python `lzfse.compress` emitting `bvx$`, `bvx-`, `bvxn` (LZVN), and `bvx2` (LZFSE v2) blocks.
- Pure-Python `lzfse.decompress` supporting `bvx$`, `bvx-`, `bvx1`, `bvx2`, and `bvxn` blocks, including bounded decompression via `max_length`.
- Incremental streaming API (`LZFSECompressor`, `LZFSEDecompressor`, `compress_iter`, and `decompress_iter`) with per-block emission and `max_length` bounds.
- Binary stream and file helpers (`compress_stream`, `decompress_stream`, `compress_file`, and `decompress_file`) with `max_length` enforcement and symlink-write refusal.
- Standalone raw LZVN API (`lzvn_compress` and `lzvn_decompress` with `max_length` bounds).
- Header-only block inspection via `iter_blocks` and `BlockInfo`.
- `LZFSEError` exception class (`ValueError` subclass) for malformed or truncated streams, and `lzfse.__version__`.
- FSE frequency normalization (`normalize_freq`), encoder/decoder tables, 64-bit FSE bitstreams, LZVN codec, and LZFSE v2 block encoder.
- Command-line interface (`lzfse-py` and `python -m lzfse`) with streaming I/O, `-o`/`--output`, `-f`/`--force`, `-V`/`--version`, `--max-output` (default 64 MiB cap), and symlink-write refusal.
- PEP 561 `py.typed` marker and type annotations across the package.
- Standalone benchmark script (`scripts/benchmark.py`), smoke test fixture (`tests/fixtures/lzfse_block.bin`), reference C interoperability setup script (`scripts/setup_reference_lzfse.sh`), and test suite.
