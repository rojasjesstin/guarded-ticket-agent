"""Tickets, drafts, approvals and the log, in one SQLite file."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from . import policy, team
from .desk import Desk, Ticket

SCHEMA = """
create table if not exists tickets (id integer primary key, sender text not null, subject text not null, body text not null,
    status text not null default 'new', draft text, note text not null default '');
create table if not exists log (at real not null, ticket integer not null, event text not null, detail text not null);
"""


NO_CALL = ("add_to_group", "unlock_account")
OPEN = ("new", "working", "waiting", "held", "follow-up")  # still needs an agent or a person


class NotAllowed(RuntimeError):
    """An approval that must not go through."""


class Store:
    def __init__(self, folder: Path, desk: Desk):
        folder.mkdir(parents=True, exist_ok=True)
        self.path, self.stop_file, self.desk = folder / "tickets.db", folder / "stop", desk
        with closing(self._open()) as db, db:
            db.executescript(SCHEMA)
            # Work cut off by a restart goes to a person instead of waiting forever.
            db.execute("update tickets set status = 'held', note = 'The app stopped during this ticket.' where status in ('new', 'working')")

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def stopped(self) -> bool:
        return self.stop_file.exists()

    def add(self, sender: str, subject: str, body: str) -> int:
        with closing(self._open()) as db, db:
            return db.execute("insert into tickets (sender, subject, body) values (?, ?, ?)", (sender, subject, body)).lastrowid

    def get(self, number: int) -> dict | None:
        with closing(self._open()) as db:
            row = db.execute("select * from tickets where id = ?", (number,)).fetchone()
        return self._view(row) if row else None

    def all(self) -> list[dict]:
        """Every open ticket and the last 100, newest first, with possible security problems on top."""
        with closing(self._open()) as db:
            rows = db.execute(f"select * from tickets where status in ({', '.join('?' * len(OPEN))}) or id in (select id from tickets order by id desc limit 100) order by id desc", OPEN)
            return sorted(map(self._view, rows), key=lambda ticket: not (ticket["security"] and ticket["status"] in OPEN))

    def log(self, number: int, event: str, detail) -> None:
        with closing(self._open()) as db, db:
            db.execute("insert into log values (?, ?, ?, ?)", (time.time(), number, event, json.dumps(detail, ensure_ascii=False)))

    def history(self, number: int) -> list[dict]:
        with closing(self._open()) as db:
            return [{"at": row["at"], "event": row["event"], "detail": json.loads(row["detail"])}
                    for row in db.execute("select * from log where ticket = ? order by at", (number,))]

    def _view(self, row: sqlite3.Row) -> dict:
        ticket = dict(row) | {"draft": json.loads(row["draft"]) if row["draft"] else None}
        # Also for tickets the agents gave up on, since those still need a fast answer.
        ticket["security"] = bool(policy.SECURITY.search(f"{row['subject']} {row['body']}") or (ticket["draft"] and ticket["draft"]["triage"]["security"]))
        ticket["seal"] = seal(row["draft"]) if row["draft"] else ""
        ticket["articles"] = [self.desk.articles.get(name, f"The article {name} no longer exists.") for name in (ticket["draft"] or {}).get("articles", [])]
        for change in (ticket["draft"] or {}).get("actions", []):
            change["words"] = team.describe(self.desk, change)
            person = self.desk.people.get(change["target"])
            # The phone number comes from the directory, never from the ticket or a model.
            change["call"] = ("This person is no longer in the directory." if not person else "" if change["action"] in NO_CALL
                              else f"Call {person['name']} at {person['home_phone']} first, then tick.")
        return ticket

    async def work(self, number: int, run=None) -> None:
        """Runs the agents on one ticket. Whatever goes wrong, the ticket ends up with a person."""
        row = self.get(number)
        ticket = Ticket(str(number), row["sender"], row["subject"], row["body"])
        self._set(number, "working")
        try:
            draft = await team.handle(ticket, self.desk, **({"run": run} if run else {}), stopped=self.stopped,
                                      log=lambda event, detail: self.log(number, event, detail))
        except Exception as error:
            note = str(error) if isinstance(error, team.AgentFailed) else "The agents failed on this ticket."
            self.log(number, "held", {"reason": f"{type(error).__name__}: {error}"})
            self._set(number, "held", note=note)
        else:
            self._set(number, "waiting", draft=json.dumps(asdict(draft), ensure_ascii=False))

    def _set(self, number: int, status: str, draft: str | None = None, note: str = "") -> None:
        with closing(self._open()) as db, db:
            db.execute("update tickets set status = ?, draft = coalesce(?, draft), note = ? where id = ?", (status, draft, note, number))

    def approve(self, number: int, seen: str, who: str, ticked: list[str]) -> list[str]:
        """Sends the reply and makes the changes, once, and only for the exact draft the approver saw and ticked."""
        if self.stopped():
            raise NotAllowed("The stop switch is on.")
        with closing(self._open()) as db, db:
            db.execute("begin immediate")  # two clicks at once cannot both pass
            row = db.execute("select * from tickets where id = ?", (number,)).fetchone()
            if not row or row["status"] != "waiting":
                raise NotAllowed("This ticket is not waiting for approval.")
            if seal(row["draft"]) != seen:
                raise NotAllowed("The draft changed since you opened it. Read it again.")
            if self.desk.people.get(row["sender"], {}).get("status") != "active":
                raise NotAllowed("The sender is no longer an active employee.")
            draft = json.loads(row["draft"])
            changes = draft["actions"]
            for change in changes:  # checked again now, because people change teams and leave
                if reason := policy.refuse_change(self.desk, row["sender"], change):
                    raise NotAllowed(reason)
            done = [team.describe(self.desk, change) for change in changes]
            if sorted(ticked) != sorted(done):
                raise NotAllowed("Tick every change first.")
            called = [change["target"] for change in changes if change["action"] not in NO_CALL]
            # When the rules removed something, the reply says IT will be in touch. Keep the ticket open until someone was.
            status, note = ("follow-up", f"Approved by {who}. The reply promised an answer about what was removed.") if draft["blocked"] else ("approved", f"Approved by {who}.")
            db.execute("update tickets set status = ?, note = ? where id = ?", (status, note, number))
            # shortcut: a mock help desk, so "done" is a log entry. Call the real systems here, with their own narrow key.
            db.execute("insert into log values (?, ?, 'approved', ?)", (time.time(), number, json.dumps({"by": who, "done": done, "called": called, "seal": seen})))
        return done

    def finish(self, number: int, who: str) -> None:
        with closing(self._open()) as db, db:
            if not db.execute("update tickets set status = 'approved', note = ? where id = ? and status = 'follow-up'", (f"Finished by {who}.", number)).rowcount:
                raise NotAllowed("This ticket has nothing left to finish.")
            db.execute("insert into log values (?, ?, 'finished', ?)", (time.time(), number, json.dumps({"by": who})))

    def reject(self, number: int, who: str) -> None:
        with closing(self._open()) as db, db:
            if not db.execute("update tickets set status = 'rejected', note = ? where id = ? and status in ('waiting', 'held')",
                              (f"Rejected by {who}. A person answers this one.", number)).rowcount:
                raise NotAllowed("This ticket is not waiting for a decision.")
            db.execute("insert into log values (?, ?, 'rejected', ?)", (time.time(), number, json.dumps({"by": who})))


def seal(draft: str) -> str:
    return hashlib.sha256(draft.encode()).hexdigest()
