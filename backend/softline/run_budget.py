"""Durable shared upper-bound ledger for text-only development API calls."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from backend.metrics import Rates, Usage


_NANOS = 1_000_000_000
_MAX_TOTAL = 5
_MAX_PREFLIGHT = 1
_UNSET = object()
_R617_TOTAL = 150
_R617_SOURCE = "https://github.com/NinjaMoons/kernel-panic/issues/28#issuecomment-7228850766"
_R619_SOURCE = "https://github.com/NinjaMoons/kernel-panic/issues/28#issuecomment-7229163391"
# Exact unresolved reservations named in the owner's decision, expressed in nano-USD.
_R617_HOLDS = {155_640_000: "openai", 5_230_500: "gemini"}
# Including framing this stays under the 272k-token short-context tariff.
_MAX_BODY_BYTES = 256 * 1024
_FRAME_ALLOWANCE = 256

# Each outstanding send owns an exclusive SQLite lock on an empty sidecar.
# The OS releases this lock on process death, even if no cleanup code ran.
# An active sender can coexist with other workers; an abandoned receipt cannot.
_SEND_LOCKS: dict[Path, sqlite3.Connection] = {}
_RECEIPT_COLUMNS = ("provider", "model", "started_utc", "finished_utc", "provider_request_id")


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _effect_key(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or value.strip() != value or not value.isprintable():
        raise BudgetStop("operation_key_required")
    return sha256(value.encode("utf-8")).hexdigest()


def _receipt_id(provider, value):
    # Only an adapter's x-request-id / x-goog-request-id header belongs here.
    # Never store an error body, response content, authorization value or URL.
    if (not isinstance(value, str) or len(value) > 180 or "://" in value
            or value.lower().startswith(("sk-", "aiza", "ghp_", "github_pat_", "eyj"))):
        return None
    if provider == "openai":
        return value if re.fullmatch(r"[A-Za-z0-9_.:-]+", value) else None
    if provider == "gemini":
        return value if re.fullmatch(r"[A-Za-z0-9_:.+=/-]+", value) else None
    return None


class BudgetStop(ValueError):
    """Stable code safe for logging. Do not include model request data."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def _cap(value, ceiling: int) -> int:
    try:
        number = Decimal(str(value))
        if number.is_finite() and 0 <= number <= ceiling:
            return int((number * _NANOS).to_integral_value(rounding=ROUND_FLOOR))
    except ArithmeticError:
        pass
    raise BudgetStop("invalid_cap")


def _charge(rates: Rates, usage: Usage) -> int:
    # USD per million tokens -> nano-USD per token; round up per attempt.
    amount = (rates.input_usd * usage.prompt_tokens + rates.output_usd * usage.completion_tokens) * 1000
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def _has_media(item):
    if isinstance(item, list):
        return any(_has_media(value) for value in item)
    if isinstance(item, dict):
        if item.get("type") in ("input_image", "input_file", "input_audio", "image_url", "file", "audio"):
            return True
        if any(key in item for key in ("fileData", "inlineData", "file_id")):
            return True
        return any(_has_media(value) for value in item.values())
    return False


def _input_bound(payload: dict, max_output_tokens: int) -> int:
    if not isinstance(payload, dict) or type(max_output_tokens) is not int or max_output_tokens <= 0:
        raise BudgetStop("unbounded_request")
    config = payload.get("generationConfig", {})
    if not isinstance(config, dict):
        raise BudgetStop("unbounded_request")
    caps = [payload[k] for k in ("max_output_tokens", "max_completion_tokens", "max_tokens") if k in payload]
    if "maxOutputTokens" in config:
        caps.append(config["maxOutputTokens"])
    if len(caps) != 1 or type(caps[0]) is not int or caps[0] != max_output_tokens:
        raise BudgetStop("unbounded_request")

    # Remote context, hosted tools, media and parallel candidates can be billed
    # for input or services absent from the request body.
    if (payload.get("previous_response_id") or payload.get("conversation") or payload.get("cachedContent")
            or payload.get("prompt") or payload.get("n", 1) != 1 or config.get("candidateCount", 1) != 1):
        raise BudgetStop("unbounded_request")
    for tool in payload.get("tools") or []:
        if not isinstance(tool, dict) or not (tool.get("type") == "function" or set(tool) == {"functionDeclarations"}):
            raise BudgetStop("unbounded_request")
    if _has_media([payload.get(k) for k in ("input", "messages", "contents", "systemInstruction")]):
        raise BudgetStop("unbounded_request")
    try:
        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError) as exc:
        raise BudgetStop("unbounded_request") from exc
    if len(wire) > _MAX_BODY_BYTES:
        raise BudgetStop("oversize_request")
    return len(wire) + _FRAME_ALLOWANCE


class RunBudget:
    """Use one file for the entire run, across retries, workers and providers.

    An interrupted process leaves its original charge in place. The ledger
    contains billing data and provider correlation metadata, never model bodies.
    """

    def __init__(self, path: Path | str, *, total_usd=_UNSET, preflight_usd=Decimal("1")):
        if not str(path).strip() or str(path) == ":memory:":
            raise BudgetStop("persistent_path_required")
        self.path = Path(path).resolve()
        preflight = _cap(preflight_usd, _MAX_PREFLIGHT)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_r617 (
                id INTEGER PRIMARY KEY CHECK(id=1), source TEXT NOT NULL, activated_utc TEXT NOT NULL,
                previous_cap INTEGER NOT NULL, authorized_cap INTEGER NOT NULL,
                effective_cap INTEGER NOT NULL CHECK(effective_cap BETWEEN 0 AND authorized_cap),
                accounted INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_r617_legacy (
                attempt_id TEXT PRIMARY KEY, reserved INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_r617_effects (
                attempt_id TEXT PRIMARY KEY, effect_key TEXT NOT NULL UNIQUE, payload_hash TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_r617_retired (effect_key TEXT PRIMARY KEY)""")
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_r619 (
                id INTEGER PRIMARY KEY CHECK(id=1), source TEXT NOT NULL, activated_utc TEXT NOT NULL,
                accounted INTEGER NOT NULL)""")
            active = db.execute("SELECT effective_cap FROM model_run_r617 WHERE id=1").fetchone()
            ceiling = _R617_TOTAL if active else _MAX_TOTAL
            total = _cap(ceiling if total_usd is _UNSET else total_usd, ceiling)
            if active and total_usd is not _UNSET:
                db.execute("UPDATE model_run_r617 SET effective_cap=min(effective_cap, ?) WHERE id=1", (total,))
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_caps (
                id INTEGER PRIMARY KEY CHECK(id=1), total INTEGER NOT NULL, preflight INTEGER NOT NULL)""")
            # New processes cannot raise the original owner's lower ceiling.
            db.execute("""INSERT INTO model_run_caps VALUES(1, ?, ?) ON CONFLICT(id) DO UPDATE SET
                total=min(total, excluded.total), preflight=min(preflight, excluded.preflight)""",
                       (min(total, _MAX_TOTAL * _NANOS), min(total, preflight)))
            db.execute("""CREATE TABLE IF NOT EXISTS model_run_attempts (
                id TEXT PRIMARY KEY, preflight INTEGER NOT NULL, input_rate TEXT NOT NULL,
                output_rate TEXT NOT NULL, charge INTEGER NOT NULL, status TEXT NOT NULL,
                prompt_tokens INTEGER, completion_tokens INTEGER, estimate TEXT, provider TEXT,
                model TEXT, started_utc TEXT, finished_utc TEXT, provider_request_id TEXT)""")
            existing = {row[1] for row in db.execute("PRAGMA table_info(model_run_attempts)")}
            for column in _RECEIPT_COLUMNS:
                if column not in existing:
                    db.execute(f"ALTER TABLE model_run_attempts ADD COLUMN {column} TEXT")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def activate_r617(self, *, retired_operation_keys=()) -> dict:
        """Apply the named owner decision once to its original ledger. No sends or settlements."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM model_run_r617 WHERE id=1").fetchone():
                rows = db.execute("""SELECT id, charge, provider, status FROM model_run_attempts
                                     WHERE status NOT IN ('settled', 'over_bound')""").fetchall()
                if (len(rows) != len(_R617_HOLDS) or {r[1] for r in rows} != _R617_HOLDS.keys()
                        or any(provider not in (None, _R617_HOLDS[charge]) or status not in
                               ("usage_unknown", "held", "in_flight") or
                               (status == "in_flight" and self._sender_alive(attempt))
                               for attempt, charge, provider, status in rows)):
                    raise BudgetStop("r617_history_mismatch")
                prior = db.execute("SELECT total FROM model_run_caps WHERE id=1").fetchone()[0]
                accounted = db.execute("SELECT COALESCE(sum(charge),0) FROM model_run_attempts").fetchone()[0]
                cap = _R617_TOTAL * _NANOS
                db.execute("INSERT INTO model_run_r617 VALUES(1, ?, ?, ?, ?, ?, ?)",
                           (_R617_SOURCE, _now_utc(), prior, cap, cap, accounted))
                db.executemany("INSERT INTO model_run_r617_legacy VALUES(?,?)",
                               [(attempt, charge) for attempt, charge, _, _ in rows])
                if isinstance(retired_operation_keys, str):
                    raise BudgetStop("invalid_retired_operations")
                keys = {_effect_key(key) for key in retired_operation_keys}
                keys.update(_effect_key(row[0]) for row in rows)
                db.executemany("INSERT INTO model_run_r617_retired VALUES(?)", [(key,) for key in keys])
                # Old binaries must not admit an untracked send after activation, even if
                # both historical unknowns later receive a genuine provider settlement.
                db.execute("""CREATE TRIGGER r617_require_effect BEFORE INSERT ON model_run_attempts
                    WHEN NEW.provider IS NOT 'openai' OR NOT EXISTS (
                        SELECT 1 FROM model_run_r617_effects WHERE attempt_id=NEW.id)
                    BEGIN SELECT RAISE(ABORT, 'r617_authorized_reservation_required'); END""")
            return self._r617_status(db)

    def r617_status(self) -> dict | None:
        with closing(self._connect()) as db:
            return self._r617_status(db)

    def activate_r619(self) -> dict:
        """Extend the existing R6.17 decision to Gemini without changing any cap or receipt."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self._r617_status(db):
                raise BudgetStop("r617_activation_required")
            decision = db.execute("SELECT source, activated_utc, accounted FROM model_run_r619 WHERE id=1").fetchone()
            if not decision:
                accounted = db.execute("SELECT COALESCE(sum(charge),0) FROM model_run_attempts").fetchone()[0]
                decision = (_R619_SOURCE, _now_utc(), accounted)
                db.execute("INSERT INTO model_run_r619 VALUES(1,?,?,?)", decision)
                db.execute("DROP TRIGGER r617_require_effect")
                db.execute("""CREATE TRIGGER r617_require_effect BEFORE INSERT ON model_run_attempts
                    WHEN (NEW.provider IS NOT 'openai' AND NEW.provider IS NOT 'gemini') OR NOT EXISTS (
                        SELECT 1 FROM model_run_r617_effects WHERE attempt_id=NEW.id)
                    BEGIN SELECT RAISE(ABORT, 'r619_authorized_reservation_required'); END""")
            return {"revision": "R6.19", "source": decision[0], "activated_utc": decision[1],
                    "accounted_at_activation_usd": Decimal(decision[2]) / _NANOS}

    @staticmethod
    def _r617_status(db):
        row = db.execute("""SELECT source, activated_utc, previous_cap, authorized_cap, effective_cap, accounted,
            (SELECT preflight FROM model_run_caps WHERE id=1) FROM model_run_r617 WHERE id=1""").fetchone()
        if row is None:
            return None
        held = [Decimal(amount) / _NANOS for amount, in db.execute(
            "SELECT reserved FROM model_run_r617_legacy ORDER BY reserved DESC")]
        source, when, previous, authorized, cap, accounted, preflight = row
        return {"revision": "R6.17", "source": source, "activated_utc": when,
                "previous_cap_usd": Decimal(previous) / _NANOS, "authorized_cap_usd": Decimal(authorized) / _NANOS,
                "effective_cap_usd": Decimal(cap) / _NANOS, "preflight_cap_usd": Decimal(preflight) / _NANOS,
                "accounted_at_activation_usd": Decimal(accounted) / _NANOS, "legacy_reserved_usd": held,
                "reserved_at_activation_usd": sum(held)}

    def _lock_path(self, attempt: str) -> Path:
        return self.path.with_name(f"{self.path.name}.{attempt}.inflight")

    def _sender_alive(self, attempt: str) -> bool:
        if len(attempt) != 32 or any(c not in "0123456789abcdef" for c in attempt):
            return False
        # mode=rw never manufactures a missing witness during recovery.
        uri = self._lock_path(attempt).as_uri() + "?mode=rw"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as witness:
                witness.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as error:
            return getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
        return False

    def _end_send(self, attempt: str):
        if not isinstance(attempt, str) or len(attempt) != 32 or not all(c in "0123456789abcdef" for c in attempt):
            return
        path = self._lock_path(attempt)
        witness = _SEND_LOCKS.pop(path, None)
        if witness is not None:
            witness.close()
            # Only remove the just-closed witness created by this process.
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def reserve(self, payload: dict, *, max_output_tokens: int, rates: Rates | None, preflight: bool = False,
                provider: str | None = None, model: str | None = None, operation_key: str | None = None) -> str:
        if not isinstance(rates, Rates) or not all(
            isinstance(rate, Decimal) and rate.is_finite() and 0 < rate <= 1_000_000_000
            for rate in (rates.input_usd, rates.output_usd)
        ):
            raise BudgetStop("unknown_rates")
        if type(preflight) is not bool:
            raise BudgetStop("invalid_phase")
        charge = _charge(rates, Usage(_input_bound(payload, max_output_tokens), max_output_tokens))
        attempt = uuid4().hex
        provider = provider if provider in ("openai", "gemini") else None
        if (not provider or not isinstance(model, str)
                or not re.fullmatch(r"(?:gpt-[0-9]|o[0-9]|gemini-[0-9])[A-Za-z0-9.-]{0,90}", model)):
            model = None
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            total, phase_cap = db.execute("SELECT total, preflight FROM model_run_caps WHERE id=1").fetchone()
            used, phase_used, over = db.execute("""SELECT COALESCE(SUM(charge),0),
                COALESCE(SUM(preflight * charge),0), MAX(status='over_bound') FROM model_run_attempts""").fetchone()
            active = db.execute("SELECT effective_cap FROM model_run_r617 WHERE id=1").fetchone()
            if active:
                if provider != "openai" and not (
                    provider == "gemini" and db.execute("SELECT id FROM model_run_r619 WHERE id=1").fetchone()
                ):
                    raise BudgetStop("r617_openai_only")
                key_hash = _effect_key(operation_key)
                wire = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                body_hash = sha256(wire.encode("utf-8")).hexdigest()
                duplicate = db.execute("""SELECT 1 FROM model_run_r617_retired WHERE effect_key=?
                    UNION ALL SELECT 1 FROM model_run_r617_effects e JOIN model_run_attempts a ON a.id=e.attempt_id
                    WHERE e.effect_key=? OR (e.payload_hash=? AND a.status NOT IN ('settled','over_bound')
                    AND (a.provider IS NULL OR ? IS NULL OR a.provider=?)
                    AND (a.model IS NULL OR ? IS NULL OR a.model=?)) LIMIT 1""",
                                       (key_hash, key_hash, body_hash, provider, provider, model, model)).fetchone()
                if duplicate:
                    raise BudgetStop("duplicate_operation")
                total = active[0]
            else:
                pending = db.execute("""SELECT id, status FROM model_run_attempts
                                      WHERE status NOT IN ('settled','over_bound')""")
                for other_id, status in pending:
                    if status != "in_flight" or not self._sender_alive(other_id):
                        raise BudgetStop("unresolved_usage")
            if over or used + charge > total:
                raise BudgetStop("run_budget_exhausted")
            if preflight and phase_used + charge > phase_cap:
                raise BudgetStop("preflight_budget_exhausted")
            witness = sqlite3.connect(self._lock_path(attempt), timeout=0, check_same_thread=False)
            _SEND_LOCKS[self._lock_path(attempt)] = witness
            try:
                witness.execute("BEGIN EXCLUSIVE")
                if active:
                    db.execute("INSERT INTO model_run_r617_effects VALUES(?,?,?)", (attempt, key_hash, body_hash))
                db.execute("""INSERT INTO model_run_attempts(
                    id, preflight, input_rate, output_rate, charge, status, provider, model, started_utc)
                    VALUES(?, ?, ?, ?, ?, 'in_flight', ?, ?, ?)""",
                    (attempt, int(preflight), str(rates.input_usd), str(rates.output_usd), charge,
                     provider, model, _now_utc()))
                db.commit()
            except BaseException:
                self._end_send(attempt)
                raise
        return attempt

    def settle(self, attempt_id: str, usage: Usage | None, *, request_id: str | None = None) -> Decimal | None:
        """Unknown usage keeps its reservation. Replaying the same receipt is safe."""
        try:
            return self._settle(attempt_id, usage, request_id)
        finally:
            # If a settlement write fails, the durable in-flight row becomes
            # orphaned. Subsequent admissions stop until it can be reconciled.
            self._end_send(attempt_id)

    def _settle(self, attempt_id: str, usage: Usage | None, request_id: str | None) -> Decimal | None:
        valid = isinstance(usage, Usage) and all(type(v) is int and 0 <= v < 2**63 for v in (
            usage.prompt_tokens, usage.completion_tokens))
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT charge, status, input_rate, output_rate, prompt_tokens,
                completion_tokens, estimate, provider, started_utc, provider_request_id
                FROM model_run_attempts WHERE id=?""", (attempt_id,)).fetchone()
            if row is None:
                raise BudgetStop("unknown_attempt")
            held, status, input_rate, output_rate, tokens_in, tokens_out, estimate, provider, started, previous_id = row
            safe_id = _receipt_id(provider, request_id)
            if previous_id and safe_id and previous_id != safe_id:
                raise BudgetStop("conflicting_usage")
            if started is not None:
                db.execute("""UPDATE model_run_attempts SET finished_utc=COALESCE(finished_utc, ?),
                    provider_request_id=COALESCE(provider_request_id, ?) WHERE id=?""",
                    (_now_utc(), safe_id, attempt_id))
            if status in ("settled", "over_bound"):
                if valid and (tokens_in, tokens_out) != (usage.prompt_tokens, usage.completion_tokens):
                    raise BudgetStop("conflicting_usage")
                return Decimal(estimate)
            if not valid:
                db.execute("UPDATE model_run_attempts SET status='usage_unknown' WHERE id=?", (attempt_id,))
                return None
            actual = _charge(Rates(Decimal(input_rate), Decimal(output_rate)), usage)
            cost = Decimal(actual) / _NANOS
            # Underestimated usage stops all further sends. Store the full
            # estimate separately from the SQLite integer admission counter.
            db.execute("""UPDATE model_run_attempts SET charge=?, status=?, prompt_tokens=?,
                completion_tokens=?, estimate=? WHERE id=?""", (
                min(actual, _R617_TOTAL * _NANOS + 1), "settled" if actual <= held else "over_bound",
                usage.prompt_tokens, usage.completion_tokens, str(cost), attempt_id))
            return cost

    @staticmethod
    def read_receipts(path: Path | str, *, limit: int = 50) -> list[dict]:
        """Read the latest private reconciliation rows; never create/migrate the file or change a hold."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid_receipt_limit")
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            existing = {r["name"] for r in db.execute("PRAGMA table_info(model_run_attempts)")}
            fields = ", ".join(k if k in existing else f"NULL AS {k}" for k in _RECEIPT_COLUMNS)
            rows = db.execute(f"""SELECT id AS attempt_id, status, preflight, input_rate, output_rate,
                charge AS accounted_nano_usd, prompt_tokens, completion_tokens, estimate AS estimated_usd,
                {fields} FROM model_run_attempts ORDER BY rowid DESC LIMIT ?""", (limit,))
            return [dict(row) for row in rows]

    def totals(self) -> dict:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT preflight, charge, status, estimate FROM model_run_attempts")
            total = phase_total = Decimal(0)
            attempts = held = 0
            for phase, charge, status, estimate in rows:
                cost = Decimal(estimate) if estimate is not None else Decimal(charge) / _NANOS
                total += cost
                if phase:
                    phase_total += cost
                attempts += 1
                held += status not in ("settled", "over_bound")
        return {"total_usd": total, "preflight_usd": phase_total, "attempts": attempts, "held_attempts": held}
