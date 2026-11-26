"""Refresh immutable catalog files and atomically publish a small pointer."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from xml.parsers.expat import ExpatError
from zlib import error as CompressionError

import httpx

from .feed import FeedStats, open_feed_xml, parse_offers
from .index import Catalog, build_index


OFFICIAL_FEED = "https://store.softline.ru/feeds/Softline.yml.gz"
POINTER = "current.json"
BLOCK = 256 * 1024
POINTER_LIMIT = 4096
REVISION = re.compile(r"[0-9a-f]{64}")


class SnapshotError(ValueError):
    """A refresh was rejected or the current snapshot pointer is invalid."""


@dataclass(frozen=True)
class CatalogSnapshot:
    path: Path
    revision: str
    count: int
    published_at: str


@dataclass(frozen=True)
class RefreshLimits:
    max_download_bytes: int = 512 * 1024 * 1024
    max_xml_bytes: int = 1024 * 1024 * 1024
    min_offers: int = 100_000
    max_offers: int = 500_000

    def __post_init__(self):
        if min(self.max_download_bytes, self.max_xml_bytes, self.min_offers) < 1:
            raise ValueError("Refresh limits must be positive")
        if self.max_offers < self.min_offers:
            raise ValueError("Maximum offer count must cover the minimum")


@dataclass(frozen=True)
class RefreshResult:
    snapshot: CatalogSnapshot
    changed: bool
    source_bytes: int
    xml_bytes: int


def _filename(revision: str) -> str:
    return f"catalog-{revision}.sqlite3"


def current_snapshot(directory: Path | str) -> CatalogSnapshot | None:
    """Resolve one concrete index path for a request. Only a missing pointer permits fallback."""
    root = Path(directory).resolve()
    try:
        with (root / POINTER).open("rb") as stream:
            raw = stream.read(POINTER_LIMIT + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise SnapshotError("Cannot read the catalog snapshot pointer") from error
    try:
        if len(raw) > POINTER_LIMIT:
            raise ValueError("pointer too large")
        data = json.loads(raw)
        revision = data["revision"]
        count = data["count"]
        published_at = data["published_at"]
        size = data["index_bytes"]
        if (type(data["version"]) is not int or data["version"] != 1
                or not isinstance(revision, str) or not REVISION.fullmatch(revision)
                or type(count) is not int or count < 1 or type(size) is not int or size < 1
                or not isinstance(published_at, str) or len(published_at) > 100):
            raise ValueError("invalid pointer fields")
        index = root / _filename(revision)
        if index.is_symlink() or not index.is_file() or index.stat().st_size != size:
            raise ValueError("snapshot file missing or changed")
        return CatalogSnapshot(index, revision, count, published_at)
    except (TypeError, ValueError, KeyError, OSError) as error:
        raise SnapshotError("Invalid catalog snapshot pointer") from error


@contextmanager
def _refresh_lock(root: Path):
    with (root / "refresh.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise SnapshotError("Another catalog refresh is running") from error
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise SnapshotError("Another catalog refresh is running") from error
        yield


def _copy(chunks, path: Path, ceiling: int) -> int:
    written = 0
    with path.open("xb") as target:
        for chunk in chunks:
            written += len(chunk)
            if written > ceiling:
                raise SnapshotError("Catalog transfer exceeds its byte limit")
            target.write(chunk)
    if not written:
        raise SnapshotError("Catalog transfer is empty")
    return written


def _download(path: Path, ceiling: int) -> int:
    deadline = monotonic() + 180

    def chunks(response):
        for chunk in response.iter_raw():
            if monotonic() > deadline:
                raise SnapshotError("Official catalog transfer exceeded its time limit")
            yield chunk

    with httpx.Client(follow_redirects=False, timeout=httpx.Timeout(30, connect=10)) as client:
        with client.stream("GET", OFFICIAL_FEED, headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200:
                raise SnapshotError(f"Official catalog returned HTTP {response.status_code}")
            length = response.headers.get("Content-Length")
            if length is not None and (not length.isascii() or not length.isdecimal() or len(length) > 12):
                raise SnapshotError("Invalid catalog Content-Length")
            if length is not None and not 0 < int(length) <= ceiling:
                raise SnapshotError("Catalog Content-Length exceeds its byte limit or is empty")
            size = _copy(chunks(response), path, ceiling)
            if length is not None and size != int(length):
                raise SnapshotError("Catalog transfer is truncated")
            return size


def _xml_chunks(source: Path, ceiling: int):
    size = 0
    with open_feed_xml(source) as stream:
        while chunk := stream.read(min(BLOCK, ceiling - size + 1)):
            if not size and chunk.startswith(b"\x1f\x8b"):
                raise SnapshotError("Nested gzip is not a catalog XML document")
            size += len(chunk)
            if size > ceiling:
                raise SnapshotError("Expanded catalog XML exceeds its byte limit")
            yield chunk
    if not size:
        raise SnapshotError("Expanded catalog XML is empty")


def _xml_revision(source: Path, ceiling: int) -> tuple[str, int]:
    digest = sha256()
    size = 0
    for chunk in _xml_chunks(source, ceiling):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _validated_offers(source: Path, limits: RefreshLimits, previous_count: int | None):
    stats = FeedStats()
    max_count = min(limits.max_offers, previous_count * 2) if previous_count else limits.max_offers
    with closing(_xml_chunks(source, limits.max_xml_bytes)) as chunks:
        for offer in parse_offers(chunks, stats):
            if stats.offers > max_count:
                raise SnapshotError("Catalog offer count increased outside the allowed range")
            yield offer
    if stats.indexed != stats.offers or stats.duplicate_ids:
        raise SnapshotError("Catalog contains invalid or duplicate offer records")
    _validate_count(stats.indexed, limits, previous_count)


def _validate_count(count: int, limits: RefreshLimits, previous_count: int | None):
    if not limits.min_offers <= count <= limits.max_offers:
        raise SnapshotError("Catalog offer count is outside the configured range")
    if previous_count is not None and (count * 5 < previous_count * 4 or count > previous_count * 2):
        raise SnapshotError("Catalog offer count changed outside the allowed range")


def _verify_existing(path: Path, revision: str) -> int:
    if path.is_symlink() or not path.is_file():
        raise SnapshotError("Existing immutable catalog is not a regular file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise SnapshotError("Existing immutable catalog failed SQLite validation")
        row = db.execute("SELECT revision, count FROM manifest").fetchone()
        if row is None or row[0] != revision:
            raise SnapshotError("Existing immutable catalog revision does not match its filename")
        if db.execute("SELECT COUNT(*) FROM offers").fetchone()[0] != row[1]:
            raise SnapshotError("Existing immutable catalog offer count does not match its manifest")
        return row[1]


def _replace_pointer(source: Path, target: Path):
    # Windows may briefly deny replacement while a request reads the old pointer.
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 4:
                raise
            sleep(0.05)


def refresh_catalog(
    directory: Path | str, *, source: Path | None = None, baseline_index: Path | None = None,
    limits: RefreshLimits = RefreshLimits(),
) -> RefreshResult:
    """Refresh from the official feed or an explicitly authorized local file."""
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with _refresh_lock(root), TemporaryDirectory(prefix=".refresh-", dir=root) as temp:
        previous = current_snapshot(root)
        previous_count = previous.count if previous else None
        try:
            if previous_count is None and baseline_index is not None:
                previous_count = Catalog(baseline_index).manifest()["count"]
                if type(previous_count) is not int or previous_count < 1:
                    raise SnapshotError("Baseline catalog count is invalid")
            staging = Path(temp)
            artifact = staging / "transport"
            if source is None:
                source_bytes = _download(artifact, limits.max_download_bytes)
            else:
                with source.open("rb") as stream:
                    source_bytes = _copy(iter(lambda: stream.read(BLOCK), b""), artifact, limits.max_download_bytes)
            # Hash and parse the same private staged transport. Unchanged feeds stop after hashing.
            revision, xml_bytes = _xml_revision(artifact, limits.max_xml_bytes)
            if previous and previous.revision == revision:
                return RefreshResult(previous, False, source_bytes, xml_bytes)

            index = root / _filename(revision)
            if index.exists() or index.is_symlink():
                count = _verify_existing(index, revision)
                _validate_count(count, limits, previous_count)
            else:
                candidate = staging / "candidate.sqlite3"
                with closing(_validated_offers(artifact, limits, previous_count)) as offers:
                    built = build_index(candidate, offers, revision=revision)
                count = built["count"]
                # Never replace an existing snapshot, including snapshots held by readers.
                os.link(candidate, index)

            published_at = datetime.now(timezone.utc).isoformat()
            pointer = staging / POINTER
            with pointer.open("x", encoding="utf-8") as stream:
                json.dump({
                    "version": 1, "revision": revision, "count": count, "published_at": published_at,
                    "index_bytes": index.stat().st_size,
                }, stream, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            _replace_pointer(pointer, root / POINTER)
            return RefreshResult(CatalogSnapshot(index, revision, count, published_at), True, source_bytes, xml_bytes)
        except SnapshotError:
            raise
        except httpx.HTTPError as error:
            raise SnapshotError("Official catalog download failed") from error
        except (OSError, ValueError, EOFError, ExpatError, CompressionError, sqlite3.Error) as error:
            raise SnapshotError("Catalog snapshot failed validation or publication") from error
