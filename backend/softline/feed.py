"""Stream the Softline YML catalog without loading the shop or offer list in memory."""

from collections import Counter
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import gzip
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import TreeBuilder
from xml.parsers import expat


@dataclass
class FeedStats:
    elements: Counter = field(default_factory=Counter)
    offer_fields: Counter = field(default_factory=Counter)
    param_fields: Counter = field(default_factory=Counter)
    missing: Counter = field(default_factory=Counter)
    offers: int = 0
    indexed: int = 0
    duplicate_ids: int = 0
    categories: int = 0
    groups: int = 0
    feed_date: str = ""


@contextmanager
def open_feed_xml(path: Path):
    """Open the XML stream of a plain or gzip-encoded catalog."""
    with path.open("rb") as raw:
        signature = raw.read(2)
        raw.seek(0)
        if signature == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=raw) as stream:
                yield stream
        else:
            yield raw


def _records(chunks: Iterable[bytes], stats: FeedStats):
    parser = expat.ParserCreate(namespace_separator="}")
    stack = []
    pending = []
    target = None

    def forbid_doctype(*_):
        raise ValueError("DTD and entities are forbidden in catalog XML")

    def doctype(name, system_id, public_id, has_internal_subset):
        # The provided feed declares a YML schema. Record that shape and never resolve it.
        if (name, system_id, public_id, has_internal_subset) != ("yml_catalog", "shops.dtd", None, 0):
            forbid_doctype()

    def start(tag, attributes):
        nonlocal target
        tag = tag.rsplit("}", 1)[-1]
        if not stack:
            if tag != "yml_catalog":
                raise ValueError("Expected a YML catalog")
            stats.feed_date = attributes.get("date", "")
        if len(stack) >= 48:
            raise ValueError("Catalog XML exceeds the supported nesting depth")
        stack.append(tag)
        if stack[-2:] in (["categories", "category"], ["offers", "offer"]):
            target = TreeBuilder()
        if target is not None:
            target.start(tag, attributes)

    def end(tag):
        nonlocal target
        tag = tag.rsplit("}", 1)[-1]
        stats.elements[tag] += 1
        if target is not None:
            target.end(tag)
            if stack[-2:] in (["categories", "category"], ["offers", "offer"]):
                pending.append(target.close())
                target = None
        stack.pop()

    def text(value):
        if target is not None:
            target.data(value)

    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = doctype
    parser.ExternalEntityRefHandler = forbid_doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    for chunk in chunks:
        parser.Parse(chunk, False)
        yield from pending
        pending.clear()
    parser.Parse(b"", True)


def _value(element, name):
    return (element.findtext(name) or "").strip() or None


def _url(value):
    if not value:
        return None
    try:
        url = urlsplit(value)
        if url.scheme in {"http", "https"} and url.hostname == "store.softline.ru" and not url.username:
            return value
    except ValueError:
        pass
    return None


def _price(value):
    if value and len(value) <= 30:
        try:
            amount = Decimal(value)
            if amount.is_finite() and amount > 0:
                return value
        except InvalidOperation:
            pass
    return None


def _category_path(key, categories):
    path = []
    seen = set()
    while key in categories and key not in seen:
        seen.add(key)
        name, key = categories[key]
        if name:
            path.append(name)
    return " / ".join(reversed(path))


def read_offers(path: Path, stats: FeedStats):
    """Yield index rows and accumulate schema/presence counts for the full stream."""
    with open_feed_xml(path) as stream:
        yield from parse_offers(iter(lambda: stream.read(256 * 1024), b""), stats)


def parse_offers(chunks: Iterable[bytes], stats: FeedStats):
    """Yield index rows from a stream of decoded XML bytes."""
    categories = {}
    paths = {}
    offer_ids = set()
    groups = set()
    for element in _records(chunks, stats):
        if element.tag == "category":
            key = element.get("id")
            if key:
                categories[key] = ((element.text or "").strip(), element.get("parentId"))
            continue
        stats.offers += 1
        stats.offer_fields.update({child.tag for child in element})
        offer_id = (element.get("id") or "").strip()
        name = _value(element, "name")
        if not offer_id or not name:
            stats.missing["offer_id" if not offer_id else "name"] += 1
            continue
        if offer_id in offer_ids:
            stats.duplicate_ids += 1
            continue
        offer_ids.add(offer_id)
        values = {}
        units = {}
        for param in element.findall("param"):
            label = (param.get("name") or "").strip()
            value = (param.text or "").strip()
            if label:
                stats.param_fields[label] += 1
            if label and value:
                variants = values.setdefault(label, [])
                if value not in variants:
                    variants.append(value)
                if param.get("unit"):
                    units.setdefault(label, []).append(param.get("unit"))
        attrs = {key: items[0] if len(items) == 1 else items for key, items in values.items()}
        group = element.get("group_id") or _value(element, "group_id")
        if group:
            groups.add(group)
        category_id = _value(element, "categoryId")
        if category_id not in paths:
            paths[category_id] = _category_path(category_id, categories)
        version = attrs.get("Версия")
        row = {
            "offer_id": offer_id, "name": name, "url": _url(_value(element, "url")),
            "vendor": _value(element, "vendor"), "vendor_code": _value(element, "vendorCode"),
            "group_id": group, "category_id": category_id,
            "category": categories.get(category_id, (None, None))[0], "category_path": paths[category_id],
            "description": _value(element, "description"), "attrs": attrs, "param_units": units,
            "price": _price(_value(element, "price")), "currency": _value(element, "currencyId"),
            "available": {"true": True, "false": False}.get(element.get("available")),
            "version": version if isinstance(version, str) else None,
        }
        for key in ("url", "vendor", "vendor_code", "category", "group_id", "price", "currency", "available", "version"):
            if row[key] is None:
                stats.missing[key] += 1
        stats.indexed += 1
        yield row
    stats.categories = len(categories)
    stats.groups = len(groups)
    if not stats.indexed:
        raise ValueError("Catalog contains no indexable offers")
