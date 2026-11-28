"""Recognize a platform correction in an ongoing catalog discovery conversation."""
import re
from dataclasses import dataclass

from .references import PLATFORM


_OLD = rf"(?P<old>{PLATFORM.pattern})"
_NEW = rf"(?P<target>{PLATFORM.pattern})"
_TARGET_PREP = (r"(?:(?:нам\s+)?нуж(?:ен|на|но)\s+(?:(?:вариант|версия)\s+)?)?"
                r"(?:теперь\s+)?(?:(?:для|под|на)\s+)?(?:(?:ос|платформа)\s*[:=—-]?\s+)?")
_LEAD = re.compile(r"^(?:(?:а\s+)?(?:поправка|точнее|уточню|уточнение|теперь|а если)\b[\s,:]+)+")
_PATTERNS = tuple(re.compile(pattern + r"(?P<rest>.*)") for pattern in (
    rf"(?:мы\s+)?(?:переходим|перешли|перехожу|перешел|перешла)\s+со?\s+{_OLD}\s+на\s+{_NEW}",
    rf"(?:мы\s+)?(?:меняем|сменили|замените|поменяйте)\s+{_OLD}\s+на\s+{_NEW}",
    rf"(?:не|вместо)\s+(?:(?:для|под|на)\s+)?{_OLD}[\s,:—–-]+(?:а\s+)?{_TARGET_PREP}{_NEW}",
    rf"{_TARGET_PREP}{_NEW}\s+вместо\s+{_OLD}",
    rf"(?:у нас\s+|работаем\s+на\s+|используем\s+|(?:переходим|перешли|(?:меняем|поменяйте|замените)\s+(?:ос|платформу))\s+на\s+)?{_TARGET_PREP}{_NEW}",
))
_UNCHANGED = re.compile(
    r"[\s,;.!–—-]+(?:а\s+)?(?:(?:(?:все\s+)?остальн\w*(?:\s+(?:условия|требования))?|"
    r"число\s+пользователей|количество(?:\s+(?:пользователей|сотрудников))?)\s+"
    r"(?:без\s+изменений|прежн\w*|то\s+же|те\s+же|так\s+же|не\s+меня\w*|оставьте\s+как\s+было))[\s.!?]*$"
)
_ALTERNATIVE = re.compile(r"\s*(?:или|либо|/)\s*(?:(?:для|под|на)\s+)?" + PLATFORM.pattern)


@dataclass(frozen=True)
class Amendment:
    previous: str | None
    target: str
    trailing_constraints: str

    def has_alternative(self) -> bool:
        return bool(_ALTERNATIVE.fullmatch(self.trailing_constraints))


def parse(text: str) -> Amendment | None:
    """Preserve remaining words for the ordinary full-turn constraint validator."""
    text = _UNCHANGED.sub("", _LEAD.sub("", text)).strip(" .!?")
    for pattern in _PATTERNS:
        if match := pattern.fullmatch(text):
            return Amendment(match.groupdict().get("old"), match["target"], match["rest"])
    return None
