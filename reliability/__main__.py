"""Run a native reliability sweep.

Examples:

    python -m reliability corpus --subset fast --slice
    python -m reliability corpus --subset full --slice --workers 4
    python -m reliability stress --cases 10000 --shards 4 --shard 0 --limit 40
    python -m reliability stress --cases 10000 --shards 4 --sample-per-shard 40 --workers 4
    python -m reliability historical
    python -m reliability recovery
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path


def _print(document: dict) -> None:
    json.dump(document, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def _corpus(args: argparse.Namespace) -> int:
    from reliability.corpus import manifest_json, select_designs, slice_design

    if args.write_manifest:
        path = Path(args.write_manifest)
        path.write_text(manifest_json(), encoding="utf-8")
    designs = select_designs(args.subset)
    if not args.slice:
        _print({"subset": args.subset, "designs": len(designs), "sliced": False})
        return 0
    rows = []
    started = time.perf_counter()
    workers = max(1, int(args.workers))
    if workers == 1:
        for spec in designs:
            row = slice_design(spec)
            rows.append(row)
            print(
                f"corpus {row['id']} {row['material']} {row['us_size']} {row['foot']} "
                f"{row['outcome']} {row['elapsed_s']:.2f}s",
                file=sys.stderr,
                flush=True,
            )
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(slice_design, spec) for spec in designs]
            for future in as_completed(futures):
                row = future.result()
                rows.append(row)
                print(
                    f"corpus {row['id']} {row['material']} {row['us_size']} {row['foot']} "
                    f"{row['outcome']} {row['elapsed_s']:.2f}s",
                    file=sys.stderr,
                    flush=True,
                )
    elapsed = time.perf_counter() - started
    failed = [row for row in rows if row["outcome"] != "pass"]
    _print(
        {
            "subset": args.subset,
            "designs": len(rows),
            "pass": len(rows) - len(failed),
            "failed": len(failed),
            "elapsed_s": round(elapsed, 3),
            "failures": failed,
        }
    )
    return 1 if failed else 0


def _stress_one(payload: tuple[int, int]) -> dict:
    index, cases = payload
    from reliability.stress import execute_case

    return execute_case(index, cases=cases)


def _stress(args: argparse.Namespace) -> int:
    from reliability.stress import shard_indices, summarize

    if args.sample_per_shard is not None:
        indices: list[int] = []
        for shard in range(args.shards):
            indices.extend(
                shard_indices(args.cases, args.shards, shard, limit=args.sample_per_shard)
            )
    else:
        indices = shard_indices(args.cases, args.shards, args.shard, limit=args.limit)
    started = time.perf_counter()
    rows: list[dict] = []
    workers = max(1, int(args.workers))
    if workers == 1:
        for index in indices:
            rows.append(_stress_one((index, args.cases)))
            print(f"stress {index} {rows[-1]['outcome']} {rows[-1]['elapsed_s']:.2f}s", file=sys.stderr, flush=True)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_stress_one, (index, args.cases)) for index in indices]
            for future in as_completed(futures):
                row = future.result()
                rows.append(row)
                print(f"stress {row['index']} {row['outcome']} {row['elapsed_s']:.2f}s", file=sys.stderr, flush=True)
    rows.sort(key=lambda item: item["index"])
    elapsed = time.perf_counter() - started
    summary = summarize(rows, cases=args.cases, shards=args.shards, elapsed_s=elapsed)
    summary["indices"] = indices
    # Failures can be long. Keep them, drop the index list if it is the whole 10k.
    if len(indices) > 400:
        summary["indices"] = {"count": len(indices), "first": indices[0], "last": indices[-1]}
    _print(summary)
    bad = summary["counts"].get("illegal", 0) + summary["counts"].get("crash", 0)
    bad += summary["counts"].get("fail_closed", 0) + summary["counts"].get("preprocess_fail", 0)
    return 1 if bad else 0


def _historical(_args: argparse.Namespace) -> int:
    from reliability.historical import run_all

    rows = run_all()
    for row in rows:
        print(f"historical {row['mode']} {row['outcome']}", file=sys.stderr, flush=True)
    failed = [row for row in rows if row["outcome"] != "pass"]
    _print({"modes": len(rows), "pass": len(rows) - len(failed), "failed": len(failed), "results": rows})
    return 1 if failed else 0


def _recovery(_args: argparse.Namespace) -> int:
    from reliability.recovery import run_all

    rows = run_all()
    for row in rows:
        print(f"recovery {row['case']} {row['outcome']}", file=sys.stderr, flush=True)
    failed = [row for row in rows if row["outcome"] != "pass"]
    _print({"cases": len(rows), "pass": len(rows) - len(failed), "failed": len(failed), "results": rows})
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Native VertexSlice reliability sweeps")
    sub = parser.add_subparsers(dest="command", required=True)

    corpus = sub.add_parser("corpus")
    corpus.add_argument("--subset", choices=("fast", "full"), default="fast")
    corpus.add_argument("--slice", action="store_true")
    corpus.add_argument("--workers", type=int, default=1)
    corpus.add_argument("--write-manifest", default="")
    corpus.set_defaults(func=_corpus)

    stress = sub.add_parser("stress")
    stress.add_argument("--cases", type=int, default=10_000)
    stress.add_argument("--shards", type=int, default=8)
    stress.add_argument("--shard", type=int, default=0)
    stress.add_argument("--limit", type=int, default=None)
    stress.add_argument("--sample-per-shard", type=int, default=None)
    stress.add_argument("--workers", type=int, default=1)
    stress.set_defaults(func=_stress)

    historical = sub.add_parser("historical")
    historical.set_defaults(func=_historical)
    recovery = sub.add_parser("recovery")
    recovery.set_defaults(func=_recovery)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
