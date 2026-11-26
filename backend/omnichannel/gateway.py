"""Local email gateway.

A one-time code is delivered through SMTP and is not returned by the HTTP API.
`From` does not authorize anyone. `delivered` is recorded only after the test
inbox shows the same Message-ID. Mailpit is an optional inbox; this process
does not open Gmail, IMAP or a real mailbox.
"""

from contextlib import contextmanager
from email import message_from_bytes
from email.policy import default
from hashlib import sha256
import json
import re
import sqlite3
from threading import Lock
from uuid import uuid4

from backend.customer_context.service import ContextError, ContextService

from .transport import DESK, Outbound, SmtpTransport


SCHEMA = """
CREATE TABLE IF NOT EXISTS om_outbox (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    message_id TEXT NOT NULL UNIQUE,
    in_reply_to TEXT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS om_inbound (
    id TEXT PRIMARY KEY,
    case_id TEXT,
    external_id TEXT NOT NULL UNIQUE,
    in_reply_to TEXT,
    references_header TEXT,
    envelope_from TEXT NOT NULL,
    header_from TEXT NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_hash TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_CODE = re.compile(r"Код подтверждения: ([A-Za-z0-9_-]{16,80})")
_FOLLOWUP = {
    "resolve_conflict": "В обращении есть противоречие. Напишите, какое значение оставить.",
    "await_customer_confirmation": "Изменение из письма ещё не подтверждено в кабинете.",
    "confirm_option": "Нужно выбрать один из предложенных вариантов.",
    "confirm_quantity": "Нужно подтвердить количество.",
    "share_current_document_ref": "Актуальная версия КП доступна в кабинете.",
    "answer_open_question": "Остался открытый вопрос по обращению.",
    "collect_need": "Нужны исходные требования, чтобы продолжить обращение.",
    "mount_commercial_core": "Подтверждение записано и ожидает коммерческий пересчёт.",
}


def _stamp(service: ContextService) -> str:
    return service._at()


def _commercial_session(connection, session_id: str) -> dict | None:
    session = connection.execute(
        "SELECT id, revision, order_state, quote_version FROM sessions WHERE id=?",
        (session_id,),
    ).fetchone()
    if session is None:
        return None
    try:
        order = json.loads(session["order_state"])
    except (TypeError, json.JSONDecodeError):
        order = {}
    if not isinstance(order, dict):
        order = {}
    version = session["quote_version"]
    documents = []
    if version is not None:
        for document in connection.execute(
            "SELECT kind FROM documents WHERE session_id=? AND version=? ORDER BY kind",
            (session_id, version),
        ):
            documents.append({
                "kind": document["kind"],
                "version": version,
                "href": f"/api/sessions/{session_id}/documents/{version}/{document['kind']}",
            })
    items = order.get("items") if isinstance(order.get("items"), list) else []
    return {
        "session_id": session_id,
        "revision": session["revision"],
        "quote_version": version,
        "payer": order.get("payer"),
        "payer_id": order.get("payer_id"),
        "items": [
            {"sku": item.get("sku"), "name": item.get("name"), "quantity": item.get("quantity")}
            for item in items if isinstance(item, dict)
        ],
        "documents": documents,
        "source": "commercial_server",
    }


def _address(value: str) -> str:
    return value.strip().lower().strip("<>")


def _parse(payload: bytes) -> dict:
    message = message_from_bytes(payload, policy=default)
    body = message.get_body(preferencelist=("plain",))
    text = body.get_content() if body is not None else ""
    if not isinstance(text, str):
        text = str(text or "")
    return {
        "message_id": str(message.get("Message-ID") or "").strip(),
        "in_reply_to": str(message.get("In-Reply-To") or "").strip(),
        "references": str(message.get("References") or "").strip(),
        "header_from": _address(str(message.get("From") or "")),
        "subject": str(message.get("Subject") or ""),
        "body": text.strip(),
    }


class EmailGateway:
    def __init__(self, context: ContextService, sink, transport=None, desk: str = DESK):
        self.context = context
        self.sink = sink
        self.transport = transport or SmtpTransport(sink.host, sink.port)
        self.desk = desk
        self._send_lock = Lock()
        connection = sqlite3.connect(context.path)
        try:
            connection.executescript(SCHEMA)
            connection.commit()
        finally:
            connection.close()

    def _open(self):
        connection = sqlite3.connect(self.context.path, isolation_level=None, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    @contextmanager
    def _tx(self):
        connection = self._open()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def _one(self, query, args=()):
        connection = self._open()
        try:
            return connection.execute(query, args).fetchone()
        finally:
            connection.close()

    def _all(self, query, args=()):
        connection = self._open()
        try:
            return connection.execute(query, args).fetchall()
        finally:
            connection.close()

    def send_challenge(self, actor: str, case_id: str, address: str) -> dict:
        issued = self.context.issue_challenge(actor, case_id, address)
        token = self.context.mailbox.delivered_token(issued["address"])
        if not token:
            raise ContextError(409, "Код не подготовлен.")
        message_id = f"<{uuid4()}@example.test>"
        subject = "Подтверждение адреса"
        body = (
            "Это письмо тестового стенда. Чтобы связать адрес с обращением, "
            f"ответьте на него и сохраните строку ниже.\nКод подтверждения: {token}\n"
        )
        return self._dispatch(
            case_id, "challenge", issued["address"], subject, body, message_id, None, token,
        )

    def draft_reply(self, case_id: str, body: str, manager_grant, in_reply_to: str | None = None) -> dict:
        self.context.snapshot("manager", case_id, manager_grant=manager_grant)
        text = body.strip()
        if not text or len(text) > 4000:
            raise ContextError(422, "Пустой или слишком длинный ответ.")
        if _CODE.search(text):
            raise ContextError(422, "В ответ нельзя вставлять код подтверждения.")
        now = _stamp(self.context)
        outbox_id = str(uuid4())
        message_id = f"<{uuid4()}@example.test>"
        with self._tx() as connection:
            recipient = self._bound_address(connection, case_id)
            connection.execute(
                """INSERT INTO om_outbox
                   (id, case_id, kind, recipient, subject, body, message_id, in_reply_to,
                    status, attempts, last_error, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?, 'held', 0, NULL, ?, ?)""",
                (outbox_id, case_id, "reply", recipient, "Ответ по обращению", text,
                 message_id, in_reply_to, now, now),
            )
        return self._public_outbox(outbox_id)

    def draft_followup(self, case_id: str, manager_grant) -> dict:
        action = self.context.next_action("manager", case_id, manager_grant=manager_grant)
        text = _FOLLOWUP.get(action["action"], "Нужно продолжить обращение.")
        return self.draft_reply(case_id, text, manager_grant)

    def approve_reply(self, outbox_id: str, manager_grant) -> dict:
        self.context.manager_grant  # attribute exists; grant is checked below
        if manager_grant is not self.context.manager_grant:
            raise ContextError(401, "Нет прав менеджера.")
        with self._send_lock:
            row = self._one("SELECT * FROM om_outbox WHERE id=?", (outbox_id,))
            if row is None:
                raise ContextError(404, "Черновик не найден.")
            if row["status"] != "held":
                raise ContextError(409, "Этот ответ уже обработан.")
            now = _stamp(self.context)
            with self._tx() as connection:
                claimed = connection.execute(
                    "UPDATE om_outbox SET status='sending', updated_at=? WHERE id=? AND status='held'",
                    (now, outbox_id),
                ).rowcount
            if claimed != 1:
                raise ContextError(409, "Этот ответ уже обработан.")
            self.context.snapshot("manager", row["case_id"], manager_grant=manager_grant)
        return self._dispatch(
            row["case_id"], row["kind"], row["recipient"], row["subject"], row["body"],
            row["message_id"], row["in_reply_to"], None, outbox_id=row["id"],
        )

    def retry(self, outbox_id: str, manager_grant) -> dict:
        if manager_grant is not self.context.manager_grant:
            raise ContextError(401, "Нет прав менеджера.")
        row = self._one("SELECT * FROM om_outbox WHERE id=?", (outbox_id,))
        if row is None or row["status"] != "failed":
            raise ContextError(409, "Повторять можно только неудавшуюся отправку.")
        if row["attempts"] >= 3:
            raise ContextError(409, "Лимит повторов исчерпан.")
        if self.sink.locate(row["message_id"]) is not None:
            now = _stamp(self.context)
            with self._tx() as connection:
                connection.execute(
                    """UPDATE om_outbox
                       SET status='delivered', last_error=NULL, updated_at=?
                       WHERE id=?""",
                    (now, outbox_id),
                )
            return self._public_outbox(outbox_id)
        token = None
        body = row["body"]
        if row["kind"] == "challenge":
            token = self.context.mailbox.delivered_token(row["recipient"])
            if not token:
                raise ContextError(409, "Код уже погашен. Выпустите новый.")
            body = (
                "Это письмо тестового стенда. Чтобы связать адрес с обращением, "
                f"ответьте на него и сохраните строку ниже.\nКод подтверждения: {token}\n"
            )
        return self._dispatch(
            row["case_id"], row["kind"], row["recipient"], row["subject"], body,
            row["message_id"], row["in_reply_to"], token, outbox_id=row["id"],
        )

    def receive_smtp(self, mail_from: str, rcpts: list[str], payload: bytes) -> dict:
        parsed = _parse(payload)
        envelope = _address(mail_from)
        header = parsed["header_from"]
        external = parsed["message_id"]
        if header == self.desk or envelope == self.desk:
            return {"status": "outbound", "case_id": None}
        if not external or not re.fullmatch(r"<[A-Za-z0-9_.:@+-]{6,180}>", external):
            raise ContextError(422, "У письма нет корректного Message-ID.")
        if self.desk not in {_address(item) for item in rcpts}:
            self._record_inbound(None, parsed, envelope, "rejected", "")
            return {"status": "rejected", "reason": "wrong_recipient", "case_id": None}
        seen = self._one("SELECT status, case_id FROM om_inbound WHERE external_id=?", (external,))
        if seen:
            return {"status": "replay", "case_id": seen["case_id"]}
        if header != envelope:
            self._record_inbound(None, parsed, envelope, "rejected", "")
            return {"status": "rejected", "reason": "from_mismatch", "case_id": None}
        code = _CODE.search(parsed["body"])
        token = code.group(1) if code else None
        if token:
            parsed = {**parsed, "body": parsed["body"].replace(token, "[code]")}
        try:
            if token:
                result = self.context.accept_verified(
                    self.context.ingress_grant, external.strip("<>"), header,
                    parsed["subject"], parsed["body"], token,
                )
            elif self._thread_case(parsed["in_reply_to"], header) is None:
                self._record_inbound(None, parsed, envelope, "rejected", "")
                return {"status": "rejected", "reason": "unthreaded", "case_id": None}
            else:
                result = self.context.accept_verified(
                    self.context.ingress_grant, external.strip("<>"), header,
                    parsed["subject"], parsed["body"], None,
                )
        except ContextError as error:
            self._record_inbound(None, parsed, envelope, "rejected", "")
            return {"status": "rejected", "reason": error.detail, "case_id": None}
        case_id = result.get("case_id")
        excerpt = parsed["body"][:240] if result.get("status") == "accepted" else ""
        self._record_inbound(case_id, parsed, envelope, result.get("status") or "rejected", excerpt)
        proposal = result.get("proposal") or {}
        public = {
            "status": result.get("status"),
            "case_id": case_id,
            "in_reply_to": parsed["in_reply_to"] or None,
            "references": parsed["references"] or None,
        }
        if proposal.get("id"):
            public["proposal"] = {"id": proposal.get("id"), "status": proposal.get("status")}
        if result.get("status") != "accepted":
            public["reason"] = result.get("reason")
        return public

    def timeline(self, case_id: str, manager_grant) -> dict:
        card = self.context.snapshot("manager", case_id, manager_grant=manager_grant)
        action = self.context.next_action("manager", case_id, manager_grant=manager_grant)
        connection = self._open()
        try:
            case = connection.execute("SELECT * FROM cc_cases WHERE id=?", (case_id,)).fetchone()
            org = connection.execute(
                "SELECT legal_name FROM cc_organizations WHERE id=?", (case["organization_id"],),
            ).fetchone()
            people = connection.execute(
                """SELECT c.display_name, p.role, m.address
                   FROM cc_participants p
                   JOIN cc_contacts c ON c.id=p.contact_id
                   LEFT JOIN cc_channels m ON m.case_id=p.case_id AND m.contact_id=p.contact_id
                     AND m.status='active'
                   WHERE p.case_id=? AND p.revoked_at IS NULL""",
                (case_id,),
            ).fetchall()
            sessions = connection.execute(
                "SELECT session_id, created_at FROM cc_session_links WHERE case_id=? ORDER BY created_at",
                (case_id,),
            ).fetchall()
            inbound = connection.execute(
                """SELECT external_id, header_from, subject, excerpt, status, created_at, in_reply_to
                   FROM om_inbound WHERE case_id=? ORDER BY created_at""",
                (case_id,),
            ).fetchall()
            outbound = connection.execute(
                """SELECT kind, recipient, subject, status, attempts, message_id, created_at
                   FROM om_outbox WHERE case_id=? ORDER BY created_at""",
                (case_id,),
            ).fetchall()
            orders = [
                commercial for link in sessions
                if (commercial := _commercial_session(connection, link["session_id"])) is not None
            ]
        finally:
            connection.close()
        steps = [{"stage": "обращение", "channel": "web", "at": case["created_at"], "detail": case["title"]}]
        for item in card["history"] + card["confirmed"] + card["proposed"]:
            steps.append({
                "stage": "требование " + item["status"],
                "channel": item["source_kind"],
                "at": item["valid_from"],
                "detail": f"{item['key']} = {item['value']}",
                "source_id": item["source_id"],
            })
        for row in inbound:
            steps.append({
                "stage": "письмо",
                "channel": "email",
                "at": row["created_at"],
                "detail": row["subject"],
                "excerpt": row["excerpt"],
                "in_reply_to": row["in_reply_to"],
            })
        for row in outbound:
            steps.append({
                "stage": "исходящее " + row["status"],
                "channel": "email",
                "at": row["created_at"],
                "detail": row["subject"],
                "message_id": row["message_id"],
            })
        seen_versions = set()
        for commercial in orders:
            if commercial["documents"]:
                steps.append({
                    "stage": "документы сервера",
                    "channel": "server",
                    "at": case["updated_at"],
                    "detail": ", ".join(item["kind"] for item in commercial["documents"]),
                })
            version = commercial["quote_version"]
            if version is not None and version not in seen_versions:
                seen_versions.add(version)
                steps.append({
                    "stage": "версия документа",
                    "channel": "server",
                    "at": case["updated_at"],
                    "detail": f"КП версии {version}",
                })
        if card["quote_version_ref"] is not None and card["quote_version_ref"] not in seen_versions:
            steps.append({
                "stage": "версия документа",
                "channel": "server",
                "at": case["updated_at"],
                "detail": f"КП версии {card['quote_version_ref']}",
            })
        return {
            "case_id": case_id,
            "organization": org["legal_name"] if org else "",
            "stage": card["stage"],
            "revision": card["revision"],
            "participants": [
                {"name": row["display_name"], "role": row["role"], "address": row["address"]}
                for row in people
            ],
            "sessions": [row["session_id"] for row in sessions],
            "confirmed": card["confirmed"],
            "proposed": card["proposed"],
            "conflicts": card["conflicts"],
            "unknown": card["unknown"],
            "open_questions": card["open_questions"],
            "quote_version_ref": card["quote_version_ref"],
            "next_action": {**action, "basis": _FOLLOWUP.get(action["action"], "Нужно продолжить обращение.")},
            "orders": orders,
            "timeline": steps,
            "outbound": [dict(row) for row in outbound],
        }

    def list_cases(self, manager_grant) -> list[dict]:
        if manager_grant is not self.context.manager_grant:
            raise ContextError(401, "Нет прав менеджера.")
        rows = self._all(
            """SELECT c.id, c.title, c.stage, c.revision, o.legal_name
               FROM cc_cases c JOIN cc_organizations o ON o.id=c.organization_id
               ORDER BY c.updated_at DESC""",
        )
        return [{**dict(row), "open": row["stage"] != "applied"} for row in rows]

    def cases_for_owner(self, owner_hash: str) -> list[dict]:
        rows = self._all(
            """SELECT DISTINCT c.id, c.title, c.stage, c.revision
               FROM cc_cases c
               JOIN cc_participants p ON p.case_id=c.id AND p.revoked_at IS NULL
               JOIN cc_principals r ON r.contact_id=p.contact_id
               WHERE r.owner_hash=?
               ORDER BY c.updated_at DESC""",
            (owner_hash,),
        )
        return [dict(row) for row in rows]

    def _dispatch(self, case_id, kind, recipient, subject, body, message_id, in_reply_to, token, outbox_id=None):
        stored = body if token is None else body.replace(token, "[code]")
        now = _stamp(self.context)
        with self._tx() as connection:
            if outbox_id is None:
                outbox_id = str(uuid4())
                connection.execute(
                    """INSERT INTO om_outbox VALUES (?,?,?,?,?,?,?,?, 'held', 0, NULL, ?, ?)""",
                    (outbox_id, case_id, kind, recipient, subject, stored, message_id, in_reply_to, now, now),
                )
            else:
                connection.execute(
                    "UPDATE om_outbox SET body=?, updated_at=? WHERE id=?",
                    (stored, now, outbox_id),
                )
        result = self.transport.send(Outbound(
            self.desk, recipient, message_id, subject, body, in_reply_to,
        ))
        status = "failed" if result.status != "sent" else "sent"
        error = result.detail if status == "failed" else None
        if status == "sent" and self.sink.locate(message_id) is not None:
            status = "delivered"
            if token:
                self.context.mailbox._tokens.pop(recipient, None)
        now = _stamp(self.context)
        with self._tx() as connection:
            connection.execute(
                """UPDATE om_outbox
                   SET status=?, attempts=attempts+1, last_error=?, updated_at=?
                   WHERE id=?""",
                (status, error, now, outbox_id),
            )
        public = self._public_outbox(outbox_id)
        if token and token in json.dumps(public):
            raise ContextError(500, "Код попал в публичный ответ.")
        return public

    def _public_outbox(self, outbox_id: str) -> dict:
        row = self._one("SELECT * FROM om_outbox WHERE id=?", (outbox_id,))
        return {
            "id": row["id"],
            "case_id": row["case_id"],
            "kind": row["kind"],
            "recipient": row["recipient"],
            "subject": row["subject"],
            "status": row["status"],
            "attempts": row["attempts"],
            "message_id": row["message_id"],
            "last_error": row["last_error"],
            "preview": row["body"],
        }

    def _bound_address(self, connection, case_id: str) -> str:
        row = connection.execute(
            """SELECT address FROM cc_channels
               WHERE case_id=? AND kind='email' AND status='active' ORDER BY bound_at DESC LIMIT 1""",
            (case_id,),
        ).fetchone()
        if row is None:
            raise ContextError(409, "У обращения нет подтверждённого адреса.")
        return row["address"]

    def _thread_case(self, in_reply_to: str, address: str) -> str | None:
        if not in_reply_to:
            return None
        row = self._one(
            """SELECT case_id FROM om_outbox
               WHERE message_id=? AND status IN ('sent', 'delivered')""",
            (in_reply_to,),
        )
        if row is None:
            return None
        channel = self._one(
            """SELECT 1 FROM cc_channels
               WHERE case_id=? AND kind='email' AND address=? AND status='active'""",
            (row["case_id"], address),
        )
        return row["case_id"] if channel else None

    def _record_inbound(self, case_id, parsed, envelope, status, excerpt) -> None:
        with self._tx() as connection:
            connection.execute(
                """INSERT INTO om_inbound
                   (id, case_id, external_id, in_reply_to, references_header, envelope_from,
                    header_from, recipient, subject, body_hash, excerpt, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (str(uuid4()), case_id, parsed["message_id"], parsed["in_reply_to"] or None,
                 parsed["references"] or None, envelope, parsed["header_from"], self.desk,
                 parsed["subject"][:200], sha256(parsed["body"].encode()).hexdigest(),
                 excerpt, status, _stamp(self.context)),
            )
