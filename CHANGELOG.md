# Changelog

All notable changes to this project are documented in this file.

## [0.1.0] - 2026-12-19

### Added
- Pure-Python `lzfse.decompress` supporting `bvx$`, `bvx-`, `bvx1`, `bvx2`, and `bvxn` blocks.
- `LZFSEError` exception class (`ValueError` subclass) for malformed or truncated streams.
- PEP 561 `py.typed` marker and type annotations across the package.
- Smoke test fixture (`tests/fixtures/lzfse_block.bin`) and test suite.
