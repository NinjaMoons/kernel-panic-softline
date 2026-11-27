"""Catalog evidence for a new mail server and a buyer's deployment requirements."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .license_facts import license_lifecycle
from .references import PLATFORM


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
MDAEMON_LOCAL_DOCUMENTATION = (
    {"title": "MDaemon Email Server — локальное развёртывание", "url": "https://mdaemon.com/pages/mdaemon-on-premise-email"},
    {"title": "MDaemon Email Server — системные требования", "url": "https://mdaemon.com/pages/mdaemon-system-requirements"},
)
# Server releases named in the linked family-level system requirements.
MDAEMON_WINDOWS_SERVER_YEARS = frozenset({"2012", "2016", "2019", "2022", "2025"})
_WINDOWS_SERVER_RELEASE = r"windows\s+server\s+(20\d{2})"
_WINDOWS_SERVER_REPLY = re.compile(r"(?:(?:для|под|на|у\s+нас|используем)\s+)?" + _WINDOWS_SERVER_RELEASE)
_WINDOWS_SERVER_HOST = re.compile(
    r"(\b(?:сво\w*|собственн\w*)\s+сервер\w*(?:\s+(?:с\s+)?ос)?)\s+" + _WINDOWS_SERVER_RELEASE + r"\b"
)
_WINDOWS_SERVER_PRODUCT_EDITION = re.compile(r"^\s+(?:standard|datacenter|essentials|foundation)\b")
_WINDOWS_HOST_EXCLUDED = re.compile(
    r"\b(?:без|не(?:\s+(?:нужн\w*|используем|под|на|для))?)\s+(?:ос\s+)?windows\b"
    r"|\bwindows(?:\s+server(?:\s+20\d{2})?)?\s+не\s+(?:подход\w*|нужн\w*)\b"
)
_WINDOWS_HOST_MODIFIER = re.compile(r"\bwindows[ -]+(?=сервер\w*\b)")
_HOST_OS_CLAUSE = re.compile(r"(?:\b(?:под|для|на|ос)\s+)*" + PLATFORM.pattern)
_LICENSE_TIMING = re.compile(
    r"\b(?:лицензи\w*|подписк\w*)\s*(?:(?:[–—:-]|на|до|действу\w*\s+до)\s*)?"
    r"(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,4}\s+(?:месяц\w*|мес|год\w*|лет|дн\w*|день))\b"
)
_ATTACHMENT = re.compile(r"\b(?:вложени\w*|attachments?)\b")
_ATTACHMENT_RISK = re.compile(r"\b(?:опасн\w*|вредоносн\w*|заражен\w*|dangerous|malicious|unsafe|malware)\b")
_ATTACHMENT_CHECK = re.compile(
    r"\b(?:блокир\w*|фильтр\w*|провер\w*|сканир\w*|карантин\w*|block\w*|filter\w*|scan\w*)\b"
)
_DENIED_CHECK = re.compile(r"\b(?:без|не(?:\s+(?:нужн\w*|хоч\w*|надо|требу\w*))?)\s+$")
_BEFORE_OPEN = re.compile(r"\b(?:до|перед)\s+открыти\w*\b")
_ENCRYPTION = re.compile(
    r"\b(?:зашифр\w*|шифров\w*|расшифр\w*|электронн\w*\s+подпис\w*|encrypt\w*|decrypt\w*)\b"
)
_DESKTOP_ATTACHMENT = re.compile(
    r"\b(?:скачанн\w*\s+(?:файл\w*|вложени\w*)|загруженн\w*\s+(?:файл\w*|вложени\w*)"
    r"|вложени\w*\s+(?:уже\s+)?скачан\w*|на\s+(?:рабоч\w*\s+)?(?:пк|компьютер\w*)"
    r"|из\s+браузер\w*)\b"
)
_MAIL_CHANNEL = re.compile(
    r"\b(?:почт(?:а|е|у|ой|ы)|почтов\w*\s+(?:шлюз\w*|вложени\w*)|входящ\w*\s+письм\w*|email|e-mail|smtp)\b"
)
_MAIL_SYSTEM_TOKEN = (
    r"(?:(?:microsoft\s+)?exchange(?:\s+(?:server(?:\s+20[0-9]{2})?|20[0-9]{2}|online))?"
    r"|mdaemon(?:\s+messaging\s+server)?|microsoft\s+365|postfix|zimbra|gmail|яндекс\s+360)"
)
_MAIL_SYSTEM = re.compile(rf"\b{_MAIL_SYSTEM_TOKEN}\b")
_MAIL_SYSTEM_NAMES = {
    "mdaemon": "MDaemon", "mdaemon messaging server": "MDaemon Messaging Server", "microsoft 365": "Microsoft 365",
    "postfix": "Postfix", "zimbra": "Zimbra", "gmail": "Gmail", "яндекс 360": "Яндекс 360",
}
_GATEWAY = r"(?:до\s+доставки|(?:на|для)\s+(?:(?:почтов\w*|smtp)\s+)?шлюз\w*)"
_GATEWAY_STAGE = re.compile(rf"\b{_GATEWAY}\b")
_MAILBOX_TOKEN = r"[1-9][0-9]{0,5}\s+(?:почтов\w*\s+)?(?:ящик\w*|mailbox(?:es)?)"
_MAILBOX_COUNT = re.compile(rf"\b{_MAILBOX_TOKEN}\b")
_MAILBOX_NONEXACT = re.compile(r"\b(?:до|от|около|примерно|более|менее)\s+$|[0-9]\s*[-–—]\s*$")
_SYSTEM_DETAIL = re.compile(
    rf"(?:(?:для|используем|у\s+нас(?:\s+используется)?|почтовая\s+система|сервер)\s+)?{_MAIL_SYSTEM_TOKEN}"
    rf"(?:\s+(?:на|под)(?:\s+ос)?\s+{PLATFORM.pattern})?"
)
_MAILBOX_DETAIL = re.compile(rf"(?:(?:для|всего|у\s+нас)\s+)?{_MAILBOX_TOKEN}")
_GATEWAY_DETAIL = re.compile(
    rf"(?:(?:проверять|проверка|блокировать)\s+)?(?:входящие\s+вложения\s+)?{_GATEWAY}(?:\s+{_GATEWAY})?"
)
_CHANNEL_DETAIL = re.compile(r"(?:это\s+)?(?:входящая\s+почта|электронная\s+почта|входящие\s+письма|вложения\s+во\s+входящей\s+почте)")


@dataclass(frozen=True)
class MailAttachmentReply:
    answer: str
    status: Literal["clarify", "unknown"]
    needs_channel: bool = False

    @property
    def actions(self) -> list[dict[str, str]]:
        return [
            {"label": label, "message": label}
            for label in ("Входящая почта", "Скачанные файлы на ПК")
        ] if self.needs_channel else []


def _text(value) -> str:
    return " ".join(value.casefold().replace("ё", "е").split()) if isinstance(value, str) else ""


def _mail_system_name(text: str) -> str | None:
    systems = set()
    for match in _MAIL_SYSTEM.finditer(text):
        if _DENIED_MAIL.search(text, 0, match.start()):
            continue
        name = match[0]
        if "exchange" in name:
            suffix = name.split("exchange", 1)[1].strip().removeprefix("server ")
            systems.add("Microsoft Exchange" + (f" {suffix.title()}" if suffix else ""))
        else:
            systems.add(_MAIL_SYSTEM_NAMES[name])
    return next(iter(systems)) if len(systems) == 1 else None


def mail_attachment_reply(text: str) -> MailAttachmentReply | None:
    """Ask only for missing attachment-filtering scope, or report unconfirmed fit."""
    text = _text(text)
    risk = _ATTACHMENT_RISK.search(text)
    checks = list(_ATTACHMENT_CHECK.finditer(text))
    if not _ATTACHMENT.search(text) or not (risk or checks) or _ENCRYPTION.search(text):
        return None
    if checks and all(_DENIED_CHECK.search(text, 0, check.start()) for check in checks):
        return None
    gateway = _GATEWAY_STAGE.search(text)
    if _DESKTOP_ATTACHMENT.search(text) and not gateway:
        return None
    mail = [match for pattern in (MAIL_SERVER, _MAIL_CHANNEL, _MAIL_SYSTEM) for match in pattern.finditer(text)]
    if mail and all(_DENIED_MAIL.search(text, 0, match.start()) for match in mail):
        return None
    if not mail:
        if risk and _BEFORE_OPEN.search(text):
            return MailAttachmentReply(
                "Это проверка вложений во входящей почте или проверка скачанных файлов на ПК?",
                "clarify", needs_channel=True,
            )
        return None
    system = _mail_system_name(text)
    intro = f"Почтовая система — {system}. " if system else ""
    counts = list(_MAILBOX_COUNT.finditer(text))
    exact_count = len(counts) == 1 and not _MAILBOX_NONEXACT.search(text, 0, counts[0].start())
    questions = []
    if not system:
        questions.append("Какая почтовая система используется?")
    if not gateway:
        questions.append("Проверять вложения на шлюзе до доставки или при открытии на ПК?")
    if not exact_count:
        questions.append("Сколько почтовых ящиков нужно защищать?")
    if questions:
        return MailAttachmentReply(intro + " ".join(questions), "clarify")
    return MailAttachmentReply(
        intro + "Для этих условий в каталоге пока не подтверждён вариант с проверкой опасных входящих вложений.",
        "unknown",
    )


def mail_attachment_desktop_detail(text: str) -> bool:
    return re.fullmatch(
        r"(?:проверка\s+)?скачанн(?:ые|ых)\s+(?:файл(?:ы|ов)|вложени(?:я|й))(?:\s+на\s+(?:пк|компьютере))?",
        _text(text).rstrip(" .!?"),
    ) is not None


def mail_attachment_detail(text: str) -> bool:
    """Accept a short mail-system, gateway, channel or mailbox-count refinement."""
    text = re.sub(r"^да\s*[,.;:]\s*", "", _text(text)).strip(" .!?;")
    clauses = [clause.strip(" .!?") for clause in re.split(r"\s*[,;]\s*|\.\s+", text)]
    return all(any(pattern.fullmatch(clause) for pattern in (
        _SYSTEM_DETAIL, _MAILBOX_DETAIL, _GATEWAY_DETAIL, _CHANNEL_DETAIL,
    )) for clause in clauses)


def self_hosted_request(text: str) -> bool:
    text = _text(text)
    return bool(_OWN_DEPLOYMENT.search(text) and any(
        not _DENIED_MAIL.search(text, 0, match.start())
        for pattern in (MAIL_SERVER, _CORPORATE_MAIL)
        for match in pattern.finditer(text)
    ))


def without_deployment_refinement(text: str) -> str:
    return _OWN_DEPLOYMENT.sub(" ", text).strip(" .,;!?")


def windows_server_year(platform: str) -> str | None:
    match = re.fullmatch(_WINDOWS_SERVER_RELEASE, platform)
    return match[1] if match else None


def without_local_host_version(text: str) -> str:
    """Treat a version attached to the buyer's own host as a deployment constraint."""
    return _WINDOWS_SERVER_HOST.sub(
        lambda match: match[0] if _WINDOWS_SERVER_PRODUCT_EDITION.match(text[match.end():]) else match[1], text,
    )


def windows_host_excluded(text: str) -> bool:
    return _WINDOWS_HOST_EXCLUDED.search(text) is not None


def license_timing_mentioned(text: str) -> bool:
    return _LICENSE_TIMING.search(text) is not None


def refine_windows_server(text: str, previous: str) -> str | None:
    match = _WINDOWS_SERVER_REPLY.fullmatch(_text(text).rstrip(" .!?"))
    previous = _text(previous)
    if (not match or not self_hosted_request(previous) or windows_host_excluded(previous)
            or any(not platform.startswith("windows") for platform in PLATFORM.findall(previous))):
        return None
    # Keep the deployment phrase when replacing the generic “Windows-сервере”.
    request = _HOST_OS_CLAUSE.sub(" ", _WINDOWS_HOST_MODIFIER.sub("", previous))
    return f"{_text(request).rstrip(' .!?')}. Под Windows Server {match[1]}."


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
    is_mail_server = MAIL_SERVER.search(" ".join((product, _text(row.get("category"))))) or "mdaemon messaging server" in product
    if row.get("available") is not True or not is_mail_server or _SECONDARY.search(evidence):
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
