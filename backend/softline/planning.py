"""Optional loopback model planning for ambiguous catalog consultations."""

import os
import re
from threading import BoundedSemaphore
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.agent_core import OllamaStructured
from backend.model_gateway import GuardedGateway

from .backup_scope import excludes_cloud, requires_free
from .consultation import (
    ANTIVIRUS, BACKUP, BUDGET, COUNT, DOCUMENTS, PLATFORM_REQUIREMENT, TURN_CHANGE, _outside_catalog_duration,
    consult, requires_exact_item,
)
from .journal import _redact
from .ollama_tools_runtime import installed_gguf
from .planner_tools import MODE, run_tool
from .responses_runtime import ResponsesError
from .license_devices import requested_devices
from .license_facts import license_lifecycle
from .mail_scope import MAIL_SERVER, secondary_line
from .photo_editing import perpetual_only
from .purpose import _SECONDARY
from .references import SKU_REFERENCE


TOPICS = {
    "backup": "резервное копирование",
    "mail_server": "почтовый сервер",
    "antivirus": "антивирус",
    "documents": "документооборот",
    "graphics": "редактор изображений",
    "virtualization": "виртуализация",
}
# A full-text hit in a description can name another class of software. Require
# primary-category evidence before using a guessed goal to render a recommendation.
DISCOVERY_CATEGORIES = {
    "backup": BACKUP, "mail_server": MAIL_SERVER, "antivirus": ANTIVIRUS, "documents": DOCUMENTS,
    "graphics": re.compile(r"\b(?:графическ\w*\s+редактор\w*|редактор\w*\s+изображен\w*|image editors?)\b"),
    "virtualization": re.compile(r"\b(?:виртуализаци\w*|virtuali[sz]ation)\b"),
}
ANCILLARY = re.compile(r"\b(?:модул[ьяи]|modules?|training|семинар\w*|курс(?:ы|ов)?|аксессуар\w*|plug[ -]?in)\b")


def _primary_discovery_set(topic, offers):
    category = DISCOVERY_CATEGORIES[topic]
    family_seen = False
    for offer in offers:
        title = _normalized(offer.get("name") or "")
        kind = _normalized((offer.get("attrs") or {}).get("Тип лицензии") or "")
        leaf = _normalized(offer.get("category") or "")
        role = " ".join((title, kind, leaf))
        license_kind = license_lifecycle(offer).kind
        if _SECONDARY.search(role) or ANCILLARY.search(role) or license_kind in {"conflict", "renewal"}:
            return False
        if topic == "mail_server" and secondary_line(offer):
            return False
        if category.search(leaf):
            family_seen = True
        elif not (category.search(title) and license_kind == "new"):
            return False
    # Some first-party editions sit in general departments. Their own title
    # and new-license evidence can supplement a category-confirmed shortlist.
    return family_seen


FIELDS = {
    "price": "Какая цена?",
    "availability": "Есть ли в наличии?",
    "version": "Какая версия?",
    "license": "Какие условия лицензии?",
}
PROMPT = (
    "Распознай цель русскоязычного покупателя ПО. Не придумывай товары, характеристики, цены или ID. "
    "Доступные действия: discover (подбор, target — backup, mail_server, antivirus, documents, graphics, virtualization), "
    "find_product (известное название, target — дословное название из запроса), "
    "inspect_offer (вопрос по уже выбранной позиции, target — price, availability, version, license), "
    "clarify (цель неизвестна, target пустой). "
    "Для любого действия кроме clarify поле evidence — одна дословная часть входной реплики, подтверждающая действие. "
    "Снимки и восстановление данных после сбоя относятся к backup. Если покупатель назвал продукт, не заменяй его. "
    "Поле target — строка, сопоставляй описание с одним из перечисленных допустимых значений."
)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["discover", "find_product", "inspect_offer", "clarify"]
    evidence: str = Field(max_length=180)
    target: str = Field(max_length=100)


def _normalized(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _adapt(plan: Plan, message: str, state, selected_offer_id):
    text = _normalized(message)
    evidence = _normalized(plan.evidence)
    if len(evidence) < 3 or evidence not in text:
        return None
    if plan.action == "discover" and plan.target in TOPICS and not selected_offer_id:
        if requires_exact_item(text):
            return None
        return ("discover", message, {"discovery_hint": TOPICS[plan.target]})
    if plan.action == "find_product" and not selected_offer_id:
        title = _normalized(plan.target)
        if len(title) >= 3 and title in evidence:
            return ("find_product", message, {"product_hint": plan.target})
    if (
        plan.action == "inspect_offer" and plan.target in FIELDS
        and not any(pattern.search(text) for pattern in (BUDGET, COUNT, PLATFORM_REQUIREMENT))
    ):
        selected = selected_offer_id or (state or {}).get("selected_offer_id")
        if isinstance(selected, str) and not (TURN_CHANGE.match(text) or re.search(r"\b(?:другой продукт|другую программу)\b", text)):
            return ("inspect_offer", message + ". " + FIELDS[plan.target], {"selected_offer_id": selected})
    return None


class LocalPlanner:
    COOLDOWN_SECONDS = 15.0

    def __init__(self, provider, *, verify_model=None):
        self.provider = provider
        self.verify_model = verify_model
        self.capacity = BoundedSemaphore(1)
        self.retry_after = 0.0

    def refine(self, catalog, message, state, selected_offer_id, baseline):
        if (
            baseline["status"] not in {"clarify", "unknown"}
            or baseline["offers"] or baseline["sources"] or baseline.get("documentation")
            or baseline.get("actions")
            or baseline["state"]["clarification"] in {
                "file_history", "photo_scope", "device_scope", "device_unit", "backup_local", "goal_priority",
                "selected_catalog_fact", "catalog_compare", "cal_scope", "purchase_term", "price_cap", "desktop_guest",
                "mail_scope", "mail_attachment", "windows_family", "windows_desktop", "office_family", "pdf_scope",
                "accounting_family",
            }
            or (baseline["path"] == "B" and baseline["state"].get("device_count") is not None)
            or (baseline["path"] == "A" and baseline["state"].get("mail_seats") is not None)
            or (baseline["path"], baseline["status"]) == ("A", "unknown")
        ):
            return baseline, {}
        text = _normalized(message)
        # Generic model-directed discovery has no positive eligibility check for
        # free licensing, perpetual terms, or on-premises deployment.
        requirements = _normalized(f"{message}. {baseline['state']['requirements']}")
        if excludes_cloud(requirements) or perpetual_only(requirements) or requires_free(requirements):
            return baseline, {}
        if requested_devices(text)[1]:
            return baseline, {}
        if baseline["path"] == "C" and _outside_catalog_duration(text):
            return baseline, {}
        if requires_exact_item(text) and SKU_REFERENCE.search(text):
            return baseline, {}
        if _redact(message, len(message)) != message:
            return baseline, {"model_status": "private_input"}
        if not self.capacity.acquire(blocking=False):
            return baseline, {"model_status": "busy"}
        if monotonic() < self.retry_after:
            self.capacity.release()
            return baseline, {"model_status": "cooldown"}
        gateway = GuardedGateway(self.provider, max_calls=1, max_retries=0)
        trace = {
            "mode": "model_fallback", "model": gateway.model, "model_status": "invalid",
            "input_tokens": None, "output_tokens": None, "model_applied": False,
        }
        try:
            if self.verify_model is not None:
                trace["provider"] = "ollama"
                trace["model_digest"] = self.verify_model()
            output = gateway.request("plan_catalog_turn", PROMPT, {
                "message": message[:1000],
                "has_selected_offer": bool(selected_offer_id or (state or {}).get("selected_offer_id")),
                "baseline_path": baseline["path"],
            }, Plan.model_json_schema())
            if output.usage is not None:
                trace.update(input_tokens=output.usage.prompt_tokens, output_tokens=output.usage.completion_tokens)
            if not output.arguments:
                return baseline, trace
            plan = Plan.model_validate_json(output.arguments)
            adapted = _adapt(plan, message, state, selected_offer_id)
            trace["model_action"] = plan.action
            if not adapted:
                trace["model_status"] = "unverified_plan" if plan.action != "clarify" else "clarify"
                return baseline, trace
            tool, query, kwargs = adapted
            checked = run_tool(
                "read_source" if tool == "inspect_offer" else "search_catalog",
                {"query": query[:200]}, catalog,
            )
            trace["planner_mode"] = checked.get("mode", MODE)
            if checked.get("ok") is False:
                trace["model_status"] = "unverified_plan"
                return baseline, trace
            candidate = consult(catalog, query, state, **kwargs)
            trace["model_tool"] = tool
            if (tool == "discover" and candidate["offers"]
                    and not _primary_discovery_set(plan.target, candidate["offers"])):
                trace["model_status"] = "unconfirmed"
                return baseline, trace
            if candidate["status"] in {"results", "answered"} or (
                tool == "discover" and baseline["path"] != "B" and candidate["status"] == "clarify"
            ):
                trace.update(mode="local_model", model_status="ok", model_applied=True)
                return candidate, trace
            trace["model_status"] = "unconfirmed"
            return baseline, trace
        except ResponsesError as error:
            self.retry_after = monotonic() + self.COOLDOWN_SECONDS
            trace["model_status"] = error.kind
            return baseline, trace
        except httpx.TimeoutException:
            self.retry_after = monotonic() + self.COOLDOWN_SECONDS
            trace["model_status"] = "timeout"
            return baseline, trace
        except httpx.HTTPError:
            self.retry_after = monotonic() + self.COOLDOWN_SECONDS
            trace["model_status"] = "provider_or_schema_error"
            return baseline, trace
        except (ValueError, TypeError):
            trace["model_status"] = "provider_or_schema_error"
            return baseline, trace
        finally:
            trace["model_calls"] = gateway.attempts
            trace["model_ms"] = round(sum(x.elapsed_ms for x in gateway.trace), 3)
            self.capacity.release()


def local_planner():
    model = os.getenv("IK5_SOFTLINE_MODEL", "").strip()
    if not model:
        return None
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}", model) or "cloud" in model.casefold():
        raise ValueError("IK5_SOFTLINE_MODEL must name a local Ollama model")
    port = os.getenv("IK5_SOFTLINE_OLLAMA_PORT", "11434")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("IK5_SOFTLINE_OLLAMA_PORT must be a TCP port")
    digest = os.getenv("IK5_SOFTLINE_OLLAMA_DIGEST") or None
    if digest is not None and not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("IK5_SOFTLINE_OLLAMA_DIGEST must be a SHA-256 digest")
    timeout = float(os.getenv("IK5_SOFTLINE_MODEL_TIMEOUT", "45"))
    provider = OllamaStructured(model, f"http://127.0.0.1:{int(port)}", timeout)
    provider.profile = "local"

    def verify_model():
        nonlocal digest
        with httpx.Client(base_url=provider.base_url, timeout=min(timeout, 5), trust_env=False,
                          follow_redirects=False) as client:
            digest = installed_gguf(client, model, digest, capabilities={"completion"})
        return digest

    return LocalPlanner(provider, verify_model=verify_model)
