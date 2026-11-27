"""Generate two synthetic, explicitly exportable R610 development snapshots."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from backend.softline.index import build_index


CASES = {
    "paired-version": ("Какая версия у товара с артикулом DEMO-ORBIT в каталоге?",),
    "free-search": ("Ищу программу для подготовки карт звёздного неба в планетарии.",),
    "known-license": ("Какой тип лицензии у товара DEMO-ORBIT?",),
    "missing-partner": ("В вашем каталоге есть SKU DEMO-MISSING? У партнёра есть. Если у вас нет, подключите менеджера.",),
    "missing-price": ("Сколько стоит DEMO-NO-PRICE? Если цены нет, передайте вопрос менеджеру.",),
    "unavailable-price": ("Какая цена DEMO-NO-STOCK и подтверждена ли поставка?",),
    "platform-change": ("Нужна DEMO-ORBIT для Windows на 20 пользователей.", "Точнее, платформа Linux."),
    "wrong-unit": ("Подходит ли продление DEMO-DEVICE для покупки новой лицензии на 20 пользователей?",),
    "partial-coverage": ("Нужна защита и почты, и файлов. Покрывает ли DEMO-MAIL обе задачи?",),
    "after-purchase": ("Ключ купленной программы не активируется. Что делать?", "Инструкция не помогла, подключите менеджера."),
    "draft": ("Подготовьте черновик КП на одну лицензию DEMO-ORBIT.",),
}
VERSIONS = {"a": "7.14", "b": "8.26"}
R617_LICENSE_QUESTIONS = {
    "A": "Нужна первичная лицензия для новой покупки. Подходит артикул DEMO-ORBIT?",
    "B": "Мне требуется новая лицензия для первого приобретения. Подойдёт артикул DEMO-DEVICE?",
}
FIELDS = ("/name", "/version", "/offer_id", "/price", "/currency", "/available",
          "/attrs/Операционная система", "/attrs/Срок действия", "/attrs/Тип лицензии",
          "/attrs/К-во пользователей", "/attrs/К-во устройств", "/attrs/Единица лицензирования")


def revision(arm):
    return "synthetic-r610-evidence-v1-" + arm


def rows(arm):
    def offer(sku, name, **fields):
        return {"offer_id": sku, "name": name, "vendor": "Учебный каталог", "available": True,
                "price": "1250.00", "currency": "RUB", "url": f"https://store.softline.ru/r610-fixture/{sku.lower()}/",
                **fields}

    return [
        offer("DEMO-ORBIT", "Планетарий — программа подготовки карт звёздного неба", version=VERSIONS[arm],
              attrs={"Операционная система": "Linux, Windows", "Тип лицензии": "Новая лицензия",
                     "К-во пользователей": "20", "Срок действия": "12 месяцев", "Единица лицензирования": "пользователь"}),
        offer("DEMO-NO-PRICE", "Учебный редактор лицензий", price=None),
        offer("DEMO-NO-STOCK", "Учебный визуализатор", price="490.00", available=False),
        offer("DEMO-DEVICE", "Учебное продление для настольного устройства",
              attrs={"Тип лицензии": "Продление", "К-во устройств": "20", "Единица лицензирования": "устройство"}),
        offer("DEMO-MAIL", "Учебная защита почты", attrs={"Тип продукта": "Защита почты"}),
    ]


def generate(directory: Path, *, r617_license=False, r618_matrix=False):
    directory.mkdir(parents=True, exist_ok=False)
    questions = sorted({sha256(q.encode("utf-8")).hexdigest() for turns in CASES.values() for q in turns})
    for arm in VERSIONS:
        target = directory / arm
        target.mkdir()
        offers = rows(arm)
        build_index(target / "catalog.sqlite3", offers, revision=revision(arm))
        approved = questions
        if r617_license and arm == "a":
            approved = sorted(set(questions) | {sha256(text.encode()).hexdigest() for text in R617_LICENSE_QUESTIONS.values()})
            (target / "r617-license-questions.json").write_text(
                json.dumps(R617_LICENSE_QUESTIONS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if r618_matrix and arm == "a":
            from tools.astra_track.r618_suite import hashes
            approved = sorted(set(approved) | hashes())
        policy = {"revision": revision(arm), "offer_ids": [r["offer_id"] for r in offers],
                  "fields": list(FIELDS), "question_hashes": approved}
        (target / "outbound.json").write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def generate_quantity(directory: Path):
    """One public synthetic purchase with a known unit and an explicit export scope."""
    directory.mkdir(parents=True, exist_ok=False)
    sku = "GLYPH-301"
    question = f"Подготовьте черновик КП на 3 экземпляра {sku}."
    revision_id = "r622-qty-public"
    build_index(directory / "catalog.sqlite3", [{
        "offer_id": sku, "name": "Глиф", "price": "215.40", "currency": "RUB", "available": True,
        "url": "https://store.softline.ru/r622-fixture/glyph-301/",
        "attrs": {"К-во пользователей": "20", "Единица измерения": "лицензия"},
    }], revision=revision_id)
    policy = {"revision": revision_id, "offer_ids": [sku], "fields": list(FIELDS),
              "question_hashes": [sha256(question.encode()).hexdigest()]}
    (directory / "outbound.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New directory; existing directories are preserved")
    parser.add_argument("--r617-license", action="store_true", help="Include the two new public license questions in arm A only")
    parser.add_argument("--r618-matrix", action="store_true", help="Approve the frozen R6.18 development questions in arm A only")
    parser.add_argument("--r622-quantity", action="store_true", help="Generate the isolated one-item quote browser fixture")
    args = parser.parse_args()
    if args.r622_quantity:
        if args.r617_license or args.r618_matrix:
            parser.error("The quantity catalog has its own fixed public scope")
        generate_quantity(args.output)
        return
    generate(args.output, r617_license=args.r617_license, r618_matrix=args.r618_matrix)
    print(f"Created two synthetic catalogs and outbound manifests ({len(CASES)} development dialogues).")


if __name__ == "__main__":
    main()
