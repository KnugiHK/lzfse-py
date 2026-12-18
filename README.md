# lzfse-py

Pure-Python implementation of Apple's LZFSE compression and decompression algorithms (`lzfse.compress`, `lzfse.decompress`).

## Features

- **Pure Python** — no C compiler, native extensions, or runtime dependencies.
- **Full codec** — compresses (`bvx-`, `bvxn`, `bvx2`) and decompresses all LZFSE, LZVN, and raw block formats.
- **Cross-block matches** — preserves output history across block boundaries.
- **Flexible inputs** — accepts `bytes`, `bytearray`, and `memoryview`.
- **Typed** — ships with inline type annotations and a `py.typed` marker.

## Quick Start

```python
import lzfse

data = b"The quick brown fox jumps over the lazy dog. " * 100
compressed = lzfse.compress(data)

try:
    restored = lzfse.decompress(compressed)
except lzfse.LZFSEError as exc:
    print(f"Decompression failed: {exc}")
```

## CLI

```bash
# Compress `file` to `file.lzfse`
lzfse-py c file

# Decompress `file.lzfse` back to `file`
lzfse-py d file.lzfse

# Specify an explicit output path or overwrite an existing file
lzfse-py c file -o compressed.bin -f
lzfse-py d compressed.bin -o restored.bin

# Read from stdin / write to stdout using `-`
lzfse-py c - < file > file.lzfse
lzfse-py d - < file.lzfse > restored

# Or invoke as a Python module without installing scripts
python -m lzfse c file
```

## Supported Blocks

| Magic | Format | Support | Notes |
| --- | --- | --- | --- |
| `bvx$` | End of stream | Encode & Decode | Terminates the stream |
| `bvx-` | Uncompressed | Encode & Decode | Raw fallback for tiny or incompressible data |
| `bvx1` | LZFSE v1 | Decode | Uncompressed FSE frequency tables |
| `bvx2` | LZFSE v2 | Encode & Decode | Bit-packed header & Huffman-coded tables |
| `bvxn` | LZVN | Encode & Decode | Fast LZ77-style block for inputs < 4 KiB |

## API

- `lzfse.compress(data: bytes | bytearray | memoryview) -> bytes`
  Compresses `data` into an LZFSE stream and returns `bytes`. Raises `TypeError` for non-buffer inputs.
- `lzfse.decompress(data: bytes | bytearray | memoryview) -> bytes`
  Decompresses an LZFSE stream and returns `bytes`. Raises `TypeError` for non-buffer inputs and `LZFSEError` on invalid or truncated data.
- `lzfse.LZFSEError`
  `ValueError` subclass raised when a compressed stream is malformed, corrupt, or truncated.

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
│   ├── __main__.py
│   ├── _cli.py
│   ├── _decode.py
│   ├── _encode.py
│   ├── _fse.py
│   ├── _lzvn.py
│   └── py.typed
├── tests/
│   ├── fixtures/lzfse_block.bin
│   ├── test_cli.py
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
