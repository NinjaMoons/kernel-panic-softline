"""Move or compact a verified Softline SQLite snapshot."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo
from zlib import error as DecompressionError

from backend.softline.index import _decode_offer_payload, build_index


INDEX = "catalog.sqlite3"
MANIFEST = "manifest.json"
MANIFEST_LIMIT = 4096
INDEX_LIMIT = 4 * 1024 ** 3
BLOCK = 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
SEARCH_MODES = {"fts5", "sqlite-like"}


def _identity(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _copy_digest(source, destination, limit: int) -> tuple[int, str]:
    size = 0
    digest = hashlib.sha256()
    while chunk := source.read(BLOCK):
        size += len(chunk)
        if size > limit:
            raise ValueError("Catalog is larger than its declared size or the bundle limit")
        destination.write(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


def _index_manifest(path: Path) -> dict:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Catalog failed SQLite validation")
        records = db.execute("SELECT revision, count, search_mode FROM manifest LIMIT 2").fetchall()
        if len(records) != 1:
            raise ValueError("Catalog must have exactly one manifest row")
        revision, count, search_mode = records[0]
        if (
            not isinstance(revision, str) or SHA256.fullmatch(revision) is None
            or type(count) is not int or count < 1 or search_mode not in SEARCH_MODES
            or db.execute("SELECT COUNT(*) FROM offers").fetchone()[0] != count
        ):
            raise ValueError("Catalog metadata is inconsistent")
        return {"revision": revision, "count": count, "search_mode": search_mode}


def pack(index: Path, output: Path) -> dict:
    """Write a single archive containing the original SQLite bytes and its manifest."""
    index, output = index.resolve(), output.absolute()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    before = _identity(index.stat())
    if not 0 < before[1] <= INDEX_LIMIT:
        raise ValueError("Catalog size is outside the bundle limit")
    if any(index.with_name(index.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Pack a closed, immutable catalog snapshot")
    metadata = _index_manifest(index)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".catalog-pack-", dir=output.parent) as temporary:
        staged = Path(temporary) / "bundle.zip"
        member = ZipInfo(INDEX)
        member.compress_type = ZIP_DEFLATED
        with ZipFile(staged, "w") as archive:
            with index.open("rb") as source, archive.open(member, "w", force_zip64=True) as target:
                size, digest = _copy_digest(source, target, INDEX_LIMIT)
            if before != _identity(index.stat()) or size != before[1]:
                raise ValueError("Catalog changed while it was being packed")
            manifest = {"version": 1, **metadata, "index_bytes": size, "index_sha256": digest}
            archive.writestr(ZipInfo(MANIFEST), json.dumps(manifest, sort_keys=True))
        with staged.open("rb") as source:
            bundle_hash = hashlib.file_digest(source, "sha256").hexdigest()
        bundle_bytes = staged.stat().st_size
        os.link(staged, output)
    return {**manifest, "bundle_bytes": bundle_bytes, "bundle_sha256": bundle_hash}


def _bundle_manifest(archive: ZipFile) -> dict:
    if sorted(archive.namelist()) != sorted((INDEX, MANIFEST)):
        raise ValueError("Expected a manifest and one catalog in the bundle")
    if not 0 < archive.getinfo(MANIFEST).file_size <= MANIFEST_LIMIT:
        raise ValueError("Bundle manifest exceeds the size limit")
    manifest = json.loads(archive.read(MANIFEST))
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("Unsupported catalog bundle manifest")
    size = manifest.get("index_bytes")
    digest = manifest.get("index_sha256")
    if (
        type(size) is not int or not 0 < size <= INDEX_LIMIT
        or size != archive.getinfo(INDEX).file_size
        or not isinstance(digest, str) or SHA256.fullmatch(digest) is None
    ):
        raise ValueError("Bundle index size or SHA-256 is invalid")
    return manifest


def restore(bundle: Path, index: Path, *, expected_sha256: str) -> dict:
    """Verify and restore an archive into a fresh file on the destination volume."""
    if SHA256.fullmatch(expected_sha256) is None:
        raise ValueError("Expected a trusted bundle SHA-256")
    index = index.absolute()
    if index.exists():
        raise FileExistsError(f"Index already exists: {index}")
    with bundle.open("rb") as source:
        before = _identity(os.fstat(source.fileno()))
        if hashlib.file_digest(source, "sha256").hexdigest() != expected_sha256:
            raise ValueError("Bundle SHA-256 does not match")
        source.seek(0)
        with ZipFile(source) as archive:
            manifest = _bundle_manifest(archive)
            index.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".catalog-restore-", dir=index.parent) as temporary:
                staged = Path(temporary) / INDEX
                with archive.open(INDEX) as packed, staged.open("xb") as target:
                    size, digest = _copy_digest(packed, target, manifest["index_bytes"])
                if size != manifest["index_bytes"] or digest != manifest["index_sha256"]:
                    raise ValueError("Restored catalog does not match the manifest")
                metadata = _index_manifest(staged)
                if any(manifest.get(key) != value for key, value in metadata.items()):
                    raise ValueError("Restored catalog metadata does not match the manifest")
                if before != _identity(os.fstat(source.fileno())):
                    raise ValueError("Archive changed during restore")
                os.link(staged, index)
    return {**metadata, "index_bytes": size, "index_sha256": digest, "bundle_sha256": expected_sha256}


def _canonical_offers(db):
    for offer_id, stored in db.execute("SELECT offer_id, payload FROM offers ORDER BY rowid"):
        offer = _decode_offer_payload(stored)
        if not isinstance(offer, dict) or offer.get("offer_id") != offer_id:
            raise ValueError("Catalog payload does not match its offer ID")
        yield offer


def _check_source(index: Path, identity: tuple[int, int, int], expected_sha256: str):
    if any(index.with_name(index.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Compact a closed, immutable catalog snapshot")
    with index.open("rb") as stream:
        observed = hashlib.file_digest(stream, "sha256").hexdigest()
    if _identity(index.stat()) != identity or observed != expected_sha256:
        raise ValueError("Source catalog SHA-256 does not match")


def compact_index(index: Path, output: Path, *, expected_sha256: str) -> dict:
    """Build a smaller SQLite file from verified rows while retaining the XML revision."""
    if SHA256.fullmatch(expected_sha256) is None:
        raise ValueError("Expected a trusted source index SHA-256")
    index, output = index.resolve(), output.absolute()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    identity = _identity(index.stat())
    if not 0 < identity[1] <= INDEX_LIMIT:
        raise ValueError("Catalog size is outside the bundle limit")
    _check_source(index, identity, expected_sha256)
    metadata = _index_manifest(index)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".catalog-compact-", dir=output.parent) as temporary:
        staged = Path(temporary) / INDEX
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as source:
            built = build_index(staged, _canonical_offers(source), revision=metadata["revision"], compact=True)
            if built != metadata:
                raise ValueError("Compact catalog metadata does not match its source")
            with closing(sqlite3.connect(staged.as_uri() + "?mode=ro", uri=True)) as candidate:
                pairs = zip(_canonical_offers(source), _canonical_offers(candidate), strict=True)
                if any(original != copied for original, copied in pairs):
                    raise ValueError("Compact catalog rows do not match their source")
        _check_source(index, identity, expected_sha256)
        with staged.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = staged.stat().st_size
        os.link(staged, output)
    return {**metadata, "source_index_sha256": expected_sha256, "source_index_bytes": identity[1],
            "index_bytes": size, "index_sha256": digest}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pack_cmd = commands.add_parser("pack")
    pack_cmd.add_argument("--index", required=True, type=Path)
    pack_cmd.add_argument("--output", required=True, type=Path)
    restore_cmd = commands.add_parser("restore")
    restore_cmd.add_argument("--bundle", required=True, type=Path)
    restore_cmd.add_argument("--sha256", required=True)
    restore_cmd.add_argument("--index", required=True, type=Path)
    compact_cmd = commands.add_parser("compact")
    compact_cmd.add_argument("--index", required=True, type=Path)
    compact_cmd.add_argument("--sha256", required=True, help="Trusted SHA-256 of the source SQLite file")
    compact_cmd.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            report = pack(args.index, args.output)
        elif args.command == "restore":
            report = restore(args.bundle, args.index, expected_sha256=args.sha256)
        else:
            report = compact_index(args.index, args.output, expected_sha256=args.sha256)
    except (BadZipFile, OSError, sqlite3.Error, ValueError, RuntimeError, DecompressionError) as problem:
        parser.error(str(problem))
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
