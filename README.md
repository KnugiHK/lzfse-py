# lzfse-py

Pure-Python implementation of Apple's LZFSE compression and decompression algorithms (`lzfse.compress`, `lzfse.decompress`).

## Features

- **Pure Python** — no C compiler, native extensions, or runtime dependencies.
- **Full codec** — compresses (`bvx-`, `bvxn`, `bvx2`) and decompresses all LZFSE, LZVN, and raw block formats.
- **Streaming & I/O** — incremental `LZFSECompressor`/`LZFSEDecompressor`, lazy iterators, stream/file helpers, and bounded decompression (`max_length`).
- **Standalone LZVN & block inspection** — raw `lzvn_compress`/`lzvn_decompress` and header-only `iter_blocks` (`BlockInfo`).
- **Cross-block matches** — preserves output history across block boundaries.
- **Flexible inputs** — accepts `bytes`, `bytearray`, and `memoryview`.
- **Typed** — ships with inline type annotations and a `py.typed` marker.

## Installation

Requires Python 3.11 or newer.

```bash
pip install lzfse-py
```

The distribution package name is `lzfse-py`, and the importable module name is `lzfse`.

## Quick Start

```python
import lzfse

data = b"The quick brown fox jumps over the lazy dog. " * 100
compressed = lzfse.compress(data)

try:
    restored = lzfse.decompress(compressed)
    prefix = lzfse.decompress(compressed, max_length=16)
except lzfse.LZFSEError as exc:
    print(f"Decompression failed: {exc}")

# Incremental streaming
with lzfse.LZFSECompressor(chunk_size=65536) as comp:
    streamed = comp.compress(data[:1000]) + comp.compress(data[1000:]) + comp.finish()

with lzfse.LZFSEDecompressor() as dec:
    decoded = dec.decompress(streamed[:32]) + dec.decompress(streamed[32:]) + dec.finish()

# Inspect blocks without decompressing payloads
for block in lzfse.iter_blocks(compressed):
    print(block.offset, block.magic, block.size, block.raw_size)

# Standalone raw LZVN stream
raw_lzvn = lzfse.lzvn_compress(data[:512])
assert lzfse.lzvn_decompress(raw_lzvn) == data[:512]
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

# Override the default 64 MiB decompression output cap (BYTES or 'unlimited')
lzfse-py d compressed.bin --max-output 1048576
lzfse-py d large.lzfse --max-output unlimited

# Read from stdin / write to stdout using `-`
lzfse-py c - < file > file.lzfse
lzfse-py d - < file.lzfse > restored

# Or invoke as a Python module without installing scripts
python -m lzfse c file

# Print the installed version
lzfse-py --version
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

### One-shot & Bounded

- `lzfse.compress(data: bytes | bytearray | memoryview) -> bytes`
  Compresses `data` into an LZFSE stream and returns `bytes`. Raises `TypeError` for non-buffer inputs.
- `lzfse.decompress(data: bytes | bytearray | memoryview, *, max_length: int | None = None) -> bytes`
  Decompresses an LZFSE stream and returns `bytes`. If `max_length` is set (`>= 0`), stops once `max_length` bytes are available and returns at most `max_length` bytes (`max_length=0` returns `b""` without parsing the stream). When `max_length=N` returns exactly `N` bytes, the remainder of the stream is not inspected or validated; callers requiring full-stream integrity or completion validation should call `decompress()` without `max_length` or use `LZFSEDecompressor` with `.finish()`. Raises `TypeError`/`ValueError` for invalid `max_length` or non-buffer inputs, and `LZFSEError` on invalid or truncated data encountered before the limit.
- `lzfse.LZFSEError`
  `ValueError` subclass raised when a compressed stream is malformed, corrupt, or truncated.

### Incremental Streaming & Iterators

- `lzfse.LZFSECompressor(*, chunk_size: int = 262144)`
  Incremental LZFSE compressor with `.compress(data) -> bytes`, `.finish() -> bytes`, and context manager support.
- `lzfse.LZFSEDecompressor(*, max_length: int | None = None)`
  Incremental LZFSE decompressor with `.decompress(data) -> bytes`, `.finish() -> bytes`, `.finished` property, and context manager support (preserves cross-block match history up to 262,139 bytes). If `max_length` is set (`>= 0`), raises `LZFSEError` as soon as cumulative decoded output exceeds `max_length` bytes (unlike one-shot `decompress()`, it never returns silently truncated data).
- `lzfse.compress_iter(chunks: Iterable[BufferLike], *, chunk_size: int = 262144) -> Iterator[bytes]`
  Lazily compresses an iterable of buffer-like chunks, yielding non-empty compressed chunks ending with `bvx$`.
- `lzfse.decompress_iter(chunks: Iterable[BufferLike], *, max_length: int | None = None) -> Iterator[bytes]`
  Lazily decompresses an iterable of LZFSE-encoded chunks, yielding decoded blocks incrementally and raising `LZFSEError` if `max_length` is exceeded.

### Stream & File Helpers

- `lzfse.compress_stream(reader: BinaryIO, writer: BinaryIO, *, chunk_size: int = 1 << 20) -> None`
- `lzfse.decompress_stream(reader: BinaryIO, writer: BinaryIO, *, chunk_size: int = 65536, max_length: int | None = None) -> None`
  Stream helpers reading from `reader` and writing incrementally to `writer` without closing or seeking either stream. `decompress_stream` emits one decoded block at a time and raises `LZFSEError` if decoded output exceeds `max_length`.
- `lzfse.compress_file(src: str | os.PathLike[str], dst: str | os.PathLike[str], *, chunk_size: int = 1 << 20) -> None`
- `lzfse.decompress_file(src: str | os.PathLike[str], dst: str | os.PathLike[str], *, chunk_size: int = 65536, max_length: int | None = None) -> None`
  Convenience file helpers accepting path strings or `os.PathLike` objects. `decompress_file` raises `LZFSEError` if decoded output exceeds `max_length`.

### Standalone LZVN & Block Inspection

- `lzfse.lzvn_compress(data: bytes | bytearray | memoryview) -> bytes`
- `lzfse.lzvn_decompress(data: bytes | bytearray | memoryview, *, max_length: int | None = None) -> bytes`
  Compress and decompress standalone raw LZVN streams (terminating with the 8-byte LZVN EOS marker, without `bvxn` framing). If `max_length` is set (`>= 0`), `lzvn_decompress` stops early and raises `LZFSEError` if decoded output exceeds `max_length`.
- `lzfse.BlockInfo(offset: int, magic: bytes, size: int, raw_size: int | None)`
- `lzfse.iter_blocks(data: bytes | bytearray | memoryview) -> Iterator[BlockInfo]`
  Parse LZFSE stream headers without decompressing payloads and yield `BlockInfo` records for each block through `bvx$`.

## Testing

```bash
# Run the smoke test against tests/fixtures/lzfse_block.bin
pytest -v -m smoke

# Run the full test suite
pytest -v
```

## Benchmarks

A standalone, standard-library-only benchmark script is provided in [`scripts/benchmark.py`](https://github.com/KnugiHK/lzfse-py/blob/main/scripts/benchmark.py). It is kept separate from `pytest` so CI correctness checks do not flake due to hardware variance.

```bash
# Run all reproducible synthetic workloads (repetitive text, random bytes, mixed records)
python scripts/benchmark.py

# Adjust trial count or filter workloads
python scripts/benchmark.py --runs 7 --filter mixed
```

It reports compressed size, compression ratio, median elapsed time, throughput (MB/s, where `1 MB = 1,000,000 bytes`), and block types for both small (`2 KiB`) and multi-block (`256 KiB`) payloads.

Sample pure-Python throughput expectations (measured on Python 3.13.5, Linux x86_64; actual numbers depend on CPU, Python version, and workload):

| Workload | Ratio | Compress (MB/s) | Decompress (MB/s) | Blocks |
| --- | ---: | ---: | ---: | --- |
| `repetitive_text_2k` | 0.044 | ~58 | ~236 | `1 (bvxn)` |
| `repetitive_text_256k` | 0.001 | ~270 | ~772 | `1 (bvx2)` |
| `random_bytes_2k` | 1.006 | ~4.3 | ~1,628 | `1 (bvx-)` |
| `random_bytes_256k` | 1.000 | ~111 | ~15,772 | `1 (bvx-)` |
| `mixed_records_2k` | 0.579 | ~1.8 | ~24 | `1 (bvxn)` |
| `mixed_records_256k` | 0.485 | ~1.5 | ~6.5 | `3 (bvx2)` |

Because this is a pure-Python implementation, throughput on incompressible or high-entropy multi-block data is much lower than the reference C library; raw `bvx-` decompression is dominated by slice copying.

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
│   ├── _blocks.py
│   ├── _cli.py
│   ├── _decode.py
│   ├── _encode.py
│   ├── _fse.py
│   ├── _lzvn.py
│   ├── _stream.py
│   └── py.typed
├── scripts/
│   ├── benchmark.py
│   └── setup_reference_lzfse.sh
├── tests/
│   ├── fixtures/lzfse_block.bin
│   ├── test_blocks.py
│   ├── test_cli.py
│   ├── test_lzfse.py
│   ├── test_lzvn.py
│   ├── test_smoke.py
│   └── test_stream.py
├── CHANGELOG.md
├── CONTRIBUTING.md
├── LICENSE
├── MANIFEST.in
└── pyproject.toml
```

## Reference & License

- Algorithm & reference C implementation: https://github.com/lzfse/lzfse
- Credits: Entirely written with Gemini
- License: [BSD-3-Clause](https://github.com/KnugiHK/lzfse-py/blob/main/LICENSE)
