import sqlite3

import pytest

from backend.softline.index import Catalog, build_index


def example_offers():
    return [
        {
            "offer_id": "seed-1", "vendor_code": "ML-01", "name": "MailCore Standard",
            "group_id": "1", "vendor": "MailCore", "category_id": "email",
            "category": "Почтовый сервер", "attrs": {"Число пользователей": ["10", "25"]},
            "url": "https://catalog.example.test/mailcore-std", "available": False,
        },
        {
            "offer_id": "seed-2", "vendor_code": "ML-02", "name": "MailCore Pro",
            "group_id": "1", "vendor": "MailCore", "category_id": "email",
            "category": "Почтовый сервер", "attrs": {"Версия": "Pro"},
            "description": "<b>Архив</b> почты", "url": "https://catalog.example.test/mailcore-pro",
        },
        {
            "offer_id": "seed-3", "name": "Ёлка Облако", "category_id": "cloud",
            "description": "Программа для хранения архива.", "attrs": {},
            "url": "https://catalog.example.test/cloud",
        },
    ]


@pytest.mark.parametrize("compact", [False, True])
def test_search_recovers_ids_names_cyrillic_and_product_variants(tmp_path, compact):
    path = tmp_path / "catalog.sqlite"
    source = build_index(path, iter(example_offers()), revision="synthetic@one", compact=compact)
    catalog = Catalog(path)
    assert source == catalog.manifest()
    assert source["count"] == 3

    row, = catalog.search("ml01")
    assert row["offer_id"] == "seed-1"
    assert row["source_revision"] == "synthetic@one"
    assert row["attrs"] == {"Число пользователей": ["10", "25"]}
    assert row["available"] is False
    assert row["url"] == "https://catalog.example.test/mailcore-std"
    assert catalog.get("seed-2")["attrs"]["Версия"] == "Pro"
    assert catalog.get("missing") is None
    assert [row["offer_id"] for row in catalog.variants("seed-2")] == ["seed-2", "seed-1"]
    assert catalog.variants("seed-3") == []

    assert catalog.search("MAILCORE Stand")[0]["offer_id"] == "seed-1"
    assert len(catalog.search("Почтовый сервер")) == 2
    assert catalog.search("Почтовый сервер", category_id="cloud") == []
    assert catalog.search("архив", category_id="email")[0]["offer_id"] == "seed-2"
    assert catalog.search("elka oblako")[0]["offer_id"] == "seed-3"
    assert catalog.search("елка")[0]["offer_id"] == "seed-3"
    assert catalog.search('("missing") OR !"ML-01"') == []
    assert catalog.search("!?") == []


def test_failed_atomic_import_keeps_prior_snapshot(tmp_path):
    path = tmp_path / "catalog.sqlite"
    build_index(path, example_offers(), revision="old")

    def broken():
        yield {"offer_id": "new-10", "name": "New product"}
        raise OSError("bad input stream")

    with pytest.raises(OSError, match="bad input"):
        build_index(path, broken(), revision="bad")
    assert Catalog(path).manifest()["revision"] == "old"
    assert Catalog(path).get("new-10") is None
    assert [p.name for p in tmp_path.iterdir()] == [path.name]

    build_index(path, [{"offer_id": "new-10", "name": "New product"}], revision="new")
    assert Catalog(path).manifest()["revision"] == "new"
    assert Catalog(path).get("seed-1") is None


def test_exact_title_normalization_precedes_lexical_rank_and_optional_grouping(tmp_path):
    path = tmp_path / "catalog.sqlite"
    build_index(path, [
        *example_offers(),
        {"offer_id": "fuzzy-1", "name": "Облако Елка"},
        {"offer_id": "cloud-2", "name": "Ёлка Облако", "category_id": "remote"},
        {"offer_id": "other-mail", "name": "Cloud Mail", "category": "Почтовый сервер",
         "group_id": "other"},
    ], revision="synthetic@two")
    catalog = Catalog(path)
    assert [row["offer_id"] for row in catalog.search("Елка-Облако")] == ["cloud-2", "seed-3"]
    assert catalog.search("Елка-Облако", category_id="cloud")[0]["offer_id"] == "seed-3"
    assert len(catalog.search("Почтовый сервер")) == 3
    assert {row["group_id"] for row in catalog.search("Почтовый сервер", diversify=True)} == {"1", "other"}


def test_compact_storage_roundtrips_full_unicode_payload_and_keeps_tiny_rows_plain(tmp_path):
    plain_path, compact_path = tmp_path / "plain.sqlite3", tmp_path / "compact.sqlite3"
    large = dict(example_offers()[0], description="Подтверждённые характеристики. " * 1000)
    small = {"offer_id": "a"}
    rows = [large, small]
    build_index(plain_path, rows, revision="same-feed")
    build_index(compact_path, rows, revision="same-feed", compact=True)
    plain, compact = Catalog(plain_path), Catalog(compact_path)
    assert compact.get(large["offer_id"]) == plain.get(large["offer_id"])
    assert compact.get("a") == plain.get("a")
    assert compact.manifest() == plain.manifest()
    with compact._connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT typeof(payload) FROM offers WHERE offer_id=?", (large["offer_id"],)).fetchone()[0] == "blob"
        assert db.execute("SELECT typeof(payload) FROM offers WHERE offer_id='a'").fetchone()[0] == "text"


@pytest.mark.parametrize("compact", [False, True])
def test_like_fallback_when_sqlite_has_no_fts5(tmp_path, monkeypatch, compact):
    class SQLiteWithoutFTS(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if sql.startswith("CREATE VIRTUAL TABLE"):
                raise sqlite3.OperationalError("no such module: fts5")
            return super().execute(sql, parameters)

    original = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, factory=SQLiteWithoutFTS, **kw))

    path = tmp_path / "catalog.sqlite"
    assert build_index(path, example_offers(), revision="fallback", compact=compact)["search_mode"] == "sqlite-like"
    assert Catalog(path).search("MailCore Pro")[0]["offer_id"] == "seed-2"
    assert Catalog(path).search("elka")[0]["offer_id"] == "seed-3"
