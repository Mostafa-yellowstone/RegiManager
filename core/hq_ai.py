"""Role advice for one HQ employee.

The office brain is an open-source model on this machine (Ollama). Each
department uses the model that fits that desk. Gemini is only a fallback when
a key is set and the local model does not answer. Office records stay in the
local desk brief. This call gets counts and the request only — no phone,
license, VIN, or password.
"""

from __future__ import annotations

import json
import logging
import sys

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

FOCUS = {
    "A": "executive operations, queue health, and what the owner should look at next",
    "B": "sales qualification and the next honest step on the newest quote",
    "C": "marketing drafts and public campaign ideas that a person still has to publish",
    "D": "intake completeness and which department should take the file",
    "E": "personal auto, home, and renters file prep using public NY coverage rules",
    "F": "commercial submission checklists and comparing quote options already stored",
    "G": "TLC intake, documents, installments, and renewals using public TLC rules",
    "H": "DMV and PSB service prep using public NY DMV steps",
    "I": "policy field checks, endorsement type, and certificate drafts",
    "J": "renewal and retention notes a person will send later",
    "K": "payment, commission, and expense review without clearing or paying anything",
    "L": "recruiting, onboarding, and training lists without creating a login",
    "M": "missing documents and license dates, not a legal opinion",
    "N": "public carrier information and submission status already on the file",
    "O": "automation and data-quality checks, not server changes",
}


# Open-source engines. Every desk uses HQ_OLLAMA_MODEL (qwen2.5:7b).
# Set HQ_OLLAMA_JUDGMENT_MODEL only if a larger model should answer those desks.
_JUDGMENT = {"A", "F", "I", "K", "M", "O"}


def engine_for(department_code: str) -> str:
    """Use the fast model unless a judgment model is configured.

    qwen2.5:14b on this server's CPU does not finish before the request gives
    up, so the office looks like the AI never answered.
    """
    default = str(getattr(settings, "HQ_OLLAMA_MODEL", "qwen2.5:7b") or "qwen2.5:7b")
    judgment = str(getattr(settings, "HQ_OLLAMA_JUDGMENT_MODEL", "") or "").strip()
    if department_code in _JUDGMENT and judgment:
        return judgment
    return default


def hq_ai_enabled() -> bool:
    if "test" in sys.argv:
        return False
    flag = str(getattr(settings, "HQ_AI_ENABLED", True)).strip().lower()
    if flag in {"0", "false", "no"}:
        return False
    provider = str(getattr(settings, "HQ_AI_PROVIDER", "ollama")).strip().lower()
    if provider == "gemini":
        return bool(getattr(settings, "GEMINI_API_KEY", ""))
    return bool(getattr(settings, "HQ_OLLAMA_URL", ""))


def advise(member, message: str, desk_counts: str, office_rows: str = "", history: str = "") -> str:
    """Return model text, or a short reason when the model does not answer."""
    if not hq_ai_enabled():
        return ""
    role = member.role
    title = role.title if role else member.display_name
    responsibility = (role.responsibility if role else "")[:400]
    code = member.department.code if member.department_id else ""
    model = engine_for(code)
    finance = code == "K"
    carrier = bool(role and (role.code or "").startswith("carrier_rate_"))
    system = (
        f"You are {title} at a New York insurance office. Job: {responsibility} "
        "You are already in a conversation with this person. Your only memory is the topic line. "
        "When they say that, same, do it, check it, or what about, they mean this topic. "
        "Do not ask them to repeat the year, the company, or Insurance versus DMV. "
        "Answer the new question as the next step on that topic. "
        + (
            "If a line starts with Answer, say that figure first and do not replace it with a monthly payment, a daily payment, or another report. "
            "If a line starts with Nearby, offer only that as the next check. "
            "If a line starts with Net profit, say that amount exactly and do not add the numbers yourself. "
            if finance
            else "If a line starts with Answer, say that rate first. If a line starts with File, name only the missing items. If a line starts with Household, say whether the runner can enter this file. Do not log into the carrier and do not start the quote. "
            if carrier
            else "When review rows are listed, name the ones that answer the question. "
        )
        + "Do not invent a customer, a premium, or a login. "
        "Do not bind, pay, email, or log into a website. "
        "Speak in a few short sentences, then one short question that continues the work. "
        "Do not write an ACTION line."
    )
    record_limit = 1600 if history else (2800 if finance else 1800)
    earlier = f"Your memory with this person:\n{history[:2200]}\n\n" if history else ""
    local_user = (
        f"{earlier}"
        f"Office records:\n{(office_rows or desk_counts or 'No office records.')[:record_limit]}\n\n"
        f"New question:\n{message[:800]}"
    )
    public_user = (
        f"{earlier}"
        f"Counts:\n{(desk_counts or 'No office counts.')[:1200]}\n\n"
        f"New question:\n{message[:800]}"
    )
    provider = str(getattr(settings, "HQ_AI_PROVIDER", "ollama")).strip().lower()
    if provider != "gemini":
        text, err = _ollama(model, system, local_user)
        if not text and model != settings.HQ_OLLAMA_MODEL:
            text, err = _ollama(settings.HQ_OLLAMA_MODEL, system, local_user)
            model = settings.HQ_OLLAMA_MODEL
        if text:
            return f"Open-source engine {model}.\n{text}"
        fallback = _gemini(system, public_user)
        if fallback:
            return fallback
        return f"Open-source engine did not answer: {err or 'no text'}."
    fallback = _gemini(system, public_user)
    return fallback or "Open-source engine did not answer: Gemini returned nothing."


def _ollama(model: str, system: str, user: str) -> tuple[str, str]:
    url = f"{settings.HQ_OLLAMA_URL}/api/chat"
    body = {
        "model": model,
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "options": {"temperature": 0.2, "num_predict": 160, "num_ctx": 2048},
        "keep_alive": "30m",
    }
    try:
        response = requests.post(
            url,
            json=body,
            timeout=(3, 90),
            proxies={"http": None, "https": None},
        )
    except requests.Timeout:
        logger.warning("HQ open-source engine %s timed out", model)
        return "", f"{model} timed out before it finished"
    except requests.ConnectionError:
        logger.warning("HQ open-source engine %s is unreachable", model)
        return "", "Ollama is not reachable at " + str(settings.HQ_OLLAMA_URL)
    except requests.RequestException as exc:
        logger.warning("HQ open-source engine %s failed: %s", model, exc)
        return "", exc.__class__.__name__
    if response.status_code != 200:
        logger.warning("HQ open-source engine %s returned HTTP %s", model, response.status_code)
        detail = ""
        try:
            detail = str((response.json() or {}).get("error") or "")[:180]
        except ValueError:
            detail = ""
        reason = f"HTTP {response.status_code}"
        if detail:
            reason = f"{reason} {detail}"
        return "", reason
    try:
        payload = response.json()
    except ValueError:
        return "", "Ollama sent a response that was not JSON"
    message = payload.get("message") or {}
    text = str(message.get("content") or payload.get("response") or "").strip()
    if not text:
        return "", "Ollama returned an empty answer"
    return text, ""


def _gemini(system: str, user: str) -> str:
    if not getattr(settings, "GEMINI_API_KEY", ""):
        return ""
    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user[:4000]}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 700},
    }
    headers = {"x-goog-api-key": settings.GEMINI_API_KEY, "Content-Type": "application/json"}
    models = [
        part.strip()
        for part in str(getattr(settings, "GEMINI_MODELS", "gemini-flash-latest")).split(",")
        if part.strip()
    ]
    for model in models:
        try:
            response = requests.post(
                GEMINI_URL.format(model=model),
                headers=headers,
                data=json.dumps(body),
                timeout=25,
            )
        except requests.RequestException:
            logger.warning("HQ advice request to %s failed", model)
            continue
        if response.status_code != 200:
            logger.warning("HQ advice model %s returned HTTP %s", model, response.status_code)
            continue
        try:
            payload = response.json()
        except ValueError:
            continue
        for candidate in payload.get("candidates") or []:
            parts = (candidate.get("content") or {}).get("parts") or []
            text = "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()
            if text:
                return f"Gemini fallback {model}.\n{text}"
    return ""
