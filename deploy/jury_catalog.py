"""The synthetic Meridian Studio family used for the optional jury edition-selection demo."""

EDITION_REVISION = "synthetic-jury-editions-v1"
EDITION_GUIDE = "Спросите «Помогите выбрать Meridian Studio», затем выберите «Продление» и «macOS»."


def edition_rows():
    # Same four license/platform/duration combinations as the Meridian family acceptance fixture.
    variants = [
        ("FAM-1", "Standard", "Linux", "Новая лицензия", "1 год"),
        ("FAM-2", "Standard", "Linux", "Продление", "2 года"),
        ("FAM-3", "Professional", "Windows", "Новая лицензия", "2 года"),
        ("FAM-4", "Professional", "macOS", "Продление", "1 год"),
    ]
    return [{"offer_id": sku, "group_id": "meridian", "name": f"Meridian Studio {edition} для {platform}",
             "url": f"https://store.softline.ru/fixture/{sku.lower()}/",
             "attrs": {"Редакция": edition, "Операционная система": platform,
                       "Тип лицензии": license_kind, "Срок действия": term}}
            for sku, edition, platform, license_kind, term in variants]
