"""Quote drafts and a local price-clarification queue for the contest profile."""

from collections import defaultdict
from collections.abc import Mapping
from contextlib import closing, contextmanager, nullcontext
from datetime import date
from decimal import Decimal
from hashlib import sha256
from hmac import compare_digest, digest as sign
from html import escape
import json
from pathlib import Path
import re
from secrets import token_bytes
import sqlite3
from time import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from backend.access import Access
from backend.domain import Order, money, reopen_terms
from backend.store import now, rows

from .commercial import commercial_policy
from .billing import BillingBasis, calculate, invoice_html
from .journal import _redact
from .quote_fit import append_fit, retained_requirements
from .snapshots import SnapshotError


PREFIX = "/api/softline/quote"
PRICE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")
CURRENCY = {"RUR": "RUB", "RUB": "RUB", "USD": "USD", "EUR": "EUR", "CNY": "CNY"}
UNKNOWN = {"", "-", "нет данных", "не указано", "другое или отсутствует", "unknown", "n/a"}
STALE = "Каталог или условия изменились. Обновите предпросмотр и подтвердите заново."
PURCHASE_LABELS = ("Минимальная покупка", "Минимальная партия", "Минимальное количество заказа")
PURCHASE_DESCRIPTION = re.compile(
    r"\b(?:" + "|".join(PURCHASE_LABELS) + r")\s*:[ \t]*([^•;\r\n<>]*)",
    re.IGNORECASE,
)
PURCHASE_RANGE = re.compile(
    r"(?:от\s+|не\s+менее\s+)?([1-9][0-9]{0,5})(?:\s*(?:до\s+|[-–—]\s*)([1-9][0-9]{0,5}))?"
    r"(?:\s*(?:шт\.?|штук|ед\.?|единиц|лицензи(?:я|и|й)))?",
    re.IGNORECASE,
)
# A separate price clause followed only by the edition name, e.g. «версии Office Expert».
SINGLE_LICENSE_PRICE = re.compile(
    r",\s*(?i:стоимость 1 лицензии (?:для )?версии) [A-Z][a-z]+(?: [A-Z][a-z]+)?\Z"
)
UNIT_FIELDS = ("Единица измерения", "Единица лицензирования")


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    offer_id: str = Field(min_length=1, max_length=160)
    quantity: int = Field(default=1, ge=1, le=10000, strict=True)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    items: list[Line] = Field(min_length=1, max_length=12)
    requirements: str | None = Field(default=None, max_length=1000)
    customer: str | None = Field(default=None, max_length=160)
    history: list[str] = Field(default_factory=list, max_length=8)
    session_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)


class Confirmation(Selection):
    request_id: UUID
    confirmation: str = Field(pattern=r"^[0-9]{1,12}\.[a-f0-9]{64}$", max_length=77)
    confirmed: Literal[True]


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: SecretStr = Field(max_length=4096)


class InvoiceConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: UUID
    confirmed: bool = Field(strict=True)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _known(value):
    return isinstance(value, str) and value.strip().casefold() not in UNKNOWN


def _availability(offer: dict) -> bool | None:
    value = offer.get("available")
    if isinstance(value, str):
        value = {"true": True, "false": False}.get(value.strip().casefold())
    return value if isinstance(value, bool) else None


def _attr(offer, *keys):
    values = offer.get("attrs") or {}
    return next((values[key].strip() for key in keys if _known(values.get(key))), None)


def _source_url(value):
    if isinstance(value, str):
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.scheme in {"http", "https"} and url.hostname == "store.softline.ru" and not url.username:
            return value
    return None


def _purchase_limits(offer: dict) -> list[dict]:
    evidence = []
    for label in PURCHASE_LABELS:
        if value := _attr(offer, label):
            evidence.append((f"attrs.{label}", value, value))
    for match in PURCHASE_DESCRIPTION.finditer(str(offer.get("description") or "")):
        evidence.append(("description", match[1].strip(), match[0].strip()))

    limits = []
    for locator, value, excerpt in evidence:
        parsed = PURCHASE_RANGE.fullmatch(value)
        minimum = int(parsed[1]) if parsed else None
        maximum = int(parsed[2]) if parsed and parsed[2] else None
        if maximum is not None and maximum < minimum:
            minimum = maximum = None
        limits.append({"locator": locator, "value": excerpt[:160], "minimum": minimum, "maximum": maximum})
    return limits


def catalog_price_parts(offer: Mapping) -> tuple[Decimal | None, str | None]:
    """Parse the catalog amount and currency separately, retaining the quote's unresolved-field semantics."""
    reported = str(offer.get("price") or "")
    price = Decimal(reported) if PRICE.fullmatch(reported) else None
    price = price if price and price > 0 else None
    currency = CURRENCY.get(str(offer.get("currency") or "").strip().upper())
    return price, currency


def catalog_display_price(offer: Mapping) -> dict[str, str] | None:
    price, currency = catalog_price_parts(offer)
    if price is None or currency is None:
        return None
    return {"amount": money(price), "currency": currency}


def _line(offer: dict, quantity: int) -> dict:
    price, currency = catalog_price_parts(offer)
    period = _attr(offer, "Срок действия", "Период лицензии")
    unit = _attr(offer, *UNIT_FIELDS)
    available = _availability(offer)
    source = _source_url(offer.get("url"))
    limits = _purchase_limits(offer)
    unresolved = list(dict.fromkeys(
        f"количество по условию каталога «{bound['value']}»"
        for bound in limits
        if bound["minimum"] is None or quantity < bound["minimum"]
        or (bound["maximum"] is not None and quantity > bound["maximum"])
    ))
    if SINGLE_LICENSE_PRICE.search(offer["name"].strip()):
        structured_units = [_attr(offer, field) for field in UNIT_FIELDS]
        if any(value and value.casefold() != "лицензия" for value in structured_units):
            unit = None
            unresolved.append("противоречивые сведения о единице цены")
        elif available is True and source:
            unit = "лицензия"
    notices = ["нет в наличии"] if available is False else []
    if unresolved:
        price = None
    else:
        if price is None:
            unresolved.append("цена")
        if not currency:
            unresolved.append("валюта")
        if not unit and quantity > 1:
            unresolved.append("единица для выбранного количества")
    line_total = price * quantity if price is not None and not unresolved else None
    return {
        "offer_id": offer["offer_id"], "name": offer["name"],
        "vendor_code": offer.get("vendor_code"), "url": source,
        "family": offer.get("family") or offer.get("group_id"),
        "version": offer.get("version") if _known(offer.get("version")) else None,
        "license_type": _attr(offer, "Тип лицензии", "Модель лицензирования"),
        "quantity": quantity, "unit": unit, "period": period, "available": available,
        "price": money(price) if price is not None else None, "currency": currency,
        "amount": money(line_total) if line_total is not None else None,
        "unresolved": unresolved, "notices": notices,
        **({"quantity_limits": limits} if limits else {}),
    }


def _snapshot(catalog, body: Selection, fit_context=None, prior=None):
    ids = [item.offer_id for item in body.items]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Объедините повторяющиеся позиции в одну строку.")
    if any(len(entry) > 500 for entry in body.history):
        raise HTTPException(422, "Строка истории слишком длинная.")
    revision = catalog.manifest()["revision"]
    lines = []
    subtotals = defaultdict(Decimal)
    for item in body.items:
        offer = catalog.get(item.offer_id)
        if offer is None:
            raise HTTPException(404, "Позиция каталога не найдена.")
        if revision != offer["source_revision"]:
            raise HTTPException(409, STALE)
        line = _line(offer, item.quantity)
        append_fit(catalog, revision, line, fit_context)
        lines.append(line)
        if line["amount"] is not None:
            subtotals[line["currency"]] += Decimal(line["amount"])
    if revision != catalog.manifest()["revision"]:
        raise HTTPException(409, STALE)
    policy = commercial_policy(" ".join(
        part for part in (body.requirements, *body.history) if isinstance(part, str)
    ))
    deal = {}
    review = None
    if body.session_id is not None:
        deal["deal_version"] = 1 if prior is None else prior["deal_version"] + 1
    if prior is not None:
        old = json.loads(prior["payload"])
        deal["supersedes"] = prior["id"]
        def commercial_order(rows, customer):
            return Order(items={row["offer_id"]: row["quantity"] for row in rows}, payer_id=customer)
        changed = reopen_terms(commercial_order(old["lines"], old.get("customer")),
                               commercial_order(lines, body.customer))
        old_policy = commercial_policy(" ".join(filter(None, (old.get("requirements"), *old.get("history", [])))))
        if old.get("terms_under_review") or old.get("billing") or (changed and (old_policy.percent is not None or old_policy.reason)):
            review = "После изменения сделки скидка и условия оплаты требуют повторного согласования."
            deal["terms_under_review"] = True
            basis = (old.get("billing") or {}).get("basis", old.get("previous_billing_terms", {}))
            if basis:
                deal["previous_billing_terms"] = {k: basis[k] for k in ("discount_percent", "vat_included_percent", "due") if k in basis}
    discount_percent = None
    if policy.percent is not None and review is None:
        factor = (Decimal(100) - policy.percent) / Decimal(100)
        subtotals = defaultdict(Decimal)
        for line in lines:
            if line["amount"] is None:
                continue
            discounted = money(Decimal(line["amount"]) * factor)
            line["amount"] = discounted
            line["discount_percent"] = f"{policy.percent:f}"
            subtotals[line["currency"]] += Decimal(discounted)
        discount_percent = f"{policy.percent:f}"
    pending = [
        {"offer_id": line["offer_id"], "fields": line["unresolved"]}
        for line in lines if line["unresolved"]
    ]
    if policy.reason:
        pending.append({"offer_id": lines[0]["offer_id"], "fields": [policy.reason]})
    if review:
        pending.append({"offer_id": lines[0]["offer_id"], "fields": [review]})
    return {
        **deal,
        "catalog_revision": revision,
        "lines": lines, "known_subtotals": {currency: money(total) for currency, total in subtotals.items()},
        "total": None, "vat": None, "payment_terms": None, "delivery_terms": None,
        "valid_until": None, "customer": body.customer,
        "requirements": body.requirements, "history": body.history,
        "status": "needs_manager" if pending else "draft_ready",
        "manager_question": pending,
        "discount_percent": discount_percent,
    }


def _signature(secret, owner, expires, snapshot, session_id=None, context=None):
    signed = [owner, expires, snapshot]
    if session_id is not None:
        signed.extend([str(session_id), context.requirements])
    return sign(secret, _json(signed).encode(), "sha256").hex()


@contextmanager
def _db(path, *, write=False):
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as connection:
        connection.row_factory = sqlite3.Row
        if write:
            connection.execute("BEGIN IMMEDIATE")
        with connection:
            yield connection


def _initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with _db(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS softline_quote_requests (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                request_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                confirmation_digest TEXT,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload TEXT NOT NULL,
                UNIQUE(owner, request_id)
            )
        """)
        if not any(column["name"] == "confirmation_digest" for column in db.execute(
            "PRAGMA table_info(softline_quote_requests)"
        )):
            # Existing receipts have only the request fingerprint and cannot be backfilled.
            db.execute("ALTER TABLE softline_quote_requests ADD COLUMN confirmation_digest TEXT")
        columns = {column["name"] for column in db.execute("PRAGMA table_info(softline_quote_requests)")}
        if "deal_session" not in columns:
            db.execute("ALTER TABLE softline_quote_requests ADD COLUMN deal_session TEXT")
        if "deal_version" not in columns:
            db.execute("ALTER TABLE softline_quote_requests ADD COLUMN deal_version INTEGER")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS softline_deal_versions
                      ON softline_quote_requests(owner, deal_session, deal_version)
                      WHERE deal_session IS NOT NULL""")
        db.execute("""
            CREATE INDEX IF NOT EXISTS softline_quote_manager
                ON softline_quote_requests(status, created_at DESC)
        """)
        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS softline_quote_confirmation
                ON softline_quote_requests(owner, confirmation_digest)
                WHERE confirmation_digest IS NOT NULL
        """)


def _with_redacted_context(snapshot):
    safe = dict(snapshot)
    if isinstance(safe.get("requirements"), str):
        safe["requirements"] = _redact(safe["requirements"], 1000)
    if isinstance(safe.get("history"), list):
        safe["history"] = [_redact(turn, 500) for turn in safe["history"]]
    return safe


def _public(row):
    return {
        **_with_redacted_context(json.loads(row["payload"])),
        "id": row["id"], "created_at": row["created_at"], "status": row["status"],
        "document_url": f"{PREFIX}/requests/{row['id']}/document",
    }


def _draft(current, *, title="Черновик коммерческого предложения"):
    def escaped(value):
        return escape(str(value)) if value is not None else "Требует уточнения"

    def persisted_reasons(line):
        if "unresolved" in line or "notices" in line:
            values = [*(line.get("notices") or []), *(line.get("unresolved") or [])]
        else:
            offer_id = line.get("offer_id")
            values = []
            for item in current.get("manager_question") or []:
                if isinstance(item, dict) and item.get("offer_id") == offer_id:
                    values = item.get("fields") or []
                    break
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, (list, tuple)):
            return ""
        reasons = [escape(str(item)) for item in values if item is not None and str(item) != ""]
        if line.get("fit_status") == "not_assessed":
            reasons.append("Пригодность для условий консультации не проверена.")
        for warning in line.get("fit_warnings", []):
            source = warning["source"]
            if url := _source_url(source.get("url")):
                reasons.append(f'<a href="{escape(url, quote=True)}">Карточка товара'
                               f' ({escape(source["locator"])})</a>')
        return ", ".join(reasons)

    def money_cell(line, key):
        return escaped(line.get(key))

    table = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in (
            escaped(line.get("vendor_code") or line.get("offer_id")),
            escaped(line.get("name")),
            escaped(line.get("quantity")),
            escaped(line.get("unit")),
            escaped(line.get("period")),
            money_cell(line, "price"),
            escaped(line.get("currency")),
            money_cell(line, "amount"),
            persisted_reasons(line),
        )) + "</tr>"
        for line in current.get("lines") or []
    )
    confirmed = []
    subtotals = current.get("known_subtotals")
    if isinstance(subtotals, dict):
        confirmed = [
            f"<li>{escape(str(amount))} {escape(str(currency))}</li>"
            for currency, amount in subtotals.items()
            if currency is not None and amount is not None
        ]
    breakdown = (
        '<p>Подтверждённые суммы по валютам</p><ul>' + "".join(confirmed) + "</ul>"
        if confirmed else "<p>Нет подтверждённых сумм.</p>"
    )
    created = current.get("created_at")
    date = created[:10] if isinstance(created, str) else None
    discount = current.get("discount_percent")
    discount_note = f"<p>Скидка агента — {escape(str(discount))}%.</p>" if discount else ""
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>body{{font:16px system-ui;max-width:960px;margin:2rem auto;padding:1rem}}
table{{border-collapse:collapse;width:100%}} td,th{{border:1px solid #bcc3ce;padding:.5rem;text-align:left}}</style>
<h1>{escape(title)}</h1>
<p>Расчёт по цене снимка каталога. Клиент получает его без отдельного подтверждения менеджера.</p>
<p>Срок поставки не обещан. Его называет менеджер.</p>
{discount_note}
<p>Заказчик — {escaped(current.get('customer'))}<br>
Дата — {escaped(date)}<br>Ревизия каталога — {escaped(current.get('catalog_revision'))}</p>
<table><thead><tr><th>Артикул</th><th>Наименование</th><th>Количество</th><th>Единица</th>
<th>Период</th><th>Цена</th><th>Валюта</th><th>Сумма</th><th>Причина</th></tr></thead>
<tbody>{table}</tbody></table>
{breakdown}
<p>НДС, окончательный итог, условия оплаты и срок действия требуют уточнения. Срок поставки называет менеджер.</p>
</html>"""


def mount_quote(app, catalog, db_path: Path, *, access: Access, commit_guard=None, journal_provider=None):
    """Add only quote routes. The legacy commerce and automation routers remain independent."""
    if not access.protected:
        raise ValueError("Quote routes require protected access.")
    path = Path(db_path)
    _initialize(path)
    secret = token_bytes(32)
    router = APIRouter(prefix=PREFIX, dependencies=[Depends(access.check_origin)])

    def owner(request: Request):
        bound = access.client_owner(request)
        if bound is None:
            raise HTTPException(401, "Сначала откройте форму черновика.")
        return bound

    def bound_context(client, body):
        if body.session_id is None:
            return None
        journal = journal_provider() if journal_provider is not None else None
        return retained_requirements(journal, client, body.session_id)

    def current_deal(db, client, session_id):
        if session_id is None:
            return None
        return db.execute("""SELECT id, deal_version, payload FROM softline_quote_requests
                             WHERE owner=? AND deal_session=? ORDER BY deal_version DESC LIMIT 1""",
                          (client, str(session_id))).fetchone()

    @router.get("/access")
    def bootstrap(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return access.bootstrap(request, response)

    @router.post("/preview")
    def preview(body: Selection, request: Request, response: Response):
        client = owner(request)
        context = bound_context(client, body)
        with _db(path) as db:
            snapshot = _snapshot(catalog(), body, context, current_deal(db, client, body.session_id))
        expires = int(time()) + 900
        token = _signature(secret, client, expires, snapshot, body.session_id, context)
        response.headers["Cache-Control"] = "no-store"
        return {**_with_redacted_context(snapshot), "confirmation": f"{expires}.{token}"}

    @router.post("/confirm")
    def confirm(body: Confirmation, request: Request, response: Response):
        client = owner(request)
        response.headers["Cache-Control"] = "no-store"
        request_id = str(body.request_id)
        fingerprint = sha256(body.model_dump_json().encode()).hexdigest()
        expiry, token = body.confirmation.split(".", 1)
        expires = int(expiry)
        confirmation_digest = sha256(f"{expires}.{token}".encode("ascii")).hexdigest()
        with _db(path, write=True) as db:
            previous = db.execute(
                "SELECT * FROM softline_quote_requests WHERE owner=? AND request_id=?", (client, request_id)
            ).fetchone()
            if previous is not None:
                if previous["fingerprint"] != fingerprint:
                    raise HTTPException(409, "Этот идентификатор уже использован другой заявкой.")
                return _public(previous)
            if db.execute(
                "SELECT 1 FROM softline_quote_requests WHERE owner=? AND confirmation_digest=?",
                (client, confirmation_digest),
            ).fetchone() is not None:
                raise HTTPException(409, "Это подтверждение уже использовано. Повторите исходную заявку.")
            if expires <= time():
                raise HTTPException(409, "Время подтверждения истекло. Обновите предпросмотр.")
            context = bound_context(client, body)
            try:
                active = catalog()
                prior = current_deal(db, client, body.session_id)
                snapshot = _snapshot(active, body, context, prior)
            except HTTPException as error:
                if error.status_code == 404:
                    raise HTTPException(409, STALE) from error
                raise
            if not compare_digest(token, _signature(secret, client, expires, snapshot, body.session_id, context)):
                raise HTTPException(409, STALE)
            record = {
                "id": str(uuid4()), "owner": client, "request_id": request_id,
                "fingerprint": fingerprint, "confirmation_digest": confirmation_digest,
                "status": snapshot["status"], "created_at": now(),
                "payload": _json(_with_redacted_context(snapshot)),
                "deal_session": str(body.session_id) if body.session_id else None,
                "deal_version": snapshot.get("deal_version"),
            }
            if prior is not None:
                db.execute("UPDATE softline_quote_requests SET status='superseded' WHERE id=?", (prior["id"],))
            db.execute("""
                INSERT INTO softline_quote_requests
                    (id, owner, request_id, fingerprint, confirmation_digest, status, created_at, payload,
                     deal_session, deal_version)
                VALUES (:id, :owner, :request_id, :fingerprint, :confirmation_digest, :status, :created_at, :payload,
                        :deal_session, :deal_version)
            """, record)
            if commit_guard is not None:
                try:
                    with commit_guard(active.path, snapshot["catalog_revision"]) as current:
                        if not current:
                            raise HTTPException(409, STALE)
                        # The row first becomes visible while publication of another generation is excluded.
                        db.commit()
                except SnapshotError as error:
                    raise HTTPException(503, "Не удалось сверить текущий каталог. Повторите подтверждение.") from error
        return _public(record)

    def owned(request_id, request):
        with _db(path) as db:
            row = db.execute(
                "SELECT * FROM softline_quote_requests WHERE id=? AND owner=?",
                (str(request_id), owner(request)),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Заявка не найдена.")
        return _public(row)

    @router.get("/requests/{request_id}")
    def status(request_id: UUID, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return owned(request_id, request)

    def _html(body, filename):
        return Response(
            body, media_type="text/html",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            },
        )

    @router.get("/requests/{request_id}/document")
    def document(request_id: UUID, request: Request):
        current = owned(request_id, request)
        if current["status"] == "superseded":
            raise HTTPException(409, "КП утратило силу. Откройте актуальную версию сделки.")
        return _html(_draft(current), "softline-quote-draft.html")

    @contextmanager
    def billing_target(request_id, client=None, *, write=False, legacy_draft=False):
        with _db(path, write=write) as db:
            if not write:
                db.execute("BEGIN")
            row = db.execute("SELECT * FROM softline_quote_requests WHERE id=?", (str(request_id),)).fetchone()
            if row is None or (client is not None and row["owner"] != client):
                raise HTTPException(404, "Заявка не найдена.")
            latest = current_deal(db, row["owner"], row["deal_session"])
            sessionless_draft = legacy_draft and row["deal_session"] is None and not write
            if row["status"] == "superseded" or (not sessionless_draft and (latest is None or latest["id"] != row["id"])):
                raise HTTPException(409, "Для счёта нужна текущая версия сделки.")
            current = _public(row)
            active = catalog()
            revision = current["catalog_revision"]
            if active.manifest()["revision"] != revision:
                raise HTTPException(409, STALE)
            guard = commit_guard(active.path, revision) if commit_guard else nullcontext(True)
            try:
                with guard as valid:
                    if not valid:
                        raise HTTPException(409, STALE)
                    for line in current["lines"]:
                        offer = active.get(line["offer_id"])
                        if offer is None or offer["source_revision"] != revision:
                            raise HTTPException(409, STALE)
                        fresh = _line(offer, line["quantity"])
                        if any(line.get(key) != fresh.get(key) for key in set(fresh) | {"quantity_limits"} if key != "amount"):
                            raise HTTPException(409, STALE)
                    yield current
                    if write:
                        payload = json.loads(row["payload"])
                        payload["billing"] = current["billing"]
                        db.execute("UPDATE softline_quote_requests SET payload=?, status=? WHERE id=?",
                                   (_json(payload), current["status"], row["id"]))
                        db.commit()
            except SnapshotError as error:
                raise HTTPException(503, "Не удалось сверить текущий каталог.") from error

    @router.post("/manager/requests/{request_id}/billing", dependencies=[Depends(access.require_manager)])
    def propose_billing(request_id: UUID, body: BillingBasis, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with billing_target(request_id, write=True) as current:
            proposal = calculate(current, body)
            previous = current.get("billing") or {}
            if any(previous.get(k) != v for k, v in proposal.items()):
                current["billing"] = {**proposal, "proposal_id": str(uuid4()), "accepted": False}
                if previous.get("accepted"):
                    current["status"] = "needs_manager"
        return current

    @router.post("/requests/{request_id}/accept-invoice")
    def accept_invoice(request_id: UUID, body: InvoiceConsent, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with billing_target(request_id, owner(request), write=True) as current:
            bill = current.get("billing") or {}
            if not body.confirmed or bill.get("proposal_id") != str(body.proposal_id):
                raise HTTPException(409, "Подтвердите именно текущую сумму и условия счёта.")
            if not bill["accepted"]:
                if date.fromisoformat(bill["basis"]["due"]) < date.today():
                    raise HTTPException(409, "Срок оплаты истёк. Запросите новые условия.")
                bill["accepted"] = True
            current["status"] = "invoice_accepted"
        return current

    @router.get("/requests/{request_id}/invoice")
    def invoice(request_id: UUID, request: Request):
        with billing_target(request_id, owner(request), legacy_draft=True) as current:
            if not current.get("deal_version") and not current.get("billing") and current["status"] in {"draft_ready", "agent_closed"}:
                return _html(_draft(current, title="Счёт не выставлен · предварительный расчёт, не для оплаты"),
                             "softline-estimate-draft.html")
            if not (current.get("billing") or {}).get("accepted"):
                raise HTTPException(409, "Для счёта необходимо подтвердить сумму и реквизиты.")
            return _html(invoice_html(current), "softline-invoice.html")

    @router.post("/manager/requests/{request_id}/close", dependencies=[Depends(access.require_manager)])
    def close_request(request_id: UUID, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with _db(path, write=True) as db:
            row = db.execute(
                """
                UPDATE softline_quote_requests SET status='agent_closed'
                WHERE id=? AND status='needs_manager'
                RETURNING *
                """,
                (str(request_id),),
            ).fetchone()
        if row is None:
            raise HTTPException(409, "Заявку уже нельзя закрыть одним нажатием.")
        public = _public(row)
        public["closed_by"] = "agent"
        public["zero_touch"] = False
        public["human_actions"] = 1
        public["active_seconds"] = None
        return public

    @router.post("/manager/login")
    def login(body: Login, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return access.login(request, response, body.password.get_secret_value())

    @router.post("/manager/logout")
    def logout(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return access.logout(request, response)

    @router.get("/manager/queue", dependencies=[Depends(access.require_manager)])
    def queue(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with _db(path) as db:
            pending = rows(db, """
                SELECT * FROM softline_quote_requests WHERE status='needs_manager'
                ORDER BY created_at DESC, id LIMIT 50
            """)
        return [_public(row) for row in pending]

    app.include_router(router)
