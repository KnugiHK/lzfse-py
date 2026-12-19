# lzfse-py

Pure-Python implementation of Apple's LZFSE and LZVN compression algorithms — zero dependencies, typed, hardened, Python 3.11+.

## Features

- **Pure Python** — no C compiler, native extensions, or runtime dependencies.
- **Full codec** — compresses (`bvx-`, `bvxn`, `bvx2`) and decompresses all LZFSE, LZVN, and raw block formats.
- **Streaming & I/O** — incremental `LZFSECompressor`/`LZFSEDecompressor`, lazy iterators, stream/file helpers.
- **Standalone LZVN & block inspection** — raw `lzvn_compress`/`lzvn_decompress` and header-only `iter_blocks` (`BlockInfo`).
- **Cross-block matches** — preserves output history across block boundaries.
- **Flexible inputs** — accepts `bytes`, `bytearray`, and `memoryview`, with bounded decompression (`max_length`).
- **Typed** — ships with inline type annotations and a `py.typed` marker.

## Install

```bash
pip install lzfse-py
```

Package name is `lzfse-py`; import it as `lzfse`.

## Quick Start

```python
import lzfse

data = b"The quick brown fox jumps over the lazy dog. " * 100
compressed = lzfse.compress(data)
restored = lzfse.decompress(compressed)

# Read only the first 16 bytes
prefix = lzfse.decompress(compressed, max_length=16)

# Incremental streaming
with lzfse.LZFSECompressor() as comp:
    streamed = comp.compress(data[:1000]) + comp.compress(data[1000:]) + comp.finish()

with lzfse.LZFSEDecompressor() as dec:
    decoded = dec.decompress(streamed[:32]) + dec.decompress(streamed[32:]) + dec.finish()

# Inspect block headers without decompressing
for block in lzfse.iter_blocks(compressed):
    print(block.offset, block.magic, block.size, block.raw_size)

# Raw LZVN (no bvxn framing)
raw_lzvn = lzfse.lzvn_compress(data[:512])
assert lzfse.lzvn_decompress(raw_lzvn) == data[:512]
```

## CLI

```bash
lzfse-py c file                                # compress to file.lzfse
lzfse-py d file.lzfse                          # decompress to file (64 MiB default cap)
lzfse-py c file -o out.bin -f                  # custom output path, overwrite if exists
lzfse-py d large.lzfse --max-output unlimited  # override cap (BYTES or 'unlimited')
lzfse-py c - < file > file.lzfse               # stdin -> stdout
python -m lzfse --version                      # run as module / print version
```

## API

- **One-shot:** `compress(data)`, `decompress(data, *, max_length=None)`, `LZFSEError` (`ValueError` subclass).
- **Streaming:** `LZFSECompressor(chunk_size=262144)`, `LZFSEDecompressor(max_length=None)`, `compress_iter(chunks, ...)`, `decompress_iter(chunks, ...)`.
- **Streams & files:** `compress_stream(reader, writer, ...)`, `decompress_stream(reader, writer, ..., max_length=None)`, `compress_file(src, dst, ...)`, `decompress_file(src, dst, ..., max_length=None)`.
- **LZVN & inspection:** `lzvn_compress(data)`, `lzvn_decompress(data, *, max_length=None)`, `iter_blocks(data)` → `Iterator[BlockInfo]`.

> **Note on `max_length`:** One-shot `decompress(data, max_length=N)` returns up to `N` bytes and stops without validating the rest of the stream (`max_length=0` returns `b""` immediately). All streaming, file, and `lzvn_decompress` APIs instead raise `LZFSEError` if decoded output exceeds `max_length`.

## Benchmarks

Run [`scripts/benchmark.py`](https://github.com/KnugiHK/lzfse-py/blob/main/scripts/benchmark.py) (`python scripts/benchmark.py`). Sample throughput on Python 3.13.5 (Linux x86_64):

| Workload | Ratio | Compress (MB/s) | Decompress (MB/s) | Blocks |
| --- | ---: | ---: | ---: | --- |
| `repetitive_text_2k` | 0.044 | ~58 | ~236 | `1 (bvxn)` |
| `repetitive_text_256k` | 0.001 | ~270 | ~772 | `1 (bvx2)` |
| `random_bytes_2k` | 1.006 | ~4.3 | ~1,628 | `1 (bvx-)` |
| `random_bytes_256k` | 1.000 | ~111 | ~15,772 | `1 (bvx-)` |
| `mixed_records_2k` | 0.579 | ~1.8 | ~24 | `1 (bvxn)` |
| `mixed_records_256k` | 0.485 | ~1.5 | ~6.5 | `3 (bvx2)` |

## Development

```bash
pytest -v
```

See [CONTRIBUTING.md](https://github.com/KnugiHK/lzfse-py/blob/main/CONTRIBUTING.md) for setting up the optional reference C interoperability tests.

## Reference & License

- Reference C implementation: https://github.com/lzfse/lzfse
- Credits: Entirely written with Gemini
- License: [BSD-3-Clause](https://github.com/KnugiHK/lzfse-py/blob/main/LICENSE)
