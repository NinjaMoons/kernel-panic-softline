"""Persistent loopback jury demo, served by the production Softline application."""
import argparse
from html import escape
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
from tempfile import TemporaryDirectory

from fastapi import Request, Response
import uvicorn

from backend.softline.api import contest_profile
from backend.softline.index import Catalog, build_index
from tools.astra_track.demo_catalog import revision, rows
from .jury_catalog import EDITION_GUIDE, EDITION_REVISION, edition_rows


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT / "data" / "softline" / "jury-demo-v1"
EDITION_STATE = ROOT / "data" / "softline" / "jury-editions-v1"
DEFAULT_PORT = 18726
MARKER = ".softline-jury-v1"
REVISION = revision("a")
APP_ROOT = b'<div id="root"></div>'


def demo_banner(editions):
    tag = EDITION_REVISION if editions else "synthetic-r610"
    title = "подбор редакции · 4 синтетические карточки" if editions else "5 синтетических карточек"
    guide = f"<span>{escape(EDITION_GUIDE)}</span>" if editions else ""
    return f"""<nav data-softline-jury="{tag}" aria-label="Демонстрационный стенд" style="padding:.65rem 1rem;background:#173047;color:white;
font:500 16px/1.4 system-ui;display:flex;flex-wrap:wrap;gap:.45rem 1.4rem;align-items:center">
<strong>Демо для жюри · {title}</strong>{guide}
<a href="/softline" style="color:white">Клиент</a>
<a href="/softline?manager=quote" style="color:white">Менеджер</a></nav>""".encode()


def prepare_state(directory: Path, *, editions=False) -> Path:
    if directory.is_symlink():
        raise ValueError("Выберите обычную папку для стенда.")
    directory = directory.resolve()
    expected_revision = EDITION_REVISION if editions else REVISION
    originals = edition_rows() if editions else rows("a")
    catalog_path = directory / "catalog.sqlite3"
    if not directory.exists():
        directory.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".jury-init-", dir=directory.parent) as tmp:
            stage = Path(tmp) / "jury"
            stage.mkdir(mode=0o700)
            build_index(stage / catalog_path.name, originals, revision=expected_revision)
            with os.fdopen(os.open(stage / "manager-password.txt", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
                file.write(token_urlsafe(24))
            (stage / MARKER).write_text(expected_revision, encoding="ascii")
            try:
                stage.rename(directory)
            except OSError:
                if not directory.is_dir():
                    raise
    if (not directory.is_dir() or any(p.is_symlink() for p in directory.iterdir())
            or not (directory / MARKER).is_file() or (directory / MARKER).read_text("ascii") != expected_revision):
        raise ValueError("В этой папке нет нашего демонстрационного состояния. Укажите новую папку --state-dir.")
    catalog = Catalog(catalog_path)
    manifest = catalog.manifest()
    if (manifest["revision"] != expected_revision or manifest["count"] != len(originals) or
            any(catalog.get(row["offer_id"]) != {**row, "source_revision": expected_revision} for row in originals)):
        raise ValueError("Содержимое учебного каталога изменилось. Укажите новую папку --state-dir.")
    if not (directory / "manager-password.txt").is_file():
        raise ValueError("Файл входа менеджера отсутствует. Восстановите его из своей локальной копии.")
    return directory


def create_demo(root: Path, directory: Path, *, editions=False):
    page = root / "frontend" / "dist" / "index.html"
    if not page.is_file() or APP_ROOT not in page.read_bytes():
        raise ValueError("Сначала соберите frontend командами npm ci и npm run build.")
    state = prepare_state(directory, editions=editions)
    # This launcher owns only its process environment. An inherited product profile must never send a demo question.
    for key in tuple(os.environ):
        if key.startswith(("IK5_", "OPENAI_", "GEMINI_")) or key == "GOOGLE_API_KEY":
            del os.environ[key]
    os.environ.update(
        IK5_ENABLE_LLM="0", IK5_SOFTLINE_INDEX=str(state / "catalog.sqlite3"),
        IK5_SOFTLINE_JOURNAL="1", IK5_SOFTLINE_JOURNAL_DB=str(state / "journal.sqlite3"),
        IK5_SOFTLINE_QUOTE="1", IK5_SOFTLINE_QUOTE_DB=str(state / "quotes.sqlite3"),
        IK5_SOFTLINE_KNOWLEDGE="1", IK5_SOFTLINE_KNOWLEDGE_DB=str(state / "knowledge.sqlite3"),
        IK5_SOFTLINE_SESSION_CONTINUATION="1", IK5_SOFTLINE_SESSION_MEMORY="1",
        IK5_SOFTLINE_SESSION_WORKER_SECONDS="1", IK5_SOFTLINE_REVIEWED_MEMORY="1",
        IK5_MANAGER_PASSWORD=(state / "manager-password.txt").read_text("ascii").strip(),
    )
    app = contest_profile(root)
    banner = demo_banner(editions)

    @app.middleware("http")
    async def label_demo(request: Request, call_next):
        response = await call_next(request)
        if request.method != "GET" or request.url.path != "/softline" or response.status_code != 200:
            return response
        html = b"".join([part async for part in response.body_iterator])
        marked = Response(html.replace(APP_ROOT, banner + APP_ROOT, 1), background=response.background)
        removed = {b"content-length", b"etag", b"last-modified", b"accept-ranges"}
        marked.raw_headers += [(k, v) for k, v in response.raw_headers if k not in removed]
        return marked

    return app


def main():
    parser = argparse.ArgumentParser(description="Локальный конкурсный стенд на пяти синтетических карточках.")
    parser.add_argument("--editions", action="store_true", help=EDITION_GUIDE)
    parser.add_argument("--state-dir", type=Path, help="Постоянная личная папка для демо.")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.port is None:
        args.port = DEFAULT_PORT + 1 if args.editions else DEFAULT_PORT
    if args.state_dir is None:
        args.state_dir = EDITION_STATE if args.editions else DEFAULT_STATE
    if not 1024 <= args.port <= 65535:
        parser.error("Укажите порт от 1024 до 65535.")
    try:
        app = create_demo(ROOT, args.state_dir, editions=args.editions)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    origin = f"http://127.0.0.1:{args.port}"
    print(f"Клиент: {origin}/softline\nМенеджер: {origin}/softline?manager=quote\n"
          f"Локальный файл входа: {args.state_dir.resolve() / 'manager-password.txt'}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
