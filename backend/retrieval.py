"""Small, local BM25 indexes over the authorised catalogue and published knowledge."""

from collections import Counter
from hashlib import sha256
from math import log
import re
from unicodedata import normalize

from .dataset import Dataset


STOP = set((
    "а в во и или на по за как для с со к не о об от до из у про что это ли бы "
    "есть нужны нужно можно какой какая какие какой сколько пожалуйста через после "
    "хочу скажите подскажите сравни сравните правила инструмент найти есть нужен"
).split())
SYNONYMS = (
    "антивирус защита endpoint",
    "копии бэкап резервное архивирование backup",
    "документы редактирование офис office",
    "пароли хранилище менеджер passkeeper",
    "дисконт скидка",
    "отсрочить отсрочка постоплата",
    "прайс каталог стоимость цена",
    "инн плательщик реквизиты",
    "артикул sku позиция",
    "удаленный vpn доступ remote",
    "остатки наличие",
    "исправить обновить актуализировать",
    "заново пересоздать пересобрать версия изменение",
    "несовместимые противоречие конфликт",
    "платежка счет",
)
RANK_FLOOR = 0.76
K1 = 1.2
B = 0.75


def tokens(text: str, *, normalized: bool) -> list[str]:
    clean = normalize("NFKC", text).casefold().replace("ё", "е")
    words = [word for word in re.findall(r"[а-яa-z0-9]+", clean)
             if word not in STOP and not word.isdigit()]
    return [word[:5] if normalized and len(word) > 5 and word[0] in "абвгдежзийклмнопрстуфхцчшщъыьэюя"
            else word for word in words]


GROUPS = [set(tokens(group, normalized=True)) for group in SYNONYMS]


def rank(query: str, rows: list[tuple[str, str, str]], *, normalized: bool) -> list[int]:
    if not rows:
        return []
    query_tokens = set(tokens(query, normalized=normalized))
    if not query_tokens:
        return []
    weights = {token: 1.0 for token in query_tokens}
    if normalized:
        for group in GROUPS:
            if query_tokens & group:
                for token in group:
                    weights.setdefault(token, 0.40)
    counters = []
    counts = Counter()
    for source_id, title, details in rows:
        counter = Counter(tokens(title, normalized=normalized) * 3 + tokens(details, normalized=normalized))
        counters.append(counter)
        counts.update(counter.keys())
    sizes = [sum(counter.values()) for counter in counters]
    mean_size = sum(sizes) / len(sizes) or 1
    idf = {word: log(1 + (len(rows) - counts[word] + 0.5) / (counts[word] + 0.5)) for word in weights}
    literal_ids = set(re.findall(r"\b[a-z]{1,3}\d{1,5}\b", query.casefold()))
    matches = []
    for i, (counter, size) in enumerate(zip(counters, sizes)):
        normalization = K1 * (1 - B + B * size / mean_size)
        score = sum(
            weight * idf[word] * counter[word] * (K1 + 1) / (counter[word] + normalization)
            for word, weight in weights.items() if counter[word]
        )
        if rows[i][0].casefold() in literal_ids:
            score += 100
        if score >= RANK_FLOOR:
            matches.append((score, i))
    return [index for _, index in sorted(matches, key=lambda item: (-item[0], item[1]))]


def search_products(query: str, dataset: Dataset, *, normalized: bool = True) -> list[dict]:
    products = list(dataset.products.values())
    rows = [(p["sku"], f"{p['sku']} {p['name']} {p['aliases']}",
             f"{p['description']} {p.get('compatibility') or ''}") for p in products]
    ranked = rank(query, rows, normalized=normalized)
    return [{"source_id": products[i]["sku"], "revision": dataset.revision, **products[i]} for i in ranked]


def source_id(article: dict) -> str:
    identifier = article.get("id")
    if identifier is not None:
        return f"published:{identifier}" if isinstance(identifier, int) else identifier
    fingerprint = sha256(f"{article['title']}\n{article['body']}".encode()).hexdigest()[:12]
    return f"kb:{fingerprint}"


def search_articles(query: str, published: list[dict], dataset: Dataset, *, normalized: bool = True) -> list[dict]:
    articles = [*dataset.articles, *published]
    rows = [(source_id(a), f"{a['title']} {a.get('aliases', '')}", a["body"]) for a in articles]
    return [{"source_id": rows[i][0], **articles[i]} for i in rank(query, rows, normalized=normalized)[:2]]
