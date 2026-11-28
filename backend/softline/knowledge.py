"""Scoped, source-linked Store policy answers verified on 26 November 2026."""

import re
from typing import NamedTuple

from .document_intent import classify_document_intent, subscription_document
from .references import PLATFORM, SKU_REFERENCE


_DELIVERY_SOURCE = {
    "offer_id": "store-delivery",
    "url": "https://store.softline.ru/delivery_info/",
    "revision": "store-policy:2026-11-26",
}
_ORDER_CONTACT = {"title": "Softline Store · вопросы по заказам", "url": "https://store.softline.ru/contacts/"}
_DIGITAL = re.compile(
    r"(?:(?:здравствуйте|добр(?:ый (?:день|вечер)|ое утро))[,!. ]+)?"
    r"(?:(?:подскажите|скажите|уточните)(?:,? пожалуйста)?[:, ]+)?"
    r"(?:как(?: и куда)?|куда|на какую почту)\s+"
    r"(?:(?:можно|мне|нам|я|мы|смогу|сможем|будет|обычно|магазин|(?:в )?softline(?: store)?)\s+){0,4}"
    r"(?:достав\w*|присыл\w*|получ\w*|приход\w*|прид\w*|отправ\w*)\s+"
    r"электронн\w*\s+(?:лицензи\w*|ключ\w*)"
    r"(?:\s+(?:на (?:электронную )?почту|по (?:электронной )?почте|(?:на|по) e-?mail|(?:из|в) softline store))?"
    r"(?:,? пожалуйста)?[.!?]*",
)
_COST = re.compile(r"^(?:как (?:узнать|рассчитать)|где (?:посмотреть|узнать))\s+стоимость (?:физической )?доставки\b")
_PHYSICAL_SHIPMENT = re.compile(r"(?: (?:заказа|коробки|коробочной версии|оборудования))?(?: в (?:мой|наш) (?:город|регион))?[?.!]*")
_EMAIL_SHIPMENT = re.compile(r"\b(?:электронн\w*\s+(?:лицензи\w*|ключ\w*|почт\w*)|по почте ключа|e-?mail)\b")
_AFTER_PAYMENT = re.compile(r"\bпосле\s+(?:(?:подтверждения|поступления|внесения)\s+)?(?:оплаты|покупки)(?:\s+заказа)?\b")
_LICENSE_ITEM = r"(?:(?:электронн\w*|лицензионн\w*|серийн\w*)\s+)?(?:ключ\w*|код\w*|лицензи\w*)(?:\s+активации)?"
_RECEIPT_ACTION = (
    r"(?:получ\w*|найти|посмотр\w*|прид\w*|поступ\w*|приход\w*|пришл\w*|"
    r"присыл\w*|высыла\w*|отправ\w*|достав\w*)"
)
_LICENSE_RECEIPT = re.compile(
    rf"(?:как|куда|где|когда|на\s+какую\s+почту|через\s+сколько)"
    rf"(?:\s+(?:можно|мне|я|смогу|будет))*\s+{_RECEIPT_ACTION}\s+{_LICENSE_ITEM}"
    rf"|{_LICENSE_ITEM}\s+(?:куда|когда)\s+{_RECEIPT_ACTION}"
)
_LICENSE_ACTIVATION = re.compile(
    rf"как\s+(?:(?:нужно|можно)\s+)?активировать\s+{_LICENSE_ITEM}"
    rf"|{_LICENSE_ITEM}\s+активиру\w*(?:\s+автоматически)?"
    rf"|активиру\w*\s+ли\s+{_LICENSE_ITEM}(?:\s+автоматически)?"
)
_ORDER_STATUS = re.compile(
    r"\b(?:мо(?:й|я|ю|его|ей)|наш(?:а|у|его|ей)?|сво(?:й|ю|его))\s+(?:заказ\w*|платеж\w*|ключ\w*|лицензи\w*)"
    r"|\b(?:заказ\w*|платеж\w*)\s*(?:(?:№|#|no\.?|номер\w*)\s*\w+|\s+[0-9]{3,})\b"
    r"|\b(?:ключ|код|лицензия)(?:\s+по\s+заказу)?\s+(?:до\s+сих\s+пор\s+)?не\s+(?:приш\w*|поступ\w*)\b"
)
_PAID_ORDER = re.compile(r"\b(?:я|мы)\s+(?:уже\s+)?оплатил\w*\b")
_DELIVERY_ANSWER = (
    "По правилам Softline Store электронную лицензию отправляют на почту, указанную в заказе. "
    "Срок для конкретной позиции смотрите в её карточке."
)
_COMPATIBILITY = re.compile(r"\b(?:работа(?:ет|ют|ть)|совместим\w*|поддержива\w*)\b")
_WHICH_OS = re.compile(
    r"\b(?:какая|какие|для какой|на какой)\s+(?:ос\b|операционн\w*\s+систем\w*\b)"
)


_QUESTION_BREAK = re.compile(
    r"[?;.!]+\s*|,?\s+(?:и|а)\s+(?=(?:когда|как|куда|где|что|како\w+|какие|"
    r"(?:через\s+)?сколько|можно|нужно|проверьте|пришлите|верните|подключите)\b)"
)


def _subscription_help(message):
    intent = classify_document_intent(message)
    if intent.reason == "subject_ambiguous" and intent.plan:
        text = " ".join(message.casefold().replace("ё", "е").split())
        pieces = _QUESTION_BREAK.split(text.strip(" ?!."))
        if len(pieces) == 2 and not _PRIVATE_ACCESS.search(message) and not _ASK_HUMAN.search(text):
            # Each independent question inherits the one named platform and plan.
            # The ordinary document reader still has to validate both source anchors.
            label = "коммерческая" if intent.plan == "commercial" else "пробная"
            answers = {}
            for piece in pieces:
                scoped = f"Softline Подписки, {label} подписка. {piece}"
                part = classify_document_intent(scoped)
                if part.disposition != "answerable" or part.plan != intent.plan:
                    break
                result = subscription_document(scoped)
                if result is None:
                    break
                if result["status"] != "answered":
                    return result
                answers[part.subject] = result
            if set(answers) == {"activation", "access_email"}:
                activation, access = answers["activation"], answers["access_email"]
                answer = (activation["answer"] + " Проверьте электронную почту. В письме Softline будут "
                          "инструкция и, в зависимости от производителя, данные для входа на его портал или ключ активации.")
                return {**activation, "answer": answer, "sources": activation["sources"] + access["sources"]}
    return subscription_document(message)


def store_policy(message: str) -> dict | None:
    """Respond only to general policy questions. Offer-specific facts belong to the catalog."""
    query = " ".join(message.casefold().replace("ё", "е").split())
    private_order = _ORDER_STATUS.search(query)
    product_question = SKU_REFERENCE.search(query) or _WHICH_OS.search(query) or (
        PLATFORM.search(query) and _COMPATIBILITY.search(query)
    )
    if not private_order and not product_question and (documented := _subscription_help(query)):
        return documented
    if private_order or _PAID_ORDER.search(query):
        return {
            "answer": "Статус оплаты, доставки ключа или активации по этому заказу не подтверждён. "
                      "По вопросу заказа обратитесь в Softline Store.",
            "path": "C", "status": "unknown", "offers": [], "sources": [],
            "documentation": [dict(_ORDER_CONTACT)],
        }
    if product_question:
        return None
    if (payment := _AFTER_PAYMENT.search(query)) and re.search(rf"\b{_LICENSE_ITEM}\b", query):
        question = " ".join((query[:payment.start()].rstrip(" ,") + " " + query[payment.end():]).split())
        question = question.strip(" ,.!?")
        if _LICENSE_ACTIVATION.fullmatch(question):
            answer = _DELIVERY_ANSWER + " Для активации следуйте инструкции конкретного продукта."
        elif _LICENSE_RECEIPT.fullmatch(question):
            answer = _DELIVERY_ANSWER
        else:
            return None
    elif _DIGITAL.fullmatch(query):
        answer = _DELIVERY_ANSWER
    elif cost := _COST.match(query):
        remainder = query[cost.end():]
        if not _PHYSICAL_SHIPMENT.fullmatch(remainder):
            if _EMAIL_SHIPMENT.search(remainder):
                detail = "Правила указывают способ отправки электронной лицензии, но по ним нельзя подтвердить её стоимость доставки."
            else:
                detail = "При оформлении заказа можно проверить стоимость физической доставки. Остальные условия этого запроса требуют уточнения."
            return {
                "answer": detail, "path": "C", "status": "unknown", "offers": [],
                "sources": [], "documentation": [{"title": "Softline Store · доставка", "url": _DELIVERY_SOURCE["url"]}],
            }
        answer = "Стоимость физической доставки рассчитывается при оформлении заказа с учётом состава заказа и региона."
    else:
        return None
    return {
        "answer": answer, "path": "C", "status": "answered",
        "offers": [], "sources": [dict(_DELIVERY_SOURCE)],
    }


_POST_PURCHASE = re.compile(r"\b(?:куплен\w*|купил\w*|приобрет\w*|оплат\w*|оплачен\w*|заказ\w*|после покупки)\b")
_ACCESS_ITEM = re.compile(r"\b(?:ключ\w*|код\w*\s+активации|лицензионн\w*\s+код\w*|дистрибутив\w*|установщик\w*|установочн\w*\s+файл\w*)\b")
_ACTIVATION = re.compile(r"активац|активир|принимает\s+(?:этот\s+)?ключ|ключ\w*\s+(?:отклон|недействител)")
_FAILURE = re.compile(r"не\s+(?:активир|срабат|сработ|принима|уда|могу|получа)|ошибк|отклон|недействител|сбой")
_GET_ACCESS = re.compile(r"где|куда|откуда|в\s+как(?:ом|ой)\s+(?:разделе|вкладке)|как\s+получ|скача|загруз|найти|взять|получить|не\s+приш")
_ASK_HUMAN = re.compile(r"\b(?:подключ\w*|переда\w*|передай\w*|позов\w*|свяж\w*|соедин\w*|нужен)\s+"
                        r"(?:(?:этот\s+)?вопрос\s+|меня\s+|с\s+)?(?:менеджер|оператор|специалист|человек)")
_FAILED_ADVICE = re.compile(r"(?:инструкци\w*|совет\w*|рекомендаци\w*)\s+не\s+помог")
_PRIVATE_ACCESS = re.compile(r"\b(?:пароль|логин|серийн\w*\s+номер)\b|\b[A-Z0-9]{3,}(?:-[A-Z0-9]{3,}){2,}\b", re.I)
_FOLLOW_ONLY = re.compile(r"(?:инструкци\w*\s+не\s+помог\w*[,!. ]*)?"
                          r"(?:(?:пожалуйста[, ]+)?(?:подключ\w*|позов\w*|вызов\w*)\s+(?:менеджера|оператора|специалиста)"
                          r"(?:[, ]+пожалуйста)?)?[.!? ]*")
_NO_MANAGER = re.compile(r"без\s+(?:менеджера|оператора)|не\s+(?:(?:надо|нужно)\s+)?(?:подключ\w*|зов\w*|переда\w*)\s+(?:менеджер|оператор)")


class SupportIntent(NamedTuple):
    subject: str
    manager: bool
    private: bool
    repeat: bool
    decline: bool


def support_intent(message, previous=None):
    """A narrow post-purchase lane; catalog purchases and general technical questions stay in their lanes."""
    from .feedback import _help_topic
    from .journal import _redact

    text = " ".join(message.casefold().replace("ё", "е").split())
    prior = (previous or {}).get("support_topic")
    decline = bool(_NO_MANAGER.search(text))
    human = bool(_ASK_HUMAN.search(text) and not decline)
    document = classify_document_intent(text)
    if (document.platform_mentioned and document.reason != "unsupported_subject"
            and (document.subject or document.reason in {"private_state", "failed_flow", "access_recovery"}
                 or _ACCESS_ITEM.search(text) or _ACTIVATION.search(text) or re.search("письм|почт|доступ", text))):
        topic = "subscription"
    elif (help_topic := _help_topic(message)) and help_topic.source_id == "softline-portal-keys":
        topic = "access"
    elif _ACTIVATION.search(text) and _FAILURE.search(text) and (_ACCESS_ITEM.search(text) or _POST_PURCHASE.search(text)):
        topic = "activation"
    elif (_ACCESS_ITEM.search(text) or re.search(r"электронн\w*\s+лицензи", text)) and _GET_ACCESS.search(text) and (
        _POST_PURCHASE.search(text) or re.search(r"личн\w*\s+кабинет|\bлк\b", text)
    ):
        topic = "access"
    elif prior in {"activation", "access", "subscription"} and (human or _FAILED_ADVICE.search(text)):
        topic = prior
    else:
        return None
    private = bool(document.reason == "private_state" or _ORDER_STATUS.search(text)
                   or _PRIVATE_ACCESS.search(message) or _redact(message, len(message)) != message)
    return SupportIntent(topic, human or bool(prior == topic and _FAILED_ADVICE.search(text)), private,
                         prior == topic and bool(_FOLLOW_ONLY.fullmatch(text)), decline)


def support_answer(message, intent, previous, reviewed_lookup):
    topic = intent.subject
    result = None
    if not intent.manager and not intent.private:
        if topic == "subscription":
            result = _subscription_help(message)
        elif topic == "access":
            result = reviewed_lookup(message) if reviewed_lookup else None
            if result is None:
                result = store_policy(message)
    labels = {"activation": "ошибку активации", "access": "получение ключа или установочного файла",
              "subscription": "доступ к подписке"}
    if not result or result["status"] != "answered":
        result = dict(result or {}, status="unknown", path="C", offers=[])
        result.setdefault("sources", [])
        # A pending pointer is attached only by the owner's current SQLite claim.
        existing = (previous or {}).get("_open_support_case") if intent.repeat else None
        if intent.decline:
            result["answer"] = f"По доступной справке не удалось подтвердить {labels[topic]}. Назовите продукт и опишите затруднение без ключа и пароля."
        elif existing:
            result.update(answer="Обращение по этому вопросу уже у менеджера. Дополнение сохранено в этом диалоге.",
                          support_case_id=existing)
        else:
            note = (result.get("answer", "") + " ") if result.get("sources") else ""
            result.update(answer=note + f"Передаю менеджеру вопрос про {labels[topic]}. Ответ появится здесь. "
                          "Для проверки достаточно названия продукта и описания затруднения. Ключ и пароль присылать не нужно.",
                          escalate=True)
    return {**result, "support_topic": topic}


def personal_subscription_case(message):
    """An individual subscription problem must not be closed by generic product activation advice."""
    if "softline" not in message.casefold():
        return None
    document = classify_document_intent(message)
    if not document.platform_mentioned or document.reason not in {"private_state", "failed_flow", "access_recovery"}:
        return None
    intent = support_intent(message)
    if intent is None or intent.subject != "subscription":
        return None
    return support_answer(message, intent, None, None)
