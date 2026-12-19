#!/usr/bin/env python3
"""Standalone pure-Python benchmark script for lzfse-py.

Uses only the Python standard library and is kept separate from the pytest
correctness suite so CI assertions never flake due to hardware variance.

Example usage:
    python scripts/benchmark.py
    python scripts/benchmark.py --runs 7 --filter mixed
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
import platform
import random
import statistics
import sys
import time

try:
    import lzfse
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import lzfse

_TARGET_BATCH_SECONDS = 0.02
_MAX_LOOPS = 2000


def _build_workloads(seed: int) -> list[tuple[str, bytes]]:
    """Build reproducible synthetic payloads across small and multi-block sizes."""
    rng = random.Random(seed)
    sentence = b"The quick brown fox jumps over the lazy dog. \n"

    def make_mixed(target_size: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        idx = 0
        while total < target_size:
            line = f"record={idx:06d};status=ok;payload=".encode() + rng.randbytes(24) + b"\n"
            chunks.append(line)
            total += len(line)
            idx += 1
        return b"".join(chunks)[:target_size]

    small_size = 2 * 1024
    large_size = 256 * 1024

    return [
        ("repetitive_text_2k", (sentence * ((small_size // len(sentence)) + 1))[:small_size]),
        ("repetitive_text_256k", (sentence * ((large_size // len(sentence)) + 1))[:large_size]),
        ("random_bytes_2k", rng.randbytes(small_size)),
        ("random_bytes_256k", rng.randbytes(large_size)),
        ("mixed_records_2k", make_mixed(small_size)),
        ("mixed_records_256k", make_mixed(large_size)),
    ]


def _calibrate_loops(fn: Callable[[], object]) -> int:
    """Choose a per-trial loop count so fast operations stay above timer noise."""
    loops = 1
    while loops < _MAX_LOOPS:
        start = time.perf_counter()
        for _ in range(loops):
            fn()
        elapsed = time.perf_counter() - start
        if elapsed >= _TARGET_BATCH_SECONDS:
            return loops
        loops = min(loops * 2, _MAX_LOOPS)
    return loops


def _measure(fn: Callable[[], object], *, runs: int, warmup: int) -> float:
    """Return median elapsed seconds per call for ``fn``."""
    for _ in range(warmup):
        fn()
    loops = _calibrate_loops(fn)
    samples: list[float] = []
    for _ in range(runs):
        start = time.perf_counter()
        for _ in range(loops):
            fn()
        elapsed = time.perf_counter() - start
        samples.append(elapsed / loops)
    return statistics.median(samples)


def _format_blocks(compressed: bytes) -> str:
    magics = [b.magic.decode("ascii", errors="replace") for b in lzfse.iter_blocks(compressed) if b.magic != b"bvx$"]
    if not magics:
        return "0"
    unique = dict.fromkeys(magics)
    return f"{len(magics)} ({','.join(unique)})"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark pure-Python lzfse.compress and lzfse.decompress.")
    parser.add_argument("--runs", type=int, default=5, help="Number of measured trials per workload (default: 5).")
    parser.add_argument("--warmup", type=int, default=1, help="Number of warmup calls per operation (default: 1).")
    parser.add_argument("--seed", type=int, default=42, help="PRNG seed for synthetic workloads (default: 42).")
    parser.add_argument("--filter", type=str, default=None, help="Only run workloads whose name contains this substring.")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")
    if args.warmup < 0:
        parser.error("--warmup must be >= 0")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    workloads = _build_workloads(args.seed)
    if args.filter:
        workloads = [(name, data) for name, data in workloads if args.filter in name]
        if not workloads:
            print(f"No workloads matched filter {args.filter!r}.", file=sys.stderr)
            return 1

    print(
        f"lzfse-py benchmark | Python {platform.python_version()} | "
        f"{platform.system()} {platform.machine()} | seed={args.seed} | "
        f"runs={args.runs} | warmup={args.warmup}"
    )
    print("Note: pure-Python results vary by CPU and Python version; 1 MB = 1,000,000 bytes.\n")

    header = (
        f"{'Workload':<22} {'Raw B':>8} {'Comp B':>8} {'Ratio':>6} "
        f"{'Comp ms':>9} {'Comp MB/s':>10} {'Decomp ms':>10} {'Decomp MB/s':>12}  Blocks"
    )
    print(header)
    print("-" * len(header))

    for name, raw in workloads:
        compressed = lzfse.compress(raw)
        restored = lzfse.decompress(compressed)
        if restored != raw:
            raise RuntimeError(f"Round-trip mismatch on workload {name!r}")

        comp_s = _measure(lambda r=raw: lzfse.compress(r), runs=args.runs, warmup=args.warmup)
        decomp_s = _measure(lambda c=compressed: lzfse.decompress(c), runs=args.runs, warmup=args.warmup)

        raw_len = len(raw)
        comp_len = len(compressed)
        ratio = comp_len / raw_len
        comp_mbs = (raw_len / 1_000_000) / comp_s
        decomp_mbs = (raw_len / 1_000_000) / decomp_s
        blocks_summary = _format_blocks(compressed)

        print(
            f"{name:<22} {raw_len:>8d} {comp_len:>8d} {ratio:>6.3f} "
            f"{comp_s * 1000:>9.3f} {comp_mbs:>10.2f} {decomp_s * 1000:>10.3f} {decomp_mbs:>12.2f}  {blocks_summary}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
