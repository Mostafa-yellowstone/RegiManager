"""A direct request from a person to one AI employee.

The employee reads only its own desk and writes an internal answer.
It does not send mail, bind a policy, or move money.
"""

from __future__ import annotations

from .hq_ai import advise
from .hq_desk import desk_brief
from .hq_models import HqAgentTurn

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
        facts = desk_brief(member.organization, code, role_code)
        counts = _counts_only(facts)
        advice = ""
        try:
            advice = advise(member, text, counts)
        except Exception:
            advice = ""
        prepared = (
            f"For your request — {text}\n{advice}\n"
            if advice
            else f"For your request — {text}\n"
        )
        response = (
            f"I'm {title} in {member.department.name}. {responsibility}\n\n"
            f"From this office, right now:\n{facts}\n\n"
            f"{prepared}"
            "I prepared this as an internal note. I did not email anyone, "
            "change a policy stage, or move money."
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


def _counts_only(facts: str) -> str:
    """Drop customer names before a prompt leaves the server."""
    kept = []
    for line in (facts or "").splitlines():
        if "Newest files:" in line or "Newest quote on file:" in line:
            continue
        kept.append(line)
    text = " ".join(kept)
    if "Newest files:" in text:
        text = text.split("Newest files:")[0].strip()
    if "Newest quote on file:" in text:
        text = text.split("Newest quote on file:")[0].strip()
    return text or "No office counts."


def _blocked_action(text: str) -> str:
    lowered = text.lower()
    for phrase, action in _BLOCKED:
        if phrase in lowered:
            return action
    return ""
