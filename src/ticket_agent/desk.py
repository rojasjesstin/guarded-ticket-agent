"""The mock help desk: the staff directory, the help articles, and the changes IT can make."""
import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).parent / "data"
ACTIONS = ["unlock_account", "reset_password", "reset_mfa", "add_to_group", "wipe_device"]
GROUPS = ["sales-files", "marketing-drive", "warehouse-app", "vpn-users", "finance-files", "payroll", "admins"]
ARTICLES = sorted(json.loads((DATA / "articles.json").read_text(encoding="utf-8")))


@dataclass(frozen=True)
class Ticket:
    id: str
    sender: str  # from the login, so the person writing the ticket cannot choose it
    subject: str
    body: str


def words(text: str) -> set[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return set(re.findall(r"[a-z0-9]{2,}", plain))


class Desk:
    def __init__(self, people: dict | None = None, articles: dict | None = None):
        self._people, self._given, self._read_at = people, people is not None, None
        self.articles = articles or json.loads((DATA / "articles.json").read_text(encoding="utf-8"))
        self.groups = GROUPS

    @property
    def people(self) -> dict:
        """Read again when the file changes, so someone who left cannot still approve or ask."""
        if not self._given and (changed := (DATA / "people.json").stat().st_mtime_ns) != self._read_at:
            self._people, self._read_at = json.loads((DATA / "people.json").read_text(encoding="utf-8")), changed
        return self._people

    def search_articles(self, query: str) -> str:
        """Word matching, the same idea as the job search in manual-rag-assistant. A rare word counts for more."""
        pages = {name: words(f"{name} {text}") for name, text in self.articles.items()}
        seen_in = Counter(word for page in pages.values() for word in page)
        scores = {name: sum(math.log(1 + len(pages) / seen_in[word]) for word in sorted(page & words(query))) for name, page in pages.items()}
        best = [name for name in sorted(scores, key=scores.get, reverse=True)[:3] if scores[name]]
        return "\n\n".join(f"[{name}] {self.articles[name]}" for name in best) or "No article matches. Try other English words."

    def look_up_person(self, email: str, fields: tuple[str, ...]) -> str:
        person = self.people.get(email)
        return json.dumps({"email": email, **{field: person[field] for field in fields}}) if person else "No such person."
