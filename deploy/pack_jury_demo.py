"""Assemble the local Windows jury demo from one Git commit and a predownloaded wheelhouse.

A pin that already contains the verifier ships that file. Its launcher checks
MANIFEST.json before creating a virtual environment or installing wheels, and
stops when the kit is damaged. Older pins keep the previous launcher and file list.
"""
import argparse
import hashlib
import json
from pathlib import Path
import os
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
VERIFIER = "deploy/verify_jury_kit.py"
EDITIONS = "deploy/jury_catalog.py"
ONEST_DIR = "frontend/src/softline/fonts/onest/"
ONEST_LICENSE = ONEST_DIR + "OFL.txt"
ONEST_LICENSE_SHA256 = "071195d8806e226faeee60259c28ca67b458227af5195a73f5cfcab06e3003bc"
APPROVED_UI_ASSETS = {
    "frontend/src/softline/brand/softline-solutions-rgb.png":
        "92567a325112d633e74ca3aef26517e32b32d83aae3ef26b9c417e86d870b869",
    ONEST_DIR + "Onest-cyrillic.woff2":
        "68e5e01d6265bd68967746d4f5a9d18d0e6cbb5d15583c7082d6384ab1229b27",
    ONEST_DIR + "Onest-latin.woff2":
        "052df74533250c2e0ca0c4bdd32de594e107d99c1648e63820ef9c6142067828",
}
EDITIONS_README = ("\nДля показа выбора редакции откройте START_EDITIONS.cmd и перейдите "
                   "на http://127.0.0.1:18727/softline. Четыре учебные карточки Meridian Studio "
                   "и история этого показа хранятся отдельно. Подсказка с тремя репликами появится над чатом.\n")
RUNTIME_FILES = {
    "requirements.txt", "deploy/softline_jury_demo.py", "tools/astra_track/demo_catalog.py",
    "backend/availability/synthetic.json", "backend/support_workflow/knowledge_synthetic.json",
    "qa-data/products_synthetic.csv", "qa-data/knowledge_synthetic.json",
}
BUILD_FILES = {
    "frontend/index.html", "frontend/package.json", "frontend/package-lock.json",
    "frontend/tsconfig.json", "frontend/vite.config.mjs",
}
START = r"""@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv || exit /b 1
)
".venv\Scripts\python.exe" -m pip --isolated install --no-index --find-links wheels -r requirements.txt || exit /b 1
if "%~1"=="" (
  ".venv\Scripts\python.exe" -m deploy.softline_jury_demo
) else (
  ".venv\Scripts\python.exe" -m deploy.softline_jury_demo --port "%~1"
)
exit /b %errorlevel%
"""
README = """# Локальное демо Softline

Распакуйте архив в отдельную папку на Windows x64 с установленным Python 3.12 x64 и запустите START_DEMO.cmd.
Скрипт устанавливает зависимости из каталога wheels и запускает сервис на этом компьютере.
Если порт занят, запустите START_DEMO.cmd 18731 и откройте указанный в терминале адрес.
Клиент: http://127.0.0.1:18726/softline
Менеджер: http://127.0.0.1:18726/softline?manager=quote
Местоположение созданного пароля менеджера показано в терминале.

Спросите «Какая версия у артикула DEMO-ORBIT?», затем «Где в личном кабинете найти ключи и дистрибутивы?».
В кабинете менеджера откройте обращение и запишите ответ клиенту. Он появится в исходной вкладке покупателя.
Чтобы проверить память, завершите отдельный диалог с вопросом о версии DEMO-ORBIT. В кабинете менеджера опубликуйте предложенный факт. Во втором профиле браузера спросите «Подскажите версию для артикула DEMO-ORBIT?». Источник ответа покажет проверенное знание. После отзыва снова ответит каталог.
Ctrl+C останавливает сервис. Повторный запуск из той же папки сохраняет диалоги.
Используются пять учебных товаров. Модели отключены. Версия исходников и контрольные суммы находятся в MANIFEST.json.
"""


def runtime_file(name):
    return name in RUNTIME_FILES or name in {VERIFIER, EDITIONS} or (name.startswith("backend/") and name.endswith(".py"))


def archive_paths(include_verifier, editions=False):
    paths = ["backend", "frontend/src", *sorted(BUILD_FILES | RUNTIME_FILES)]
    if include_verifier:
        paths.append(VERIFIER)
    if editions:
        paths.append(EDITIONS)
    return paths


def pin_has_file(sha, name, repo):
    completed = subprocess.run(
        ["git", "ls-tree", "--name-only", sha, "--", name],
        cwd=repo, check=True, capture_output=True, text=True,
    )
    return completed.stdout.strip() == name


def pin_has_verifier(sha, repo=ROOT):
    return pin_has_file(sha, VERIFIER, repo)


def start_script(include_verifier):
    if not include_verifier:
        return START
    lines = START.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith("cd /d "):
            lines.insert(index + 1, "py -3.12 -m deploy.verify_jury_kit . || exit /b 1\n")
            return "".join(lines)
    raise ValueError("Launcher is missing its working-directory command")


def launcher_bytes(include_verifier, *, editions=False):
    text = start_script(include_verifier)
    if editions:
        text = text.replace("-m deploy.softline_jury_demo", "-m deploy.softline_jury_demo --editions")
    return text.replace("\n", "\r\n").encode("ascii")


def build_file(name):
    return name in BUILD_FILES or name in APPROVED_UI_ASSETS or name == ONEST_LICENSE or (
        name.startswith("frontend/src/") and name.endswith((".ts", ".tsx", ".css", ".svg"))
    )


def approved_ui_outputs(stage):
    """Ship the Vite output only if it matches the approved source byte for byte."""
    files = {}
    asset_dir = stage / "frontend/dist/assets"
    for source_name, digest in APPROVED_UI_ASSETS.items():
        source = stage / source_name
        if not source.is_file():  # Older pins predate this asset.
            continue
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected content for approved UI asset {source_name}")
        pattern = re.compile(re.escape(source.stem) + r"-[\w-]+" + re.escape(source.suffix))
        emitted = [p for p in asset_dir.glob("*") if p.is_file() and pattern.fullmatch(p.name)]
        if len(emitted) != 1 or hashlib.sha256(emitted[0].read_bytes()).hexdigest() != digest:
            raise ValueError(f"Missing or changed Vite output for {source_name}")
        files[emitted[0].relative_to(stage).as_posix()] = emitted[0]
    if any(path.suffix == ".woff2" for path in files.values()):
        license_file = stage / ONEST_LICENSE
        if not license_file.is_file() or hashlib.sha256(license_file.read_bytes()).hexdigest() != ONEST_LICENSE_SHA256:
            raise ValueError("Missing or changed Onest OFL license")
        files["licenses/browser/Onest-OFL.txt"] = license_file
    return files


def write_zip_member(archive, name, content):
    # A fixed ZIP timestamp also makes independent rebuilds comparable.
    info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    archive.writestr(info, content)


def build(sha, wheelhouse, output):
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Use the full source commit SHA")
    if (os.name != "nt" or sys.maxsize <= 2 ** 32 or platform.machine().lower() not in {"amd64", "x86_64"}
            or sys.version_info[:2] != (3, 12)):
        raise ValueError("Build this Windows x64 kit with 64-bit Python 3.12 on Windows")
    wheelhouse = wheelhouse.resolve(strict=True)
    output = output.absolute()
    if output.exists():
        raise FileExistsError(output)
    npm = shutil.which("npm.cmd")
    if not npm:
        raise ValueError("npm is required on the build host")
    output.parent.mkdir(parents=True, exist_ok=True)
    include_verifier = pin_has_verifier(sha)
    editions = pin_has_file(sha, EDITIONS, ROOT)
    with TemporaryDirectory(prefix="softline-jury-", dir=output.parent) as staging:
        stage = Path(staging)
        source = stage / "source.zip"
        subprocess.run(["git", "archive", "--format=zip", "-o", str(source), sha, "--",
                        *archive_paths(include_verifier, editions)], cwd=ROOT, check=True)
        with ZipFile(source) as snapshot:
            for name in snapshot.namelist():
                if runtime_file(name) or build_file(name):
                    dest = stage / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(snapshot.read(name))
        frontend = stage / "frontend"
        build_env = {key: value for key, value in os.environ.items()
                     if not key.upper().startswith(("VITE_", "OPENAI_", "GEMINI_", "IK5_"))
                     and key.upper() not in {"GOOGLE_API_KEY", "NODE_OPTIONS"}}
        subprocess.run([npm, "ci", "--offline", "--no-audit", "--no-fund"], cwd=frontend, env=build_env, check=True)
        subprocess.run([npm, "run", "build"], cwd=frontend, env=build_env, check=True)
        # pip copies only the supported, pinned distributions into the kit, never an entire local cache.
        subprocess.run([sys.executable, "-m", "pip", "--isolated", "download", "--disable-pip-version-check",
                        "--no-index", "--find-links", str(wheelhouse), "--only-binary=:all:", "--dest", "wheels",
                        "-r", "requirements.txt"], cwd=stage, check=True)
        members = {f.relative_to(stage).as_posix(): f for f in (stage / "backend").rglob("*.py")}
        for name in RUNTIME_FILES:
            members[name] = stage / name
        for f in (stage / "wheels").glob("*.whl"):
            members["wheels/" + f.name] = f
        for package in ("react", "react-dom", "scheduler"):
            members[f"licenses/browser/{package}.txt"] = frontend / "node_modules" / package / "LICENSE"
        for f in (frontend / "dist").rglob("*"):
            if f.is_file() and f.suffix in {".html", ".css", ".js", ".svg"}:
                members[f.relative_to(stage).as_posix()] = f
        members.update(approved_ui_outputs(stage))
        if include_verifier:
            verifier = stage / VERIFIER
            if not verifier.is_file():
                raise ValueError("Pinned source is missing deploy/verify_jury_kit.py")
            members[VERIFIER] = verifier
        members["START_DEMO.cmd"] = launcher_bytes(include_verifier)
        if editions:
            members[EDITIONS] = stage / EDITIONS
            members["START_EDITIONS.cmd"] = launcher_bytes(include_verifier, editions=True)
        members["README.md"] = (README + (EDITIONS_README if editions else "")).encode("utf-8")
        bundle = stage / "demo.zip"
        hashes = {}
        with ZipFile(bundle, "x") as archive:
            for name, item in sorted(members.items()):
                content = item.read_bytes() if isinstance(item, Path) else item
                write_zip_member(archive, name, content)
                hashes[name] = hashlib.sha256(content).hexdigest()
            manifest = {"source_sha": sha, "python": "3.12 win_amd64", "fixture": "synthetic-r610-evidence-v1-a",
                        "files_sha256": hashes}
            write_zip_member(archive, "MANIFEST.json", (json.dumps(manifest, indent=2) + "\n").encode())
        with bundle.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        os.link(bundle, output)
    return {"source_sha": sha, "sha256": digest, "bytes": output.stat().st_size, "members": len(hashes) + 1}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.sha, args.wheelhouse, args.output)))
