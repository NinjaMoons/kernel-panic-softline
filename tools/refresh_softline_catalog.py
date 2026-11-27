"""Prepare and publish a bounded, versioned Softline catalog snapshot."""

import argparse
import json
import os
from pathlib import Path
import sys

from backend.softline.snapshots import RefreshLimits, SnapshotError, refresh_catalog


PRUNING = """Schedule this command in the existing OS scheduler. Keep the snapshot directory writable
only by the refresher and on a local filesystem supporting same-volume hard links
(for example NTFS). For rollback, restart readers with IK5_SOFTLINE_INDEX set to a
known-good catalog SQLite file and unset IK5_SOFTLINE_SNAPSHOT_DIR. Before
pruning, stop readers and scheduled refreshes. Preserve the snapshot named by
current.json and a verified rollback snapshot. Only remove older catalog-*.sqlite3
files after confirming that no configured index references them. Leave refresh.lock in place."""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, epilog=PRUNING, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--snapshot-dir", type=Path, default=os.getenv("IK5_SOFTLINE_SNAPSHOT_DIR"))
    parser.add_argument("--source", type=Path, help="Explicitly authorized local XML or gzip file")
    parser.add_argument("--baseline-index", type=Path, help="Optional old index for the first update's count guard")
    parser.add_argument("--compact", action="store_true", help="Use compact storage when building a new index")
    parser.add_argument("--group-readable", action="store_true",
                        help="Use POSIX mode 0640 for snapshots and current.json under the catalog directory's group")
    parser.add_argument("--min-offers", type=int, default=RefreshLimits().min_offers)
    args = parser.parse_args(argv)
    if args.snapshot_dir is None:
        parser.error("--snapshot-dir or IK5_SOFTLINE_SNAPSHOT_DIR is required")
    try:
        result = refresh_catalog(
            args.snapshot_dir, source=args.source, baseline_index=args.baseline_index,
            limits=RefreshLimits(min_offers=args.min_offers), compact=args.compact, group_readable=args.group_readable,
        )
    except (ValueError, OSError) as error:
        print(f"Catalog refresh rejected: {error}", file=sys.stderr)
        return 1
    print(json.dumps({
        "changed": result.changed, "revision": result.snapshot.revision, "count": result.snapshot.count,
        "published_at": result.snapshot.published_at, "index_file": result.snapshot.path.name,
        "index_sha256": result.snapshot.index_sha256,
        "source_bytes": result.source_bytes, "xml_bytes": result.xml_bytes,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
