"""Scoped, source-linked Store policy answers verified on 26 November 2026."""

import re

from .references import PLATFORM, SKU_REFERENCE


_DELIVERY_SOURCE = {
    "offer_id": "store-delivery",
    "url": "https://store.softline.ru/delivery_info/",
    "revision": "store-policy:2026-11-26",
}
_ORDER_CONTACT = {"title": "Softline Store · вопросы по заказам", "url": "https://store.softline.ru/contacts/"}
_SUBSCRIPTION_SOURCE = {
    "offer_id": "softline-commercial-subscription",
    "url": "https://docs.softline.com/ru-ru/subscriptions/commercial",
    "revision": "subscription-policy:2026-11-26",
}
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
_COST = re.compile(r"^(?:как (?:узнать|рассчитать)|где (?:посмотреть|узнать))\s+стоимость доставки\b", re.I)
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
_SOFTLINE_SUBSCRIPTION = re.compile(
    r"\b(?:softline\s+подписк\w*|коммерческ\w*\s+(?:верси\w*\s+)?подписк\w*\s+softline)\b"
)
_SUBSCRIPTION_STEPS = re.compile(
    r"\bкак\s+(?:(?:теперь|можно|нужно|мне)\s+){0,3}(?:активировать|проходит\s+активация)\b"
)
_DELIVERY_ANSWER = (
    "По правилам Softline Store электронную лицензию отправляют на почту, указанную в заказе. "
    "Срок для конкретной позиции смотрите в её карточке."
)
_COMPATIBILITY = re.compile(r"\b(?:работа(?:ет|ют|ть)|совместим\w*|поддержива\w*)\b")
_WHICH_OS = re.compile(
    r"\b(?:какая|какие|для какой|на какой)\s+(?:ос\b|операционн\w*\s+систем\w*\b)"
)


def store_policy(message: str) -> dict | None:
    """Respond only to general policy questions. Offer-specific facts belong to the catalog."""
    query = " ".join(message.casefold().replace("ё", "е").split())
    private_order = _ORDER_STATUS.search(query)
    product_question = SKU_REFERENCE.search(query) or _WHICH_OS.search(query) or (
        PLATFORM.search(query) and _COMPATIBILITY.search(query)
    )
    if (
        not private_order and not product_question
        and _SOFTLINE_SUBSCRIPTION.search(query) and _SUBSCRIPTION_STEPS.search(query)
    ):
        return {
            "answer": "На платформе «Softline Подписки» активация происходит автоматически после оплаты. "
                      "Проверьте письмо об активации. В нём будут инструкции и, в зависимости от продукта, "
                      "данные доступа к порталу производителя или ключи активации.",
            "path": "C", "status": "answered", "offers": [], "sources": [dict(_SUBSCRIPTION_SOURCE)],
        }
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
    elif _COST.search(query):
        answer = "Стоимость физической доставки рассчитывается при оформлении заказа с учётом состава заказа и региона."
    else:
        return None
    return {
        "answer": answer, "path": "C", "status": "answered",
        "offers": [], "sources": [dict(_DELIVERY_SOURCE)],
    }
