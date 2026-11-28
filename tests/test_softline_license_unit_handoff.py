"""A missing count in the requested unit must survive the agent's manager handoff."""

from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from backend.softline.catalog_agent import CatalogAgent, OutboundPolicy
from backend.softline.index import Catalog, build_index
from backend.softline.responses_runtime import NativeCall, ResponseTurn


SKU = "MARKER-31"
REF = "catalog:" + SKU
SEATS = "/attrs/К-во пользователей"
DEVICES = "/attrs/К-во устройств"
REVISION = "unit-check-v1"


def run_handoff(tmp_path, question, wanted, published, allowed):
    path = tmp_path / "catalog.sqlite3"
    build_index(path, [{"offer_id": SKU, "name": "Учебная лицензия", "url": "https://store.softline.ru/example/",
                        "attrs": {published.removeprefix("/attrs/"): "12"}}], revision=REVISION)
    steps = [("search", {"query": SKU, "exact": True}), ("read", {"ref": REF, "field": wanted}),
             ("handoff", {"reason": "missing_evidence"})]
    turns = [ResponseTurn("completed", None, "", (NativeCall(str(i), name, json.dumps(args)),),
                          None, None, None, ()) for i, (name, args) in enumerate(steps)]
    final = {"action": "handoff", "ref": None, "field": None, "value": None}
    turns.append(ResponseTurn("completed", None, json.dumps(final), (), None, None, None, ()))
    provider = Mock(profile="ollama", model="mock", retry_missing_native=False)
    provider.step.side_effect = turns
    policy = OutboundPolicy(revision=REVISION, question_hashes=[sha256(question.encode()).hexdigest()],
                            offer_ids=[SKU], fields=allowed)
    return CatalogAgent(provider, None, None, policy).run(Catalog(path), question, None, None)


@pytest.mark.parametrize(("count", "key", "wanted", "published"), [
    ("12 пользователей", "seats", SEATS, DEVICES), ("5 устройств", "devices", DEVICES, SEATS),
])
def test_ground_missing_unit_and_preserve_manager_handoff(tmp_path, count, key, wanted, published):
    question = f"Подходит ли артикул {SKU} для {count}?"
    result, trace = run_handoff(tmp_path, question, wanted, published, ["/name", SEATS, DEVICES])
    assert result["assessment"]["conditions"] == [{"key": key, "status": "unknown"}]
    assert result["assessment"]["verdict"] == result["status"] == "unknown"
    assert result["manager_offer_ids"] == [SKU] and result["escalate"] and not result["offers"]
    source, = result["sources"]
    assert (source["offer_id"], source["locator"], source["value"]) == (SKU, published, "12")
    assert source["content_sha256"] == sha256(b"12").hexdigest()
    assert "12" in result["answer"] and published.split()[-1] in result["answer"]
    assert trace["model_calls"] == 4 and trace["server_checked"] and not trace["model_applied"]


@pytest.mark.parametrize(("tail", "allow_devices"), [("", False), (" и резервного копирования", True)])
def test_unavailable_field_or_unparsed_purpose_stays_unbound(tmp_path, tail, allow_devices):
    question = f"Подходит ли артикул {SKU} для 12 пользователей{tail}?"
    fields = ["/name", SEATS] + ([DEVICES] if allow_devices else [])
    result, trace = run_handoff(tmp_path, question, SEATS, DEVICES, fields)
    assert result["escalate"] and not result.get("sources") and not trace.get("server_checked")
