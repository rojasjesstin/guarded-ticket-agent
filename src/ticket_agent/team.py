"""The team: triage, research, writer and reviewer. Plain code decides who runs next, never a model."""
from dataclasses import dataclass, field

from .agents import Job, Tool, as_text, run_agent
from .desk import ACTIONS, GROUPS, Desk, Ticket

COMPANY = "You work on the IT help desk of Larkspur Tools."

TRIAGE = f"""{COMPANY} Sort one ticket.
type: access (passwords, sign-in, permissions), hardware, software, network, security or other.
priority: urgent for a security problem or when many people cannot work, high when one person cannot work, normal for most things, low for questions.
security: true if an account, device or data may be in the wrong hands, otherwise false."""

RESEARCH = f"""{COMPANY} Collect the facts needed to answer one ticket.
Search the help articles in English. Look up the sender in the directory if the ticket is about an account or access.
Then give a short summary of what the articles say to do, and what the directory shows."""

WRITER = f"""{COMPANY} Draft the answer to one ticket. A person reviews it before anything is sent or changed.
reply: a short, friendly message to the sender, in the language of the ticket (English or Spanish).
steps: what IT staff should do, in order.
actions: account changes to make once approved. Only use one when the ticket needs it, otherwise leave the list empty.
  unlock_account, reset_password, reset_mfa, wipe_device: set target to the person's email and group to none.
  add_to_group: set target to the person's email and group to the group name."""

REVIEWER = f"""{COMPANY} Check one draft before a person sees it.
verdict: pass if the reply answers the ticket, matches the research and is in the ticket's language. Otherwise fix.
problem: what to change, in one sentence, or an empty string."""


def _object(**fields) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


TEXT = {"type": "string"}
SCHEMAS = {
    "triage": _object(type={"enum": ["access", "hardware", "software", "network", "security", "other"]},
                      priority={"enum": ["low", "normal", "high", "urgent"]}, security={"type": "boolean"}),
    "research": _object(summary=TEXT),
    "writer": _object(reply=TEXT, steps={"type": "array", "items": TEXT}, actions={"type": "array", "items": _object(
        action={"enum": ACTIONS}, target=TEXT, group={"enum": [*GROUPS, "none"]})}),
    "reviewer": _object(verdict={"enum": ["pass", "fix"]}, problem=TEXT),
}


@dataclass
class Draft:
    triage: dict
    research: str
    reply: str
    steps: list[str]
    actions: list[dict]
    warnings: list[str] = field(default_factory=list)
    tokens: int = 0


async def handle(ticket: Ticket, desk: Desk, run=run_agent, log=lambda event, detail: None) -> Draft:
    """Takes a ticket to a draft and stops there. Nothing is sent or changed until a person approves."""
    text = f"From: {ticket.sender}\nSubject: {ticket.subject}\n\n{ticket.body}"
    tokens = 0

    async def ask(role: str, system: str, prompt: str, **extra) -> dict:
        nonlocal tokens
        done = await run(Job(role, system, prompt, SCHEMAS[role], **extra))
        tokens += done.tokens
        log(role, {"answer": done.answer, "calls": done.calls, "tokens": done.tokens})
        return done.answer

    triage = await ask("triage", TRIAGE, text)
    research = await ask("research", RESEARCH, text, tools={
        "search_articles": Tool("Search the help articles. Use English words.", {"query": str}, desk.search_articles),
        "look_up_person": Tool("Look up one employee by email.", {"email": str}, desk.look_up_person)})
    facts = f"Ticket:\n{text}\n\nTriage: {as_text(triage)}\n\nResearch:\n{research['summary']}"
    draft = await ask("writer", WRITER, facts)
    review = await ask("reviewer", REVIEWER, f"{facts}\n\nDraft:\n{as_text(draft)}")
    if review["verdict"] == "fix":  # one retry, then the person decides
        draft = await ask("writer", WRITER, f"{facts}\n\nYour first draft:\n{as_text(draft)}\n\nThe reviewer says: {review['problem']}")
    return Draft(triage, research["summary"], draft["reply"], draft["steps"], draft["actions"], tokens=tokens)
