"""Refresh immutable catalog files and atomically publish a small pointer."""

from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
from functools import lru_cache, partial
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from stat import S_IMODE, S_ISREG
from tempfile import TemporaryDirectory
from threading import Lock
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
    index_sha256: str | None = None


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


def _filename(revision: str, digest: str | None = None) -> str:
    ending = f"-{digest}" if digest else ""
    return f"catalog-{revision}{ending}.sqlite3"


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _regular_index(path: Path) -> os.stat_result:
    info = path.lstat()
    if not S_ISREG(info.st_mode):
        raise ValueError("snapshot file is not a regular file")
    return info


def _closed_index(path: Path) -> tuple[int, int, int, int, int]:
    info = _regular_index(path)
    if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("snapshot has an unverified SQLite sidecar")
    return _identity(info)


_DIGEST_LOCK = Lock()


@lru_cache(maxsize=8)
def _index_digest(path: Path, identity: tuple[int, int, int, int, int]) -> str:
    with path.open("rb") as source:
        opened = _identity(os.fstat(source.fileno()))
        # On Windows the path and handle can report different meanings for ctime.
        if opened[:4] != identity[:4]:
            raise ValueError("snapshot changed before fingerprinting")
        digest = file_digest(source, "sha256").hexdigest()
        if _identity(os.fstat(source.fileno())) != opened or _closed_index(path) != identity:
            raise ValueError("snapshot changed during fingerprinting")
    return digest


def _verify_digest(path: Path, expected: str, identity: tuple[int, int, int, int, int]):
    # Coalesce the first scan under a concurrent request burst.
    with _DIGEST_LOCK:
        digest = _index_digest(path, identity)
    if digest != expected or _closed_index(path) != identity:
        raise ValueError("snapshot SHA-256 does not match")


def _pointer_info(root: Path) -> tuple[CatalogSnapshot, int] | None:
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
        version = data["version"]
        if (type(version) is not int or version not in {1, 2}
                or not isinstance(revision, str) or not REVISION.fullmatch(revision)
                or type(count) is not int or count < 1 or type(size) is not int or size < 1
                or not isinstance(published_at, str) or len(published_at) > 100):
            raise ValueError("invalid pointer fields")
        digest = data["index_sha256"] if version == 2 else None
        if version == 2 and (not isinstance(digest, str) or not REVISION.fullmatch(digest)):
            raise ValueError("invalid index SHA-256")
        return CatalogSnapshot(root / _filename(revision, digest), revision, count, published_at, digest), size
    except (TypeError, ValueError, KeyError, OSError) as error:
        raise SnapshotError("Invalid catalog snapshot pointer") from error


def current_snapshot(directory: Path | str) -> CatalogSnapshot | None:
    """Resolve one concrete index path for a request. Only a missing pointer permits fallback."""
    info = _pointer_info(Path(directory).resolve())
    if info is None:
        return None
    snapshot, size = info
    try:
        if snapshot.index_sha256:
            identity = _closed_index(snapshot.path)
            if identity[2] != size:
                raise ValueError("snapshot size changed")
            _verify_digest(snapshot.path, snapshot.index_sha256, identity)
        elif _regular_index(snapshot.path).st_size != size:
            raise ValueError("snapshot file missing or changed")
        return snapshot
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


def _verify_existing(path: Path, revision: str, digest: str) -> int:
    identity = _closed_index(path)
    _verify_digest(path, digest, identity)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise SnapshotError("Existing immutable catalog failed SQLite validation")
        row = db.execute("SELECT revision, count FROM manifest").fetchone()
        if row is None or row[0] != revision:
            raise SnapshotError("Existing immutable catalog revision does not match its filename")
        if db.execute("SELECT COUNT(*) FROM offers").fetchone()[0] != row[1]:
            raise SnapshotError("Existing immutable catalog offer count does not match its manifest")
        count = row[1]
    if _closed_index(path) != identity:
        raise SnapshotError("Existing immutable catalog changed during validation")
    return count


def _compact_binding(root: Path, revision: str) -> dict | None:
    """Read the bounded digest pair written by explicit, verified storage migration."""
    receipt = root / f"compact-{revision}.json"
    try:
        if _regular_index(receipt).st_size > POINTER_LIMIT:
            raise ValueError("oversized binding")
        with receipt.open("rb") as stream:
            data = json.loads(stream.read(POINTER_LIMIT + 1))
        pair = (data["v2"], data["v3"])
        if (type(data["version"]) is not int or data["version"] != 1 or data["revision"] != revision
                or type(data["count"]) is not int or data["count"] < 1
                or not all(isinstance(d, str) and REVISION.fullmatch(d) for d in pair)
                or pair[0] == pair[1] or data["preferred"] not in pair):
            raise ValueError("invalid binding")
        return data
    except FileNotFoundError:
        return None
    except (KeyError, ValueError, TypeError, OSError) as error:
        raise SnapshotError("Invalid catalog storage migration receipt") from error


def _existing_snapshot(root: Path, revision: str) -> tuple[Path, str] | None:
    prefix = f"catalog-{revision}-"
    matches = []
    for index in root.glob(prefix + "*.sqlite3"):
        digest = index.stem.removeprefix(prefix)
        if REVISION.fullmatch(digest):
            matches.append((index, digest))
            if len(matches) > 2:
                raise SnapshotError("Multiple immutable indexes found for the same catalog revision")
    binding = _compact_binding(root, revision)
    if binding:
        found = {digest for _, digest in matches}
        if not found <= {binding["v2"], binding["v3"]} or binding["preferred"] not in found:
            raise SnapshotError("Multiple immutable indexes found for the same catalog revision")
        for path, digest in matches:
            _verify_digest(path, digest, _closed_index(path))
        return next(entry for entry in matches if entry[1] == binding["preferred"])
    if len(matches) == 2:
        raise SnapshotError("Multiple immutable indexes found for the same catalog revision")
    return next(iter(matches), None)


@contextmanager
def _publication_guard(root: Path, *, writer: bool):
    """Serialize pointer replacement with the final quote commit only. Readers need no write access."""
    with ExitStack() as stack:
        try:
            if os.name == "nt":
                import msvcrt

                handle = stack.enter_context((root / "refresh.lock").open("rb"))
                handle.seek(1)  # The independent long-running refresh lock occupies byte zero.
                acquire = partial(msvcrt.locking, handle.fileno(), msvcrt.LK_NBLCK, 1)
                unlock = partial(msvcrt.locking, handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                stack.callback(os.close, fd)
                mode = fcntl.LOCK_EX if writer else fcntl.LOCK_SH
                acquire = partial(fcntl.flock, fd, mode | fcntl.LOCK_NB)
                unlock = partial(fcntl.flock, fd, fcntl.LOCK_UN)
            deadline = monotonic() + 2
            while True:
                try:
                    acquire()
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN) or monotonic() >= deadline:
                        raise
                    sleep(.01)
            stack.callback(unlock)
        except OSError as error:
            raise SnapshotError("Cannot acquire the catalog publication guard") from error
        yield


@contextmanager
def guarded_catalog_commit(directory, index_path, revision, *, fallback_path):
    """Keep this verified generation current until the enclosing quote transaction commits."""
    root = Path(directory).resolve()
    with _publication_guard(root, writer=False):
        info = _pointer_info(root)
        if info is None:
            yield index_path == Path(fallback_path).resolve()
        else:
            snapshot, _ = info
            yield snapshot.path == index_path and snapshot.revision == revision


def _replace_pointer(source: Path, target: Path):
    if target.name == POINTER:
        with _publication_guard(target.parent, writer=True):
            _replace_file(source, target)
    else:
        _replace_file(source, target)


def _replace_file(source: Path, target: Path):
    # Windows may briefly deny replacement while a request reads the old pointer.
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 4:
                raise
            sleep(0.05)


def _grant_group_read(group_id: int, *paths: Path):
    """Open and validate all inodes before granting their common group read access."""
    with ExitStack() as stack:
        files = []
        for path in paths:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if not S_ISREG(info.st_mode) or info.st_gid != group_id:
                raise SnapshotError("Snapshot index and pointer must be regular files in the catalog directory group")
            files.append((path, fd, S_IMODE(info.st_mode)))

        for path, fd, mode in files:
            if mode != 0o640:
                os.fchmod(fd, 0o640)
            info = os.fstat(fd)
            if (S_IMODE(info.st_mode) != 0o640 or info.st_gid != group_id
                    or _identity(path.lstat()) != _identity(info)):
                raise SnapshotError("Cannot verify group-readable snapshot permissions")


def refresh_catalog(
    directory: Path | str, *, source: Path | None = None, baseline_index: Path | None = None,
    limits: RefreshLimits = RefreshLimits(), compact: bool = False, group_readable: bool = False,
) -> RefreshResult:
    """Refresh from the official feed or a local file, optionally compacting new indexes."""
    if group_readable and os.name != "posix":
        raise SnapshotError("Group-readable catalog publication requires POSIX permissions")
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with _refresh_lock(root), TemporaryDirectory(prefix=".refresh-", dir=root) as temp:
        current_pointer = root / POINTER
        if group_readable:
            try:
                _regular_index(current_pointer)
            except FileNotFoundError:
                pass
            except ValueError as error:
                raise SnapshotError("Existing catalog pointer is not a regular file") from error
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
            if previous and previous.revision == revision and previous.index_sha256:
                if group_readable:
                    _grant_group_read(root.stat().st_gid, previous.path, current_pointer)
                return RefreshResult(previous, False, source_bytes, xml_bytes)

            candidate = None
            if existing := _existing_snapshot(root, revision):
                index, digest = existing
                count = _verify_existing(index, revision, digest)
                _validate_count(count, limits, previous_count)
            else:
                candidate = staging / "candidate.sqlite3"
                with closing(_validated_offers(artifact, limits, previous_count)) as offers:
                    built = build_index(candidate, offers, revision=revision, compact=compact)
                count = built["count"]
                digest = _index_digest(candidate, _closed_index(candidate))
                index = root / _filename(revision, digest)

            published_at = datetime.now(timezone.utc).isoformat()
            pointer = staging / POINTER
            generation = candidate if candidate is not None else index
            with pointer.open("x", encoding="utf-8") as stream:
                json.dump({
                    "version": 2, "revision": revision, "count": count, "published_at": published_at,
                    "index_bytes": generation.stat().st_size, "index_sha256": digest,
                }, stream, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            if group_readable:
                _grant_group_read(root.stat().st_gid, generation, pointer)
            if candidate is not None:
                # Never replace an existing snapshot, including snapshots held by readers.
                os.link(candidate, index)
            _replace_pointer(pointer, current_pointer)
            return RefreshResult(CatalogSnapshot(index, revision, count, published_at, digest), True,
                                 source_bytes, xml_bytes)
        except SnapshotError:
            raise
        except httpx.HTTPError as error:
            raise SnapshotError("Official catalog download failed") from error
        except (OSError, ValueError, EOFError, ExpatError, CompressionError, sqlite3.Error) as error:
            raise SnapshotError("Catalog snapshot failed validation or publication") from error
