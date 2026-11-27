"""Catalog evidence for a new mail server and a buyer's deployment requirements."""

import re
from collections.abc import Mapping

from .license_facts import license_lifecycle


MAIL_SERVER = re.compile(r"\b(?:почтов\w*\s+сервер\w*|сервер\w*\s+(?:электронн\w*\s+)?почт\w*|mail\s+server)\b")
_CORPORATE_MAIL = re.compile(r"\b(?:(?:рабоч\w*|служебн\w*)\s+переписк\w*|корпоративн\w*\s+почт\w*)\b")
_OWN_DEPLOYMENT = re.compile(
    r"\b(?:на\s+(?:сво\w*|собственн\w*)\s+(?:(?:linux|windows)[ -])?сервер\w*"
    r"|для\s+(?:своего|собственного)\s+(?:(?:linux|windows)[ -])?сервер\w*"
    r"|развер\w*\s+у\s+нас|локальн\w*\s+(?:установ\w*|развертывани\w*)"
    r"|(?:без|не\s+в)\s+(?:облак\w*|saas|cloud)|self[ -]?hosted|on[ -]?prem(?:ise|ises)?)\b"
)
_DENIED_MAIL = re.compile(r"\b(?:без|не(?:\s+(?:нужн\w*|хоч\w*|надо))?)\s+$")
_SECONDARY = re.compile(
    r"\b(?:техподдерж\w*|техническ\w*\s+поддерж\w*|(?:продлени\w*|продлить)\s+техническ\w*"
    r"|maintenance|technical\s+support|upgrad\w*|add[ -]?on|дополнительн\w*\s+лицензи\w*"
    r"|(?:почтов\w*\s+)?коннектор\w*|connector|миграци\w*|антиспам\w*)\b"
)
_HOSTED = re.compile(r"\b(?:saas|облачн\w*|в\s+облак\w*|cloud[ -]?hosted|почта\s+как\s+услуга)\b")
_FREE = re.compile(r"\b(?:бесплатн\w*|без\s+оплат\w*|free)\b")
_NO_SUBSCRIPTION = re.compile(r"\bбез\s+(?:подписк\w*|абонентск\w*\s+плат\w*)\b")
_SUBSCRIPTION = re.compile(r"\b(?:подписк\w*|subscription|csp)\b")
_PERPETUAL = re.compile(r"\b(?:бессрочн\w*|perpetual)\b")
_DEPLOYMENT_FIELDS = {"тип развертывания", "способ развертывания", "развертывание", "тип установки"}


def _text(value) -> str:
    return " ".join(value.casefold().replace("ё", "е").split()) if isinstance(value, str) else ""


def self_hosted_request(text: str) -> bool:
    text = _text(text)
    return bool(_OWN_DEPLOYMENT.search(text) and any(
        not _DENIED_MAIL.search(text, 0, match.start())
        for pattern in (MAIL_SERVER, _CORPORATE_MAIL)
        for match in pattern.finditer(text)
    ))


def without_deployment_refinement(text: str) -> str:
    return _OWN_DEPLOYMENT.sub(" ", text).strip(" .,;!?")


def secondary_line(row: Mapping) -> bool:
    attrs = row.get("attrs")
    attrs = attrs if isinstance(attrs, Mapping) else {}
    return bool(_SECONDARY.search(
        " ".join(_text(value) for value in (row.get("name"), attrs.get("Версия"), attrs.get("Тип лицензии")))
    ))


def new_server_candidate(row: Mapping, request: str) -> bool:
    attrs = row.get("attrs")
    attrs = attrs if isinstance(attrs, Mapping) else {}
    product = _text(row.get("name"))
    item_type = _text(attrs.get("Тип лицензии"))
    evidence = " ".join((product, _text(attrs.get("Версия")), item_type))
    if row.get("available") is not True or not MAIL_SERVER.search(
        " ".join((product, _text(row.get("category"))))
    ) or _SECONDARY.search(evidence):
        return False
    if _FREE.search(request):
        if item_type not in {"бесплатная лицензия", "free license"} or str(row.get("price")) not in {"0", "0.0", "0.00"}:
            return False
    elif license_lifecycle(row).kind != "new":
        return False
    if _NO_SUBSCRIPTION.search(request) and (_SUBSCRIPTION.search(evidence) or not _PERPETUAL.search(evidence)):
        return False
    if self_hosted_request(request):
        deployment = " ".join(_text(value) for key, value in attrs.items() if _text(key) in _DEPLOYMENT_FIELDS)
        if _HOSTED.search(f"{evidence} {deployment}") or not _OWN_DEPLOYMENT.search(f"{product} {deployment}"):
            return False
    return True
