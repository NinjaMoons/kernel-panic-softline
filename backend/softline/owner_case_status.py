"""Read the status of existing manager requests for the authenticated owner and conversation."""
import re
from uuid import UUID

from .commercial import commercial_policy
from .journal import _scope
from .knowledge import support_intent


_CASE = re.compile(r"\b(?:обращени\w*|заявк\w*|запрос\w*)\b")
_HUMAN = re.compile(r"\b(?:менеджер\w*|оператор\w*|сотрудник\w*)\b")
_ASK = re.compile(r"\b(?:статус\w*|состоян\w*|жду|ожидаю|дождал\w*|ответил\w*|"
                  r"(?:есть(?:\s+ли)?|готов\w*|пришел|получен|какой)\s+(?:уже\s+)?ответ\w*|"
                  r"что\s+(?:там\s+)?(?:с|по)|как\s+(?:там\s+)?(?:мое|моё|продвига\w*))\b")
_NOT_CASE = re.compile(r"\b(?:статус\s+(?:заказ\w*|поставк\w*|оплат\w*|лицензи\w*|доставк\w*)|"
                       r"нов(?:ую|ое|ый)\s+(?:обращ\w*|заявк\w*|запрос\w*)|"
                       r"создай\w*|создайте|откройте|подключ\w*|передай\w*|отправ\w*|подбер\w*|купить)\b")
_ANSWER = re.compile(r"(?:^(?:а\s+)?(?:есть\s+ли\s+|пришел\s+|получен\s+|есть\s+|я\s+жду\s+)?ответ\s+"
                     r"(?:от\s+)?(?:менеджера|оператора)|(?:менеджер|оператор)\s+(?:уже\s+)?ответил)")
_UUID = re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b")
_STATUS_WORD = re.compile(
    r"(?:я|мы|мне|нам|а|и|от|у|на|по|с|со|в|ли|же|еще|уже|пока|так|там|тут|теперь|"
    r"здравствуйте|добрый|день|подскажите|скажите|пожалуйста|можно|посмотреть|проверить|узнать|"
    r"есть|когда|что|как\w*|жду|ждем|ожида\w*|дождал\w*|получ\w*|пришел|готов\w*|ответ\w*|"
    r"мо[иейюя]\w*|наш\w*|эт\w*|тому|того|той|том|тем|предыдущ\w*|прошл\w*|чуж\w*|"
    r"статус\w*|состоян\w*|продвига\w*|обращени\w*|заявк\w*|запрос\w*|вопрос\w*|"
    r"менеджер\w*|оператор\w*|сотрудник\w*|активаци\w*|доступ\w*|подписк\w*|оплат\w*)"
)


def lookup(journal, owner, session, message):
    text = " ".join(message.casefold().replace("ё", "е").split())
    if _NOT_CASE.search(text) or len(text) > 240:
        return None
    if not ((_CASE.search(text) and _ASK.search(text)) or (_HUMAN.search(text) and _ANSWER.search(text))):
        return None
    # Only pure status checks are excluded from the manager's revision basis.
    # A request containing a new condition must remain an ordinary recorded turn.
    plain = _UUID.sub(" ", text)
    if any(not _STATUS_WORD.fullmatch(word) for word in re.findall(r"[a-zа-я]+", plain)):
        return None
    if re.search(r"\b(?:как|где)\s+(?:проверя\w*|узна\w*|смотр\w*|посмотр\w*|отслеж\w*)", text) and not re.search(
            r"\b(?:мо\w*|наш\w*|этом|тому)\b", text):
        return None
    ids = _UUID.findall(text)
    number = re.search(r"№|#|\b\d+\b", plain)
    unavailable = number or len(ids) > 1 or re.search(r"\bчуж\w*", text)
    cases = [] if unavailable else _cases(journal, owner, session, ids[0] if ids else None)
    if not cases:
        return {"state": "not_found"}, "В доступной истории этого диалога такого обращения к менеджеру нет.", []
    if len(cases) > 1:
        actions = [{"label": f"{_topic(row['question'])} · {row['created_at'][:10]} · {row['case_id'][:8]}",
                    "message": "Статус обращения " + row["case_id"]} for row in cases]
        return {"state": "ambiguous"}, "В этом диалоге несколько обращений к менеджеру. Уточните, о каком вы спрашиваете.", actions
    row = cases[0]
    case = {"case_id": row["case_id"]}
    if row["reply_event"]:
        return {**case, "state": "replied", "reply_event_id": row["reply_event"]}, (
            "Менеджер уже ответил. Его личное сообщение сохранено в истории этого диалога."), []
    if row["has_reply"]:
        return {**case, "state": "replied"}, "Менеджер уже ответил, но текст ответа вышел за срок хранения истории.", []
    return {**case, "state": "pending"}, "Обращение передано менеджеру. В этом диалоге ответ пока не зарегистрирован.", []


def _topic(question):
    if support := support_intent(question or ""):
        return {"activation": "Активация", "access": "Доступ", "subscription": "Подписка"}[support.subject]
    if commercial_policy(question or "").deferral:
        return "Условия оплаты"
    return "Обращение"


def _cases(journal, owner, session, case_id):
    owner_hash, session_id = _scope(owner, session)
    since = journal._cutoff(journal.clock())
    with journal._db() as db:
        # Some journal-only deployments have never mounted the manager console.
        has_cases = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='softline_manager_cases'").fetchone()
        fields = "0 AS has_reply, NULL AS reply_event"
        joins = ""
        args = []
        if has_cases:
            fields = "c.reply_request_id IS NOT NULL AS has_reply, r.event_id AS reply_event"
            joins = """LEFT JOIN softline_manager_cases c ON c.case_id=j.event_id
                       AND c.owner_hash=j.owner_hash AND c.session_id=j.session_id
                       LEFT JOIN softline_journal r ON r.owner_hash=j.owner_hash AND r.session_id=j.session_id
                       AND r.request_id=c.reply_request_id AND r.created_at>=?
                       AND json_extract(r.payload,'$.outcome')='manager_reply'"""
            args.append(since)
        args.extend((owner_hash, session_id, since))
        selection = ""
        if case_id:
            selection = " AND j.event_id=?"
            args.append(str(UUID(case_id)))
        return db.execute(f"""SELECT j.event_id AS case_id,j.created_at,json_extract(j.payload,'$.question') AS question,
                    {fields} FROM softline_journal j {joins}
                    WHERE j.owner_hash=? AND j.session_id=? AND j.created_at>=?
                    AND json_extract(j.payload,'$.outcome')='manager_request' {selection}
                    ORDER BY j.number DESC LIMIT 6""", args).fetchall()
