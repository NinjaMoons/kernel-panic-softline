"""Check an unpacked Softline jury kit against the MANIFEST.json shipped inside it.

SHA-256 of each declared file shows whether that file was damaged or swapped
relative to the attached manifest. It is not a supplier signature: the manifest
travels in the same folder, and anyone who can edit the folder can recompute it.

The check does not unpack archives, modify the kit, or use the network.
``MANIFEST.json`` is read only up to its size limit plus one byte.
Paths created after START_DEMO — runtime ``data/``, ``.venv``, and any other
name absent from ``files_sha256`` — are ignored. Every declared path is read
as a stream and must match. A required wheel (``wheels/*.whl``) or client file
(``frontend/dist/``) that is missing or altered fails, as does any other
declared file. Absolute paths, ``..``, a symlink that resolves outside the
folder, a false digest, and duplicate paths fail as well.

``verify_manifest`` returns the full 40-character ``source_sha`` or raises
``ValueError``.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path


_SHA = re.compile(r"[a-f0-9]{40}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_COMPONENT = re.compile(r"[A-Za-z0-9._+-]+")
_MANIFEST_LIMIT = 1_048_576
_CHUNK = 1024 * 1024


def verify_manifest(folder: Path) -> str:
    if not isinstance(folder, Path):
        raise ValueError("folder должен быть pathlib.Path")
    if not folder.is_dir():
        raise ValueError("папка комплекта не найдена")
    root = folder.resolve(strict=True)
    declared = _load_manifest(_read_manifest(root))
    source_sha = declared["source_sha"]
    for name, expected in declared["files_sha256"].items():
        # The digest catches damage relative to the attached manifest. It is not a supplier signature.
        actual = _stream_sha256(_contained_file(root, name))
        if not hmac.compare_digest(actual, expected):
            raise ValueError(f"повреждение: {_subject(name)}")
    return source_sha


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m deploy.verify_jury_kit",
        description=(
            "Сверить распакованный комплект жюри с приложенным MANIFEST.json. "
            "Хеш файла помогает выявить повреждение и не является подписью поставщика."
        ),
    )
    parser.add_argument("folder", type=Path, help="Распакованная папка комплекта")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return 2 if code is None else int(code)
    try:
        print(verify_manifest(args.folder))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def _load_manifest(raw: bytes) -> dict:
    if len(raw) > _MANIFEST_LIMIT:
        raise ValueError("MANIFEST.json слишком большой")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("MANIFEST.json не в UTF-8") from exc
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ValueError("MANIFEST.json не является JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("MANIFEST.json должен быть объектом")
    source_sha = data.get("source_sha")
    files = data.get("files_sha256")
    if not isinstance(source_sha, str) or _SHA.fullmatch(source_sha) is None:
        raise ValueError("source_sha должен быть полным идентификатором из 40 шестнадцатеричных знаков")
    if not isinstance(files, dict) or not files:
        raise ValueError("files_sha256 должен перечислять файлы комплекта")
    seen: dict[str, str] = {}
    checked: dict[str, str] = {}
    for name, digest in files.items():
        _logical_parts(name)
        if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
            raise ValueError(f"неверный digest: {name}")
        token = os.path.normcase(name)
        if token in seen:
            raise ValueError(f"повторяющийся путь: {name}")
        seen[token] = name
        checked[name] = digest
    return {"source_sha": source_sha, "files_sha256": checked}


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"повторяющийся путь: {key}")
        values[key] = value
    return values


def _logical_parts(name: str) -> tuple[str, ...]:
    if not isinstance(name, str) or name == "" or any(char in name for char in "\\\0:"):
        raise ValueError(f"запрещённый путь: {name}")
    if name.startswith("/") or name != name.strip():
        raise ValueError(f"запрещённый путь: {name}")
    parts = tuple(name.split("/"))
    if any(part in {"", ".", ".."} or _COMPONENT.fullmatch(part) is None for part in parts):
        raise ValueError(f"запрещённый путь: {name}")
    return parts


def _read_manifest(root: Path) -> bytes:
    path = _contained_file(root, "MANIFEST.json")
    try:
        with path.open("rb") as handle:
            # One extra byte distinguishes a file at the limit from a larger one.
            return handle.read(_MANIFEST_LIMIT + 1)
    except OSError as exc:
        raise ValueError("не удалось прочитать MANIFEST.json") from exc


def _contained_file(root: Path, name: str) -> Path:
    parts = _logical_parts(name)
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            if not _is_inside(root, _resolve(current, name)):
                raise ValueError(f"симлинк выходит за пределы комплекта: {name}")
        elif not current.exists():
            raise ValueError(f"нет файла: {_subject(name)}")
    resolved = _resolve(current, name)
    if not _is_inside(root, resolved):
        raise ValueError(f"путь выходит за пределы комплекта: {name}")
    if not resolved.is_file():
        raise ValueError(f"объявленный путь не файл: {name}")
    return resolved


def _resolve(path: Path, name: str) -> Path:
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"не удалось прочитать: {_subject(name)}") from exc


def _is_inside(root: Path, candidate: Path) -> bool:
    root_key = os.path.normcase(str(root))
    candidate_key = os.path.normcase(str(candidate))
    try:
        return os.path.commonpath((root_key, candidate_key)) == root_key
    except ValueError:
        return False


def _stream_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _subject(name: str) -> str:
    if name.startswith("wheels/") and name.endswith(".whl"):
        return f"обязательное колесо {name}"
    if name.startswith("frontend/dist/"):
        return f"обязательный клиент {name}"
    return f"объявленный файл {name}"


if __name__ == "__main__":
    sys.exit(main())
