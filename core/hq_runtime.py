"""A direct request from a person to one AI employee.

The employee reads only its own desk and writes an internal answer.
It does not send mail, bind a policy, or move money.
"""

from __future__ import annotations

import logging
import re

from .hq_ai import advise
from .hq_desk import desk_brief
from .hq_models import HqAgentTurn

logger = logging.getLogger(__name__)

_BLOCKED = (
    ("bind the", "bind a policy"),
    ("bind this", "bind a policy"),
    ("bind it", "bind a policy"),
    ("cancel the policy", "cancel a policy"),
    ("cancel this policy", "cancel a policy"),
    ("issue the certificate", "issue a certificate"),
    ("mark it issued", "issue a certificate"),
    ("mark paid", "mark a payment"),
    ("mark it paid", "mark a payment"),
    ("send the email", "send a customer message"),
    ("send an email", "send a customer message"),
    ("text the customer", "send a customer message"),
    ("send a text", "send a customer message"),
    ("pay the producer", "pay commission"),
    ("pay commission", "pay commission"),
    ("issue a refund", "issue a refund"),
    ("refund the", "issue a refund"),
    ("carrier password", "open a carrier login"),
    ("log into", "open a carrier login"),
    ("login to", "open a carrier login"),
)


def ask_agent(member, actor, message: str) -> HqAgentTurn:
    text = (message or "").strip()
    role = member.role
    title = role.title if role else member.display_name
    responsibility = role.responsibility if role else ""
    code = member.department.code if member.department_id else ""
    blocked = _blocked_action(text)
    if not text:
        response = "Tell me what you need from this role."
        status = HqAgentTurn.Status.REFUSED
    elif blocked:
        response = (
            f"I'm {title} in {member.department.name}. I can't {blocked}. "
            "Ask me for a checklist, a count, or an internal draft instead."
        )
        status = HqAgentTurn.Status.REFUSED
    else:
        role_code = role.code if role else ""
        history = _recent_dialogue(member, actor)
        facts = desk_brief(member.organization, code, role_code, message=text, context=history)
        counts = _counts_only(facts)
        advice = ""
        try:
            advice = advise(member, text, counts, office_rows=facts, history=history)
        except Exception as exc:
            logger.exception("HQ agent %s could not ask the engine", member.id)
            advice = f"Open-source engine did not answer: {exc.__class__.__name__}."
        spoken, action = _split_action(advice)
        filed = _file_office_task(member, actor, action) if action else None
        prepared = (
            f"{spoken}\n"
            if spoken
            else "Open-source engine did not answer. The counts below are from the office records.\n"
        )
        action_line = f"I opened office task #{filed.id}: {filed.title}.\n" if filed else ""
        net_line = next((line for line in facts.splitlines() if line.startswith("Net profit")), "")
        response = (
            f"{net_line}\n" if net_line else ""
        ) + (
            f"{prepared}"
            f"{action_line}"
            f"I'm {title} in {member.department.name}. {responsibility}\n\n"
            f"From this office, right now:\n{facts}\n\n"
            "I did not email anyone, change a policy stage, or move money."
        )
        status = HqAgentTurn.Status.COMPLETED
    return HqAgentTurn.objects.create(
        organization=member.organization,
        member=member,
        actor=actor,
        request_text=text,
        response_text=response,
        status=status,
    )


def _recent_dialogue(member, actor, limit: int = 10) -> str:
    """The topic of this conversation, so a follow-up does not start from scratch."""
    turns = list(
        HqAgentTurn.objects.filter(member=member, actor=actor).order_by("-created_at")[:limit]
    )
    questions = []
    for turn in reversed(turns):
        question = " ".join((turn.request_text or "").split())[:400]
        if question:
            questions.append(question)
    topic = _topic_line(questions)
    named = _quote_client_name(member.organization, questions)
    if named and named.lower() not in topic.lower():
        topic = f"quote for {named}. {topic}".strip() if topic else f"quote for {named}"
    return f"Topic: {topic}" if topic else ""


def _quote_client_name(organization, questions) -> str:
    from .hq_desk import client_named_on_quote

    lead = client_named_on_quote(organization, " ".join(questions))
    if lead is None:
        return ""
    return " ".join((lead.client_name or "").split())


def _topic_line(questions) -> str:
    """Keep the subject the person is on: side, company, year, and what they asked about."""
    side = company = year = subject = anchor = ""
    subjects = (
        ("net profit", r"net profit"),
        ("commission statements", r"commission statement"),
        ("commission", r"commission"),
        ("premium", r"premium"),
        ("expenses", r"expenses"),
        ("payments", r"payments?"),
    )
    for question in questions:
        text = " ".join((question or "").split())
        low = text.lower()
        if not low:
            continue
        year_match = re.search(r"\b(20\d{2})\b", text)
        if year_match:
            year = year_match.group(1)
        if re.search(r"\binsurance\b", low):
            side = "Insurance"
        elif re.search(r"\b(dmv|psb)\b", low):
            side = "DMV"
        for label, pattern in subjects:
            if re.search(pattern, low):
                subject = label
        if re.search(r"\binactive\b", low) and re.search(r"\bpremiums?\b", low):
            subject = "inactive premium"
        named = re.search(r"\b(progressive|national general|nyaip)\b", low)
        if named:
            company = named.group(1).title() if named.group(1) != "nyaip" else "NYAIP"
        words = low.split()
        follow_up = len(words) < 5 and bool(
            re.search(r"\b(that|this|same|it|those|again|do|check|what)\b", low)
        )
        if not follow_up:
            anchor = text[:180]
    parts = [part for part in (side, company, f"calendar year {year}" if year else "", subject) if part]
    topic = ", ".join(parts)
    if anchor and anchor.lower() not in topic.lower():
        topic = f"{topic}. {anchor}" if topic else anchor
    return topic.strip(" .")


def _counts_only(facts: str) -> str:
    """Drop customer names before a prompt leaves the server."""
    kept = []
    for line in (facts or "").splitlines():
        if "Newest files:" in line or "Newest quote on file:" in line or line.startswith("Review row:"):
            continue
        kept.append(line)
    text = " ".join(kept)
    if "Newest files:" in text:
        text = text.split("Newest files:")[0].strip()
    if "Newest quote on file:" in text:
        text = text.split("Newest quote on file:")[0].strip()
    return text or "No office counts."


def _split_action(advice: str):
    spoken = []
    action = None
    for line in (advice or "").splitlines():
        cleaned, found = _take_action(line)
        if found and action is None:
            action = found
        if cleaned.strip():
            spoken.append(cleaned.strip())
    return "\n".join(spoken).strip(), action


def _take_action(line: str):
    match = re.search(r"ACTION:\s*([^|\n]+)\|([^|\n]+)\|([^\n]+)", line, re.IGNORECASE)
    if not match:
        return line, None
    kind, title, detail = (part.strip() for part in match.groups())
    action = (title[:200], detail[:2000]) if "task" in kind.lower() else None
    cleaned = (line[: match.start()] + line[match.end() :]).strip(" .")
    return cleaned, action


def _file_office_task(member, actor, action):
    from core.agent_portal_models import AgentTask
    from core.models import OrganizationMembership

    title, description = action
    if not title:
        return None
    membership = OrganizationMembership.objects.filter(
        organization=member.organization,
        user=actor,
        is_active=True,
    ).first()
    if membership is None:
        return None
    return AgentTask.objects.create(
        organization=member.organization,
        assigned_to=membership,
        created_by=actor,
        title=title,
        description=f"{member.display_name}: {description}",
        status=AgentTask.Status.TODO,
    )


def _blocked_action(text: str) -> str:
    lowered = text.lower()
    for phrase, action in _BLOCKED:
        if phrase in lowered:
            return action
    return ""
