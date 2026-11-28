"""Build an offline Windows x64 portable jury ZIP from a verified source kit and PSF's embeddable Python.

Run from the repository root: python -m deploy.pack_portable_jury --kit PATH --python-zip PATH --output NEW.zip
Both expected input digests are independent of their attached manifests. No network or installation is performed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .pack_jury_demo import EDITIONS, EDITIONS_README, write_zip_member
from .verify_jury_kit import _logical_parts, verify_manifest


KIT_SHA = "79839dba94a1410cd8a3db92cf884642c11e7476"
KIT_DIGEST = "83914e0408296edb38ed59a45ee5d21b6031b11f462c71d00af2d79bb129a3b2"
PYTHON_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
# PSF's release signature (.asc) verified with the Windows binary builder's key,
# 7ED10B6531D7C8E1BC296021FC624643487034E5. See docs/astra_track/evidence/r625-portable-jury.json.
PYTHON_DIGEST = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
START = r"""@echo off
setlocal
cd /d "%~dp0" || exit /b 1
"runtime\python.exe" -I -B -X utf8 "app\deploy\verify_jury_kit.py" . || exit /b 1
set "PORT=18726"
if not "%~1"=="" set "PORT=%~1"
"runtime\python.exe" -I -B -X utf8 -c "import runpy,sys; from pathlib import Path; sys.path.extend(str(Path(n).resolve()) for n in ('app','vendor')); runpy.run_module('deploy.softline_jury_demo', run_name='__main__', alter_sys=True)" --port "%PORT%"
exit /b %errorlevel%
"""
README = """# Локальное демо Softline для Windows x64

Распакуйте ZIP целиком в доступную для записи папку и откройте START_PORTABLE.cmd.
В браузере откройте http://127.0.0.1:18726/softline. Адрес менеджера и расположение файла
для входа появятся в терминале. Чтобы выбрать другой порт, запустите START_PORTABLE.cmd 18731.
Ctrl+C останавливает стенд. При следующем запуске папка app/data сохраняет историю.

В комплекте пять учебных карточек. Модельные сервисы отключены. Стенду нужны Windows x64
с системной Universal C Runtime и браузер. Интерпретатор и зависимости включены в ZIP.
Контрольная сумма самого ZIP передаётся отдельно. При старте проверяются все файлы,
перечисленные в MANIFEST.json. Исходный манифест приложения сохранён в app/MANIFEST.json.

Python 3.12.10 x64 взят из официального embeddable ZIP без изменений файлов дистрибутива.
При запуске приложения добавляются локальные каталоги app и vendor. Лицензии Python и
включённых библиотек находятся в runtime/LICENSE.txt, vendor/*dist-info/licenses и app/licenses/browser.
Официальный дистрибутив: https://www.python.org/downloads/release/python-31210/
Лицензирование: https://docs.python.org/3.12/license.html
"""


def sha256_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack(source, destination):
    """Only regular package files; reject Windows path aliases and overlapping files."""
    names = set()
    with ZipFile(source) as archive:
        for entry in archive.infolist():
            name = entry.filename.rstrip("/")
            parts = _logical_parts(name)
            target = destination.joinpath(*parts)
            if (target.is_reserved() or any(Path(p).is_reserved() or p.endswith(".") for p in parts)
                    or (entry.external_attr >> 28) == 10):
                raise ValueError(f"Unsupported archive path: {name}")
            if entry.is_dir():
                continue
            if name.casefold() in names or target.exists():
                raise ValueError(f"Duplicate archive file: {name}")
            names.add(name.casefold())
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    return names


def install_pinned_wheels(app, destination):
    # This kit's lock contains only exact versions. Its only platform marker is for Windows.
    pins = {}
    for line in (app / "requirements.txt").read_text("utf8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"([\w.-]+)==([\w.]+)(?:; sys_platform == 'win32')?", line.strip())
        if not match:
            raise ValueError("The portable pack requires an exact Windows requirements lock")
        name, version = match.groups()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in pins:
            raise ValueError("Duplicate pinned distribution")
        pins[key] = version
    wheels = sorted((app / "wheels").glob("*.whl"))
    for wheel in wheels:
        name, version, tags = wheel.stem.split("-", 2)
        key = re.sub(r"[-_.]+", "-", name).lower()
        if pins.pop(key, None) != version or tags not in {"py3-none-any", "py2.py3-none-any", "cp312-cp312-win_amd64"}:
            raise ValueError(f"Unexpected wheel: {wheel.name}")
        contents = unpack(wheel, destination)
        if any(".data/" in c or c.endswith(".pth") for c in contents):
            raise ValueError(f"Unsupported wheel installation layout: {wheel.name}")
        if not any(".dist-info/licenses/" in c and "license" in c.rsplit("/", 1)[1] for c in contents):
            raise ValueError(f"Packaged license missing: {wheel.name}")
    if pins or not wheels:
        raise ValueError("Required wheel missing")
    return len(wheels)


def build(kit, python_zip, output, *, kit_digest=KIT_DIGEST, source_sha=KIT_SHA):
    output = Path(output).absolute()
    if output.exists():
        raise FileExistsError(output)
    if sha256_file(kit) != kit_digest or sha256_file(python_zip) != PYTHON_DIGEST:
        raise ValueError("Input archive SHA-256 does not match its independently verified pin")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="portable-jury-", dir=output.parent) as tmp:
        package = Path(tmp) / "package"
        app = package / "app"
        files = unpack(kit, app)
        original = json.loads((app / "MANIFEST.json").read_text("utf8"))
        if (verify_manifest(app) != source_sha or original.get("fixture") != "synthetic-r610-evidence-v1-a"
                or original.get("python") != "3.12 win_amd64" or "deploy/verify_jury_kit.py" not in files
                or files != {p.casefold() for p in original["files_sha256"]} | {"manifest.json"}):
            raise ValueError("Unexpected source kit, fixture or unlisted members")
        unpack(python_zip, package / "runtime")
        license_text = (package / "runtime/LICENSE.txt").read_text("utf8")
        if "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" not in license_text:
            raise ValueError("Python license missing")
        wheels = install_pinned_wheels(app, package / "vendor")
        (package / "START_PORTABLE.cmd").write_bytes(START.replace("\n", "\r\n").encode("ascii"))
        editions = EDITIONS in files and "start_editions.cmd" in files
        if editions:
            alternate = START.replace("PORT=18726", "PORT=18727").replace(' --port "%PORT%"', ' --editions --port "%PORT%"')
            (package / "START_EDITIONS.cmd").write_bytes(alternate.replace("\n", "\r\n").encode("ascii"))
        (package / "README_PORTABLE.md").write_bytes((README + (EDITIONS_README if editions else "")).encode("utf8"))
        manifest = {"source_sha": source_sha, "kit_sha256": kit_digest, "python_url": PYTHON_URL,
                    "python_zip_sha256": PYTHON_DIGEST, "fixture": original["fixture"], "files_sha256": {}}
        archive = Path(tmp) / "finished.zip"
        with ZipFile(archive, "x") as target:
            for file in sorted(p for p in package.rglob("*") if p.is_file()):
                name = file.relative_to(package).as_posix()
                content = file.read_bytes()
                manifest["files_sha256"][name] = hashlib.sha256(content).hexdigest()
                write_zip_member(target, name, content)
            write_zip_member(target, "MANIFEST.json", (json.dumps(manifest, indent=2) + "\n").encode("utf8"))
        # Publish only the completed archive and never replace a pre-existing output.
        os.link(archive, output)
    return {"source_sha": source_sha, "sha256": sha256_file(output), "bytes": output.stat().st_size, "wheels": wheels}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--python-zip", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--kit-sha256", default=KIT_DIGEST, help="Separately verified source kit digest")
    parser.add_argument("--source-sha", default=KIT_SHA, help="Source revision agreed for the kit")
    args = parser.parse_args()
    print(json.dumps(build(args.kit, args.python_zip, args.output, kit_digest=args.kit_sha256, source_sha=args.source_sha)))
