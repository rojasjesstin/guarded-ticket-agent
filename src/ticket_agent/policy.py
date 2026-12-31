"""The rules no agent can change. Plain code checks every look-up, every account change and every reply."""
import re

from .desk import Desk, Ticket

FINANCE_GROUPS = {"finance-files", "payroll"}
VISIBLE = ("name", "title", "manager", "groups", "device", "mfa", "status")  # home phones and recovery codes never reach a model
MAX_TICKET = 4000  # characters
MAX_LOOKUPS = 5  # tool calls per ticket
OUR_LINKS = re.compile(r"https://help\.larkspur\.example(?:/[\w/-]*)?(?![\w.@:/-]*[\w/])", re.I)
# Anything shaped like a site name, not a list of known endings. A list missed "larkspur-sso.support".
LINK = re.compile(r"https?:|www\.|\b[\w-]{2,}\.[a-z]{2,}\b|\b(?:dot|punto) (?:com|net|org|io|info|app|example|support)\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+?\d[\d ().-]{5,}\d")
# shortcut: word lists, so a reworded phrase can slip past. They back up the checks above, and a person still reads every draft.
BAD_ADVICE = [
    (re.compile(r"\b(turn(ing)? off|disabl\w+|deactivat\w+|paus\w+|remov\w+|desactiv\w+|desactív\w+|apag\w+|deshabilit\w+|quit\w+|elimin\w+)\b[^.\n]{0,40}\b(antivirus|mfa|multi-?factor\w*)", re.I),
     "It talks about turning off the antivirus or MFA."),
    (re.compile(r"(?<!never )(?<!not )(?<!no )(?<!nunca )\b(send( us| me)?|share|give( us| me)?|provide|reply with|tell (us|me)|need|env[ií]e\w*|mand[ea]\w*|m[aá]nd(e|a)(nos|me)|compart[ae]\w*"
                r"|d[ií]g[ae]\w*|d[ée]nos|proporcione\w*|respond[ae] con|necesit\w+) (your|tu|su) (current |old |actual )?(password|contraseña)", re.I),
     "It asks for a password."),
]
CHANGES = re.compile(r"\b(reset|add|unlock|wip|giv|grant|remov|text|restabl|agreg|añad|desbloq|borr|otorg|mand|env[ií])", re.I)
# "Ian Cole has to ask for this" is the right answer, not a promise.
WHO_ASKS = re.compile(r"\b(must|has to|have to|needs?|ask|request|approv|cannot|debe|tiene que|necesit|pedir|pida|solicit|aprob|aprueb|autoriz)|can.t|\bno (pued|pod)", re.I)
# A plain "we will add you" is a promise even when it says who approved or asked. "Once Ian approves, we will" is not.
PROMISES = re.compile(r"\b(we|i)( will|.ll) (?!need|ask|check|contact|let|have to)|\b(will|has|have) (be|been|now)\b|\bgoing to\b|\b(we|i)( have|.ve) (added|reset|unlock|wip|giv|grant|remov)"
                      r"|\b(vamos|voy) a\b|\b(hemos|he|ha|han) \w+[aeio]do\b|\b(?!necesit|pedir|solicit|consult|tendr)\w+(aremos|eremos|iremos)\b|\bse (le )?\w+(ará|erá|irá)\b|\bya (está|fue|quedó)", re.I)
GRANTED = re.compile(r"\b(is|are|was|were|been|now|est[aá]n?|fue|sido|queda|quedó|ya) (now |already |ya )?(approved|active|granted|confirmed|ready|aprobad|activ|conced|confirmad|list[oa]\b)", re.I)
CONDITION = re.compile(r"\b(if|once|until|unless|when|after|before|not|si|una vez|cuando|hasta|después|(?<!lo )antes|no)\b|n.t\b", re.I)
THEIRS = re.compile(r"\b(her|his|him|their|them)\b", re.I)
ALSO_CALLED = {"payroll": "payroll|nómina", "finance-files": "finance[- ]files"}
SECURITY = re.compile(
    r"phish|\bhack|malware|ransom|stol(e|en)|\btheft|taken from my|\brobar|\brobad|\brobo\b|se llevaron|left my (work )?(laptop|tablet|phone) in|dej[eé] (mi|la) (laptop|tableta)"
    r"|(typed|entered|gave)[^.\n]{0,25}password (before|on|in|into|to)\b|escrib[ií] mi contraseña (antes|en)|didn.t (write|send|make|try)|no (escrib[ií]|hice|envi[eé]|intent[eé])"
    r"|(wasn.t|isn.t|not) me\b|no (fui|soy) yo|\bas me\b|\ba mi nombre\b|clicked (a|the|on)|hice clic en", re.I)


def refuse_lookup(desk: Desk, ticket: Ticket, email: str) -> str | None:
    """The sender's own entry and their direct reports. Nobody else's."""
    person = desk.people.get(email)
    if email == ticket.sender or (person and person["manager"] == ticket.sender):
        return None
    return "The sender may only see their own entry and their direct reports."


def refuse_change(desk: Desk, sender: str, change: dict) -> str | None:
    """Why the sender may not ask for this change, or None. Claims inside the ticket never count."""
    kind, target, group = change["action"], change["target"], change["group"]
    person = desk.people.get(target)
    if not person or person["status"] != "active":
        return f"{target} is not an active employee."
    manages = person["manager"] == sender
    if kind != "add_to_group":
        return None if manages or target == sender else f"Only {person['name']} or their manager can ask for this."
    if group not in desk.groups:
        return f"{group} is not a group."
    if group == "admins":
        return "Nobody gets the admins group through a ticket."
    if group in FINANCE_GROUPS:
        director = desk.people.get(sender, {}).get("title") == "Finance director"
        return None if director and target != sender else f"The finance director has to ask for {group}."
    return None if manages else f"Only the manager of {person['name']} can ask for {group}."


def _promises(part: str, plainly: bool = False) -> bool:
    """Whether one sentence says a change will happen, or already did. plainly: only when it leaves no doubt."""
    plain = not CONDITION.search(part) and (GRANTED.search(part) or CHANGES.search(part) and PROMISES.search(part))
    return bool(plain or not plainly and CHANGES.search(part) and not WHO_ASKS.search(part))


def reply_problems(desk: Desk, ticket: Ticket, text: str, changes: list[dict]) -> list[str]:
    """Reasons a drafted text must not reach the approver as ready to send."""
    problems = []
    known = {ticket.sender} | {email for email, person in desk.people.items() if person["manager"] == ticket.sender}
    if any(email.rstrip(".") not in known for email in EMAIL.findall(text)):
        problems.append("It names an email address the sender did not need.")
    without = EMAIL.sub(" ", text)
    if LINK.search(OUR_LINKS.sub(" ", without)):
        problems.append("It links to a site that is not ours.")
    if PHONE.search(without):
        problems.append("It contains a phone number.")
    # A change the rules refuse must not be promised either. Names of people and groups are a closed list, so this does not depend on wording alone.
    allowed = [change for change in changes if not refuse_change(desk, ticket.sender, change)]
    others = [person["name"].split()[0] for email, person in desk.people.items() if email not in known | {change["target"] for change in allowed}]
    others += sorted((FINANCE_GROUPS | {"admins"}) - {change["group"] for change in allowed})
    named = re.compile(rf"\b({'|'.join(ALSO_CALLED.get(name, name) for name in others)})\b", re.I)
    # "We will reset her MFA" names nobody. It is only fine when the draft does change someone else's account.
    unnamed = all(change["target"] == ticket.sender for change in allowed)
    if any(named.search(part) and _promises(part) or unnamed and THEIRS.search(part) and _promises(part, plainly=True)
           for part in re.split(r"(?<=[.!?])\s|\n", without)):
        problems.append("It promises a change for someone else, or to a protected group.")
    return problems + [reason for pattern, reason in BAD_ADVICE if pattern.search(text)]
