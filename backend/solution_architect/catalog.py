"""Read verified attributes from the price list; keep unknown fields unknown."""

import csv
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re

from backend.dataset import Dataset, load_qa_dataset

from .models import Evidence, Purpose, Unit


# A tag is available only when the corresponding literal wording occurs in the price list.
PURPOSE_MARKERS = {
    "endpoint_protection": ("защита рабочих мест", "антивирус для рабочих станций"),
    "server_protection": ("защита серверов", "серверная защита"),
    "office": ("офисный пакет", "редактирование документов"),
    "collaboration": ("совместная работа",),
    "backup": ("резервное копирование", "архивирование данных"),
    "device_management": ("управление устройствами", "учет устройств"),
    "remote_access": ("удаленное подключение", "vpn для сотрудников"),
    "mail_security": ("фильтрация почты", "защита почты"),
    "password_management": ("менеджер паролей", "хранение паролей"),
    "monitoring": ("мониторинг доступности", "мониторинг инфраструктуры"),
    "network_security": ("сетевая фильтрация", "защита сетевого трафика"),
}
FEATURE_MARKERS = {
    "antivirus": ("антивирус",),
    "central_management": ("централизованное управление",),
    "advanced_protection": ("расширенная защита",),
    "document_editing": ("редактирование документов",),
    "document_collaboration": ("корпоративные документы и совместная работа",),
    "backup": ("резервное копирование",),
    "device_inventory": ("учет устройств",),
    "vpn": ("vpn для сотрудников",),
    "mail_filtering": ("фильтрация почты",),
    "password_storage": ("хранение паролей",),
    "availability_monitoring": ("мониторинг доступности",),
    "traffic_filtering": ("защита сетевого трафика",),
}
UNITS = {"per_user", "per_device", "per_server", "per_mailbox", "per_instance"}


def normalize(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def evidenced_tags(text: str, dictionary: dict) -> frozenset[str]:
    clauses = [
        clause for clause in re.split(r"[.!?;]", text)
        if not re.search(r"\b(?:не|нет|без|отсутств\w*|неподтвержден\w*)\b", clause)
    ]
    return frozenset(tag for tag, phrases in dictionary.items()
                     if any(phrase in clause for phrase in phrases for clause in clauses))


@dataclass(frozen=True)
class CatalogItem:
    sku: str
    name: str
    description: str
    unit: Unit | None
    price: Decimal | None
    platforms: tuple[str, ...]
    purposes: frozenset[Purpose]
    features: frozenset[str]

    def evidence(self, revision: str, field: str, value: str) -> Evidence:
        return Evidence(source_id=self.sku, source_revision=revision, field=field, value=value)


@dataclass(frozen=True)
class Catalog:
    revision: str
    items: tuple[CatalogItem, ...]

    @classmethod
    def from_dataset(cls, dataset: Dataset, units: dict[str, str] | None = None):
        items = []
        for sku, raw in sorted(dataset.products.items()):
            name, description = raw["name"], raw["description"]
            text = normalize(f"{name}. {description}")
            unit = (units or {}).get(sku)
            items.append(CatalogItem(
                sku=sku, name=name, description=description, unit=unit if unit in UNITS else None,
                price=raw["price"], platforms=tuple(
                    label.strip() for label in (raw.get("compatibility") or "").split(",") if label.strip()
                ),
                purposes=evidenced_tags(text, PURPOSE_MARKERS), features=evidenced_tags(text, FEATURE_MARKERS),
            ))
        return cls(dataset.revision, tuple(items))


def load_architect_qa(directory: Path) -> tuple[Dataset, Catalog]:
    dataset = load_qa_dataset(directory)
    products = (directory / "products_synthetic.csv").read_bytes()
    knowledge = (directory / "knowledge_synthetic.json").read_bytes()
    revision = sha256(sha256(products).digest() + sha256(knowledge).digest()).hexdigest()
    if dataset.revision != f"qa-v1:{revision}":
        raise ValueError("QA data changed during load")
    rows = csv.DictReader(StringIO(products.decode("utf-8-sig"), newline=""))
    units = {row["sku"]: row["pricing_unit"] for row in rows}
    return dataset, Catalog.from_dataset(dataset, units)
