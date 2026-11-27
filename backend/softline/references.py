"""Text references shared by Softline consultation and Store policy routing."""

import re


SKU_REFERENCE = re.compile(
    r"\b(?:артикул(?:ом|у|а)?|sku|код(?:ом|а|у)?\s+(?:товара|позиции)"
    r"|(?:товар(?:а|е|у|ом)?|позици(?:я|и|ю|ей))\s+с\s+кодом"
    r"(?!\s+(?:товара|позиции|заявки|валюты|регистрации)\b))"
    r"(?:\s*[:№#]\s*|\s+)([\w./+-]{1,128})"
)
_OS_VERSION = r"\d{1,2}(?:\.\d{1,2}){0,2}"
PLATFORM = re.compile(
    r"\b(?:windows(?:\s+(?:server(?:\s+20\d{2})?|\d{1,2}))?|"
    rf"(?:astra linux|linux|macos|ubuntu|android|ios)(?:\s+{_OS_VERSION})?)\b"
)
