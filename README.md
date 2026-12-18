# lzfse-py

Pure-Python implementation of Apple's LZFSE decompression algorithm (`lzfse.decompress`).

## Features

- **Pure Python** — no C compiler, native extensions, or runtime dependencies.
- **Full block support** — decodes all LZFSE, LZVN, and raw block formats.
- **Cross-block matches** — preserves output history across block boundaries.
- **Flexible inputs** — accepts `bytes`, `bytearray`, and `memoryview`.
- **Typed** — ships with inline type annotations and a `py.typed` marker.

## Quick Start

```python
import lzfse

compressed = b"bvx-\x05\x00\x00\x00hellobvx$"
try:
    raw = lzfse.decompress(compressed)
except lzfse.LZFSEError as exc:
    print(f"Decompression failed: {exc}")
```

## Supported Blocks

| Magic | Format | Notes |
| --- | --- | --- |
| `bvx$` | End of stream | Terminates decoding |
| `bvx-` | Uncompressed | Copies raw payload bytes |
| `bvx1` | LZFSE v1 | Uncompressed FSE frequency tables |
| `bvx2` | LZFSE v2 | Bit-packed header & Huffman-coded tables |
| `bvxn` | LZVN | Fast LZ77-style compressed block |

## API

- `lzfse.decompress(data: bytes | bytearray | memoryview) -> bytes`
  Decompresses an LZFSE stream and returns the decoded `bytes`.
  Raises `TypeError` for non-buffer inputs and `LZFSEError` on invalid or truncated data.
- `lzfse.LZFSEError`
  `ValueError` subclass raised when a stream is malformed, corrupt, or truncated.

## Testing

```bash
# Run the smoke test against tests/fixtures/lzfse_block.bin
pytest -v -m smoke

# Run the full test suite
pytest -v
```

## Project Layout

```text
.
├── .github/
│   ├── ISSUE_TEMPLATE/
│   ├── workflows/ci.yml
│   └── PULL_REQUEST_TEMPLATE.md
├── lzfse/
│   ├── __init__.py
│   ├── _decode.py
│   ├── _fse.py
│   ├── _lzvn.py
│   └── py.typed
├── tests/
│   ├── fixtures/lzfse_block.bin
│   ├── test_lzfse.py
│   └── test_smoke.py
├── CHANGELOG.md
├── CONTRIBUTING.md
├── LICENSE
└── pyproject.toml
```

## Reference & License

- Algorithm & reference C implementation: https://github.com/lzfse/lzfse
- License: [BSD-3-Clause](LICENSE)
