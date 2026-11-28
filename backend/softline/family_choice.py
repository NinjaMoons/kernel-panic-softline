"""Ask one discriminating question about a source-grouped catalog shortlist."""
from collections import Counter
import re

from .enrichment_sources import build_anchor
from .license_facts import license_lifecycle
from .recovery import title_has_name
from .references import PLATFORM
from .scientific import _DURATION_FIELD, _DURATION_VALUE, _duration_value


_CHOICE = re.compile(r"\b(?:выбрать|помогите с выбором|чем отличаются|в чем (?:разница|отличие))\b")
_FRAMING = re.compile(r"\b(?:пожалуйста|помогите|подскажите|мне|нам|как|какую|какой|какие|лучше|"
                      r"вариант\w*|редакци\w*|верси\w*|лицензи\w*|продукт\w*|программ\w*|для|из|и)\b")
_LICENSE = re.compile(r"\b(?:первичн\w*|нов(?:ая|ую)|продление)(?:\s+лицензи[июя])?\b")
_TERM = re.compile(rf"\b(?:на|сроком на)\s+({_DURATION_VALUE})\b")
_AXES = ("license", "platform", "term")
_LABELS = {"new": "первичная лицензия", "renewal": "продление"}
_QUESTIONS = {"license": "Какой тип лицензии нужен", "platform": "Для какой операционной системы нужна программа",
              "term": "На какой срок нужна лицензия"}


def _fold(value):
    return " ".join(value.lower().replace("ё", "е").split())


def _term(value):
    hit = _DURATION_FIELD.fullmatch(value)
    if hit:
        months = _duration_value(hit["value"])
        return "бессрочно" if months == "perpetual" else f"{months} мес."
    return None


def _license(value):
    return _LABELS["renewal" if value.startswith("продлен") else "new"]


def _options(row):
    license_fact = license_lifecycle(row)
    license_locator = {"name": "/name", "attrs.Тип лицензии": "/attrs/Тип лицензии"}.get(license_fact.locator)
    os = build_anchor(row, "/attrs/Операционная система")
    period = build_anchor(row, "/attrs/Срок действия")
    return {
        "license": (_LABELS[license_fact.kind] if license_fact.kind in _LABELS
                    and license_locator and build_anchor(row, license_locator) else None),
        "platform": os.value.strip() if os and PLATFORM.fullmatch(_fold(os.value)) else None,
        "term": _term(_fold(period.value)) if period else None,
    }


def _named_request(text, name):
    """Recognize a single request and only the conditions we can actually enforce."""
    residue = text.replace(name, " ", 1) if name else text
    if not _CHOICE.search(residue):
        return None
    residue = _CHOICE.sub(" ", residue)
    conditions = {}
    for key, pattern, normalize in (("term", _TERM, lambda m: _term(m[1])),
                                    ("platform", PLATFORM, lambda m: m[0]),
                                    ("license", _LICENSE, lambda m: _license(m[0]))):
        values = {normalize(match) for match in pattern.finditer(residue)}
        if len(values) > 1 or None in values:
            return None
        if values:
            conditions[key] = _fold(values.pop())
            residue = pattern.sub(" ", residue)
    residue = re.sub(r"\b(?:под|на)\b", " ", _FRAMING.sub(" ", residue))
    return None if residue.strip(" .,!?;:«»\"—-") else conditions


def _same_group(rows, name):
    words = re.findall(r"\w+", name)
    specific = any(len(word) > 1 and not word.isdigit() and not _FRAMING.fullmatch(word) for word in words)
    return (specific and rows and all(rows) and rows[0].get("group_id") and rows[0].get("source_revision")
            and len({row["offer_id"] for row in rows}) == len(rows)
            and all(row.get("group_id") == rows[0]["group_id"] and row.get("source_revision") == rows[0]["source_revision"]
                    and title_has_name(row, words) and build_anchor(row, "/name")
                    for row in rows))


def _choice_actions(rows, facts, field):
    """Show which of the current catalog cards each answer would keep."""
    groups = {}
    for row, values in zip(rows, facts):
        label = values[field]
        if not label:
            return []
        group = groups.setdefault(_fold(label), {"label": label, "message": label, "matching_offers": []})
        group["matching_offers"].append({"id": row["offer_id"], "name": row["name"]})
    return [groups[key] for key in sorted(groups)] if 2 <= len(groups) <= 4 else []


def _shortlist(rows, facts, *, name, state, render):
    state.update(path="A", query=name, candidate_ids=[row["offer_id"] for row in rows], selected_offer_id=None,
                 clarification="")
    state.pop("family_choice", None)
    # Only ask a question every shown card can answer. Minimize the largest remaining group.
    best = None
    for order, key in enumerate(_AXES):
        if any(not values[key] for values in facts):
            continue
        labels = {_fold(values[key]): values[key] for values in facts}
        if not 2 <= len(labels) <= 4:
            continue
        counts = Counter(_fold(values[key]) for values in facts)
        rank = (max(counts.values()), order)
        if best is None or rank < best[0]:
            best = rank, key, labels
    if not best:
        return None
    _, key, options = best
    state.update(clarification="family_choice", family_choice={"field": key, "revision": rows[0]["source_revision"]})
    labels = [options[k] for k in sorted(options)]
    answer = f"В показанных карточках указаны разные варианты. {_QUESTIONS[key]} — " + " или ".join(labels) + "?"
    result = render(answer, state, "A", "clarify", rows)
    result["actions"] = _choice_actions(rows, facts, key)
    return result


def retained(raw):
    if isinstance(raw, dict) and raw.get("field") in _AXES and isinstance(raw.get("revision"), str):
        revision = raw["revision"]
        if 0 < len(revision) <= 128:
            return {"field": raw["field"], "revision": revision}
    return None


def _reply(key, text):
    value = re.sub(r"^(?:(?:мне |нам )?нуж(?:ен|на|но)\s+)?(?:(?:под|для|на)\s+)?", "",
                   text.strip(" .!?"))
    if key == "term":
        return _term(value)
    if key == "license" and _LICENSE.fullmatch(value):
        return _license(value)
    if key == "platform" and PLATFORM.fullmatch(value):
        return value
    return None


def is_choice_reply(state, message):
    pending = state.get("family_choice")
    return bool(pending and _reply(pending["field"], _fold(message)))


def _retained_rows(catalog, offer_ids):
    if get_many := getattr(catalog, "get_many", None):
        return get_many(offer_ids)
    return [catalog.get(ref) for ref in offer_ids]


def resume_actions(catalog, state, offer_ids):
    """Recheck the options shown to this session against the current source."""
    pending = state.get("family_choice")
    if not pending or not isinstance(offer_ids, list) or not 2 <= len(offer_ids) <= 6:
        return []
    if not all(isinstance(ref, str) and 0 < len(ref) <= 128 for ref in offer_ids):
        return []
    rows = _retained_rows(catalog, offer_ids)
    if not _same_group(rows, state["query"]) or rows[0]["source_revision"] != pending["revision"]:
        return []
    return _choice_actions(rows, [_options(row) for row in rows], pending["field"])


def turn(catalog, text, current, *, named_spans, render, limit):
    pending = current.get("family_choice")
    if pending:
        key = pending["field"]
        value = _reply(key, text)
        if value:
            rows = _retained_rows(catalog, current["candidate_ids"])
            if not _same_group(rows, current["query"]) or rows[0]["source_revision"] != pending["revision"]:
                return render("Подборка изменилась. Укажите название продукта, чтобы сверить актуальные варианты.",
                              {}, "A", "clarify")
            facts = [_options(row) for row in rows]
            if any(not fact[key] for fact in facts) or len({_fold(fact[key]) for fact in facts}) < 2:
                return render("По текущим карточкам это различие не подтверждается. Уточните нужный артикул.",
                              {}, "A", "clarify")
            chosen = [(row, f) for row, f in zip(rows, facts) if f[key] and _fold(f[key]) == _fold(value)]
            if not chosen:
                return render("В показанных карточках этот вариант не подтверждён. Можно уточнить другую редакцию.",
                              current, "A", "clarify", rows)
            narrowed, facts = map(list, zip(*chosen))
            state = dict(current)
            if question := _shortlist(narrowed, facts, name=current["query"], state=state, render=render):
                return question
            return render(f"По выбранному условию в показанной подборке осталось позиций: {len(narrowed)}. "
                          "Характеристики и источники приведены в карточках.", state, "A", "results", narrowed)
    if not _CHOICE.search(text) or current.get("clarification") == "catalog_compare":
        return None
    quotes = re.findall(r'[«"]([^«»"]{2,150})[»"]', text)
    names, rejected = (quotes, False) if quotes else named_spans(text)
    if rejected or len(names) > 1:
        return None
    name = names[0] if names else ""
    known = _named_request(text, name)
    if known is None:
        return None
    if name:
        rows = catalog.search(name, limit=limit + 1)
    elif current["candidate_ids"]:
        name = current["query"]
        rows = _retained_rows(catalog, current["candidate_ids"])
    else:
        return None
    if len(rows) < 3 or not _same_group(rows, name):
        return None
    if names and known and (variants := getattr(catalog, "variants", None)):
        # A ranked first page is not the source family's full set of editions.
        # Keep its order, then examine up to 50 source-group siblings for a confirmed fit.
        seed = rows[0]
        words = re.findall(r"\w+", name)
        pool = {row["offer_id"]: row for row in rows}
        for row in variants(seed["offer_id"], limit=50):
            if (row.get("group_id") == seed["group_id"] and row.get("source_revision") == seed["source_revision"]
                    and title_has_name(row, words) and build_anchor(row, "/name")):
                pool.setdefault(row["offer_id"], row)
        confirmed = []
        for row in pool.values():
            facts = _options(row)
            if all(facts[key] and _fold(facts[key]) == value for key, value in known.items()):
                confirmed.append(row)
                if len(confirmed) == limit:
                    break
        if confirmed:
            rows = confirmed
    rows = rows[:limit]
    facts = [_options(row) for row in rows]
    state = {} if names else dict(current)
    state.update(path="A", query=name, candidate_ids=[row["offer_id"] for row in rows], selected_offer_id=None,
                 clarification="")
    state.pop("family_choice", None)
    if any(not fact[key] for fact in facts for key in known):
        return render("В части показанных карточек указанное условие не подтверждено. "
                      "Какую карточку проверить подробнее?", state, "A", "clarify", rows)
    filtered = [(row, fact) for row, fact in zip(rows, facts)
                if all(_fold(fact[key]) == value for key, value in known.items())]
    if not filtered:
        return render("В показанных карточках указанная комбинация условий не подтверждена. "
                      "Можно уточнить другую редакцию.", state, "A", "clarify", rows)
    rows, facts = map(list, zip(*filtered))
    if question := _shortlist(rows, facts, name=name, state=state, render=render):
        return question
    if known:
        return render(f"Указанное условие подтверждено в карточках: {len(rows)}. "
                      "Можно открыть подходящую позицию.", state, "A", "results", rows)
    return None
