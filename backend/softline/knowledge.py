"""Scoped, source-linked Store policy answers verified on 26 November 2026."""

import re


_DELIVERY_SOURCE = {
    "offer_id": "store-delivery",
    "url": "https://store.softline.ru/delivery_info/",
    "revision": "store-policy:2026-11-26",
}
_DIGITAL = re.compile(
    r"(?:как|куда|на какую почту)\b.{0,55}\b(?:доставля\w*|присыла\w*|получ\w*|приход\w*|отправля\w*)"
    r".{0,40}\b(?:электронн\w*\s+(?:лицензи\w*|ключ\w*))",
    re.IGNORECASE,
)
_COST = re.compile(r"^(?:как (?:узнать|рассчитать)|где (?:посмотреть|узнать))\s+стоимость доставки\b", re.I)


def store_policy(message: str) -> dict | None:
    """Respond only to general policy questions. Offer-specific facts belong to the catalog."""
    query = " ".join(message.split())
    if _DIGITAL.search(query):
        answer = (
            "По правилам Softline Store электронную лицензию отправляют на почту, указанную в заказе. "
            "Срок для конкретной позиции смотрите в её карточке."
        )
    elif _COST.search(query):
        answer = "Стоимость физической доставки рассчитывается при оформлении заказа с учётом состава заказа и региона."
    else:
        return None
    return {
        "answer": answer, "path": "C", "status": "answered",
        "offers": [], "sources": [dict(_DELIVERY_SOURCE)],
    }
