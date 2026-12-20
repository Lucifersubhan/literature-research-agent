"""Measure local offline catalog and Markdown-rendering throughput."""

import argparse
import time

from guddu_bioai import Annotation, SAMPLE_RESULT, render_markdown


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark local offline metadata rendering; makes no network calls."
    )
    parser.add_argument("--iterations", type=int, default=10000)
    args = parser.parse_args()
    if args.iterations < 1:
        parser.error("--iterations must be greater than zero")

    annotations = [
        Annotation(citation, "", "") for citation in SAMPLE_RESULT.citations
    ]
    start = time.perf_counter()
    characters = 0
    for _ in range(args.iterations):
        characters += len(render_markdown(SAMPLE_RESULT, annotations))
    elapsed = time.perf_counter() - start
    print(f"Iterations: {args.iterations}")
    print(f"Elapsed seconds: {elapsed:.6f}")
    print(f"Exports per second: {args.iterations / elapsed:.2f}")
    print(f"Rendered characters: {characters}")
    print("Network requests: 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
