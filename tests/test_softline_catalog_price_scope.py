import pytest

from backend.softline.consultation import consult
from backend.softline.index import Catalog, build_index
from backend.softline.planning import LocalPlanner


@pytest.fixture()
def catalog(tmp_path):
    path = tmp_path / "price-scope.sqlite3"
    index = [
        ("windows", "AS-100", "Aster Shield Standard", "Windows 10", {}),
        ("linux", "AS-200", "Aster Shield Professional", "Linux", {}),
        ("mixed", "AS-300", "Aster Shield Universal", "Windows 10, Linux", {}),
        ("server", "VS-100", "Vesper Shield Server", "Windows Server 2022", {}),
        ("conflict", "CS-100", "Cedar Shield", "Linux", {"Поддерживаемые платформы": "Linux не поддерживается"}),
        ("windows-product", "OS-100", "Boreal Windows 11 Pro", None, {}),
    ]
    build_index(path, [
        {"offer_id": offer_id, "vendor_code": code, "name": name, "price": "2100", "currency": "RUB",
         "url": f"https://store.softline.ru/test/{offer_id}",
         "attrs": {"Срок действия": "12 месяцев", "Тип лицензии": "Базовая",
                   **({"Операционная система": platform} if platform else {}), **extra}}
        for offer_id, code, name, platform, extra in index
    ], revision="test-price-scope")
    return Catalog(path)


@pytest.mark.parametrize("question", [
    "Какая цена у артикула AS-100, если он совместим с Linux?",
    "Поддерживает ли артикул AS-100 Linux и сколько он стоит?",
    "Сколько стоит артикул AS-100 при работе в Linux?",
    "Поддерживает ли артикул AS-100 Windows 10 и Linux и сколько стоит?",
    "Покажите цену по артикулу AS-100, если поддерживает Windows 10 или Linux?",
    "Какая цена по артикулу AS-100, если он не работает на Windows 10?",
    "Сколько стоит артикул AS-100, если работает на Windows 10–11?",
    "Сколько стоит артикул AS-100, если работает на Windows 10 и 11?",
    "Сколько стоит артикул AS-100, если работает от Windows 10?",
    "Сколько стоит артикул AS-100, если работает на Windows 10 и новее?",
    "Какая цена по артикулу AS-100, если он работает на Windows 2022?",
    "Какая цена по артикулу VS-100, если он работает на Windows?",
    "Какая цена по артикулу CS-100, если он совместим с Linux?",
    "Какая цена Aster Shield Standard, если совместим с Linux?",
])
def test_price_requires_proven_applicability_and_never_emits_wrong_card(catalog, question):
    result = consult(catalog, question)

    assert (result["path"], result["status"]) == ("C", "unknown")
    assert not result["offers"] and not result["sources"]
    assert "2100" not in result["answer"]
    assert "совместимость" in result["answer"]
    assert LocalPlanner(object()).refine(catalog, question, None, None, result) == (result, {})


@pytest.mark.parametrize(("question", "offer_id"), [
    ("Сколько стоит артикул AS-100?", "windows"),
    ("Какая цена у артикула AS-100, если он совместим с Windows 10?", "windows"),
    ("Поддерживает ли артикул AS-300 Windows 10 и Linux и сколько стоит?", "mixed"),
    ("Сколько стоит Boreal Windows 11 Pro?", "windows-product"),
])
def test_price_remains_for_exact_product_with_proven_or_unrestricted_scope(catalog, question, offer_id):
    result = consult(catalog, question)

    assert (result["path"], result["status"]) == ("C", "answered")
    assert "2100 RUB" in result["answer"]
    assert [source["offer_id"] for source in result["sources"]] == [offer_id]


def test_product_family_does_not_offer_incompatible_price_variants(catalog):
    result = consult(catalog, "Какова цена Aster Shield, если он совместим с Linux?")

    assert (result["path"], result["status"]) == ("C", "clarify")
    assert {offer["offer_id"] for offer in result["offers"]} == {"linux", "mixed"}


@pytest.mark.parametrize(("question", "unsupported"), [
    ("Поддерживает ли артикул AS-100 Linux?", "linux"),
    ("Будет ли работать артикул AS-100 на Windows 2022?", "windows 2022"),
    ("Поддерживает ли артикул AS-100 Windows Server 2022?", "windows server 2022"),
    ("Будет ли работать артикул AS-100 на Windows 10–11?", "windows 10"),
    ("Можно ли использовать артикул AS-100 без Windows 10?", "windows 10"),
])
def test_exact_sku_compatibility_does_not_present_a_different_platform_as_proof(catalog, question, unsupported):
    result = consult(catalog, question)

    assert (result["path"], result["status"]) == ("C", "unknown")
    assert f"совместимость с {unsupported}" in result["answer"]
    assert "Поддерживаемая ОС" not in result["answer"] and "Операционная система —" not in result["answer"]
    assert not result["offers"] and not result["sources"]


@pytest.mark.parametrize(("question", "expected"), [
    ("Поддерживает ли артикул AS-100 Windows 10?", "windows 10"),
    ("Подойдёт ли артикул VS-100 для Windows Server 2022?", "windows server 2022"),
])
def test_exact_sku_compatibility_cites_a_documented_supported_version(catalog, question, expected):
    result = consult(catalog, question)

    assert (result["path"], result["status"]) == ("C", "answered")
    assert f"Поддерживаемая ОС — {expected}" in result["answer"]
    assert result["sources"][0]["revision"] == "test-price-scope"


@pytest.mark.parametrize(("question", "expected"), [
    ("Можно ли перенести активированную лицензию по артикулу AS-100 на другой компьютер?",
     "перенос лицензии или активации"),
    ("Можно ли перенести активацию по артикулу AS-100?", "перенос лицензии или активации"),
    ("Если включён перенос лицензии по артикулу AS-100, сколько это стоит?", "перенос лицензии или активации"),
    ("Входят ли в лицензию по артикулу AS-100 бесплатные обновления и техподдержка?",
     "обновления в составе лицензии; техническая поддержка в составе лицензии"),
    ("Включает ли Aster Shield Standard техническую поддержку?", "техническая поддержка в составе лицензии"),
])
def test_contract_entitlements_require_evidence_beyond_generic_license_attrs(catalog, question, expected):
    result = consult(catalog, question)

    assert (result["path"], result["status"]) == ("C", "unknown")
    assert expected in result["answer"]
    assert "12 месяцев" not in result["answer"] and "2100" not in result["answer"]
    assert not result["offers"] and not result["sources"]
    assert LocalPlanner(object()).refine(catalog, question, None, None, result) == (result, {})
