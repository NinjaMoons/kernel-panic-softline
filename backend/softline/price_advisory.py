"""Recover a public catalog price enquiry after an inconclusive native turn."""
import re

from backend.intent import fold
from .agent_evidence import (_DECLINED_PRICE, _PRICE_REQUEST, _PRODUCT_CODE, _StockInquiry,
                            _exact_offer, _stock_inquiry)
from .consultation import _state
from .commercial import commercial_policy
from .memory_layers import _QUESTION_WORDS
from .references import SKU_REFERENCE


# Extra words outside this narrow public-facts vocabulary may change the buyer, terms,
# quantity or currency. Catalog unit prices cannot settle such a request.
_WORDS = re.compile(r"цен[аыеу]|стоимост[ьи]|стоит|стоят|назовите|узнайте|сообщите|актуальн[аяоые]*|"
                    r"наличи[еяию]|доступ(?:ен|на|но|ны|ность)|продаже|складе|есть|ли|и|"
                    r"поставк[аеуи]|подтвержден[аоы]?|возможн[аоы]?|срок[аи]?|сейчас")
_MISSING_HANDOFF = re.compile(
    r"\bесли\s+(?:в\s+карточке\s+)?(?:цен[аы]\s+(?:нет|отсутствует|не\s+указана)|нет\s+цены)"
    r"\s*[,—-]?\s*(?:пожалуйста[, ]+)?(?:передайте|направьте|подключите|позовите)"
    r"\s+(?:вопрос\s+|обращение\s+)?менеджер[ау]\s*[.!?]*\s*$")
_PERSONAL_PRICE = re.compile(r"\b(?:индивидуальн\w*|персональн\w*|договорн\w*|оптов\w*|спеццен\w*|"
                             r"(?:мо[яейю]|наш[а-я]*)\s+(?:цен\w*|компани\w*|организаци\w*))\b")


def _topic(message):
    text = fold(message)
    if not _PRICE_REQUEST.search(text) or _DECLINED_PRICE.search(text):
        return None
    text = _MISSING_HANDOFF.sub("", text)
    marked = list(SKU_REFERENCE.finditer(text))
    if marked:
        if len(marked) != 1:
            return None
        match, = marked
        code = match[1].rstrip(".")
    else:
        bare = list(_PRODUCT_CODE.finditer(text.upper()))
        if len(bare) != 1 or not any(ch.isalpha() for ch in bare[0][0]):
            return None
        match, = bare
        code = match[0]
    rest = text[:match.start()] + " " + text[match.end():]
    if re.search(r"[^а-яa-z\s?!,.:«»—-]", rest):
        return None
    if any(not (_WORDS.fullmatch(token) or _QUESTION_WORDS.fullmatch(token)) for token in re.findall(r"[а-яa-z]+", rest)):
        return None
    return code, _stock_inquiry(rest)


def _unresolved_price_request(message, native_reads):
    """A failed model must not turn an ambiguous, unit-dependent or private price into a list price."""
    from .catalog_agent import _REQUEST_QUOTE
    text = fold(message)
    if (_REQUEST_QUOTE.search(text) or re.search(r"\b(?:счет(?:а|у|ом)?|заказать|оформить|купить)\b", text)
            or not (_PRICE_REQUEST.search(text) or re.search(r"\bспеццен\w*\b", text))):
        return None
    policy = commercial_policy(text)
    if policy.reason or policy.percent is not None:
        return None  # Existing commercial workflow owns discounts, coupons and deferred terms.
    codes = {m[1].rstrip(".").casefold() for m in SKU_REFERENCE.finditer(text)}
    codes.update(code.casefold() for code in _PRODUCT_CODE.findall(text.upper()))
    if not codes.intersection(ref.removeprefix("catalog:").casefold() for ref in native_reads):
        return None
    result = {"path": "C", "state": _state(None), "status": "clarify", "sources": [], "offers": []}
    if len(codes) != 1:
        result["answer"] = "По какому одному артикулу нужно проверить цену?"
    elif _PERSONAL_PRICE.search(text):
        result.update(status="unknown", escalate=True,
                      answer="Индивидуальная цена требует согласования. Передаю ваш вопрос менеджеру.")
    else:
        result["answer"] = ("Уточните, нужна ли цена из карточки или расчёт на ваших условиях. "
                            "Для расчёта укажите требуемое количество, единицу и валюту.")
    return result


def recover_price(evidence, message, native_reads, selected, *, failure):
    if not native_reads:
        return None
    topic = _topic(message)
    if not topic or evidence.requirements:
        return _unresolved_price_request(message, native_reads) if failure else None
    code, inquiry = topic
    row = _exact_offer(evidence.catalog, code)
    if not row:
        if failure and any(ref.casefold() == "catalog:" + code.casefold() for ref in native_reads):
            return {"path": "C", "state": _state(None), "status": "clarify", "sources": [], "offers": [],
                    "answer": "Уточните один точный артикул каталога. Позиция для проверки цены не определена."}
        return None
    if row["source_revision"] != evidence.revision or evidence.catalog.manifest()["revision"] != evidence.revision:
        return None
    sku = row["offer_id"]
    ref = "catalog:" + sku
    if (selected and selected != sku) or ref not in native_reads or ref not in evidence.rows:
        return None
    original = native_reads[ref]
    # A recovery cannot silently replace what the native read actually observed.
    if evidence.read(ref, "/price") != original:
        return None
    if inquiry and inquiry.stock:
        evidence.read(ref, "/available")
    price_stock = original.get("related", {}).get("/available", {}).get("status") == "verified"
    query = _StockInquiry(True, price_stock or bool(inquiry and inquiry.stock),
                          bool(inquiry and inquiry.delivery), bool(inquiry and inquiry.freight), False)
    identity = None
    has_amount = original.get("related", {}).get("/currency", {}).get("status") == "verified"
    if not has_amount:
        for locator in ("/offer_id", "/name"):
            current = evidence.read(ref, locator)
            if current["status"] == "verified":
                identity = {"offer_id": sku, **current["source"], "value": current["value"]}
                break
    checked = evidence.check(ref).get("status") == "checked"
    if checked:
        fact = evidence._render_stock_inquiry(ref, query)
    else:
        if evidence._current(ref) is None:
            return None
        # Also covers price-only policies with no permitted identity field. Do not
        # use earlier sibling values after any anchor failed its current-row check.
        fact = {"status": "unknown", "answer": "Цена с валютой не подтверждена. Передаю вопрос менеджеру.",
                "sources": [], "missing_fields": ["цена"]}
        if query.stock:
            fact["missing_fields"].append("наличие")
        if query.delivery or query.freight:
            fact["missing_fields"].append("поставка")
        identity = None
    # The issued reference verifies the card, even if no price or descriptive field
    # may be shown. This card link makes no claim about the missing amount.
    sources = fact["sources"] or [identity or {"offer_id": sku, "url": row["url"], "revision": evidence.revision}]
    text = fact["answer"]
    if checked and has_amount and original.get("related", {}).get("/available", {}).get("value") == "false" and not query.delivery:
        text += " Возможность покупки и поставки по указанной цене не подтверждена."
    result = {"path": "C", "state": _state(None), "status": fact["status"], "answer": f"Артикул {sku}. {text}",
              "sources": sources, "offers": []}
    if missing := fact["missing_fields"]:
        result.update(escalate=True, manager_offer_ids=[sku], manager_question=[{"offer_id": sku, "fields": missing}])
    return result
