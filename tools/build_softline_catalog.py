"""Build the competition catalog index from a local, authorized Softline feed."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
from time import perf_counter

from backend.softline.feed import FeedStats, read_offers
from backend.softline.index import build_index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", type=Path)
    parser.add_argument("index", type=Path)
    parser.add_argument("--compact", action="store_true", help="Use compact payloads in the v3 SQLite format")
    args = parser.parse_args()
    if args.feed.resolve() == args.index.resolve():
        parser.error("feed and index must be different files")
    started = perf_counter()
    with args.feed.open("rb") as stream:
        revision = file_digest(stream, "sha256").hexdigest()
    stats = FeedStats()
    result = build_index(args.index, read_offers(args.feed, stats), revision=revision, compact=args.compact)
    result.update(
        feed_bytes=args.feed.stat().st_size, index_bytes=args.index.stat().st_size,
        build_seconds=round(perf_counter() - started, 2), ingest=vars(stats),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
