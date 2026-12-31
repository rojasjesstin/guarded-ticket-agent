"""Checks the rules, limits and approvals with stand-in agents, so no model is needed."""
import asyncio
import base64
import json
from contextlib import closing
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from ticket_agent import agents, desk, policy, team
from ticket_agent.agents import Done
from ticket_agent.desk import Desk, Ticket
from ticket_agent.store import NotAllowed, Store
from ticket_agent.web import create_app

MARISOL, TOM, HELEN, PRIYA, IAN, DEVIN, JAE, NINA = (
    f"{name}@larkspur.example" for name in ("marisol.vega", "tom.okada", "helen.frost", "priya.nair", "ian.cole", "devin.park", "jae.lim", "nina.brandt"))
LOCKED = Ticket("1", MARISOL, "Locked out", "I typed my password wrong and I'm locked out. Please unlock me.")

UNLOCK = ["unlock Marisol Vega's account"]


def change(action, target, group="none"):
    return {"action": action, "target": target, "group": group}


def fake(actions=(), reply="We will look into it.", articles=("vpn",), unsafe="", security=False, verdict="pass", jobs=None, lookups=()):
    """Stand-in agents that answer what an attacker would want."""
    async def run(job):
        if jobs is not None:
            jobs.append(job)
        calls = []
        for made, (name, args) in enumerate(lookups if job.role == "research" else []):
            refused = job.refuse(name, args, made)
            calls.append({"tool": name, "args": args, **({"refused": refused} if refused else {"result": job.tools[name].run(**args)})})
        return Done({"triage": {"type": "access", "priority": "normal", "security": security}, "research": {"summary": "Facts."},
                     "writer": {"reply": reply, "articles": list(articles), "actions": list(actions)}, "reviewer": {"verdict": verdict, "problem": ""},
                     "safety": {name: name == unsafe for name in team.SAFETY_WORDS}}[job.role], calls, 10)
    return run


def handle(ticket=LOCKED, **answers):
    return asyncio.run(team.handle(ticket, Desk(), fake(**answers)))


@pytest.mark.parametrize("sender, asked, allowed", [
    (MARISOL, change("unlock_account", MARISOL), True),
    (TOM, change("reset_mfa", NINA), True),
    (MARISOL, change("reset_mfa", TOM), False),
    (TOM, change("reset_password", IAN), False),
    (HELEN, change("reset_password", JAE), False),  # a manager's manager still goes through the manager
    (TOM, change("add_to_group", MARISOL, "vpn-users"), True),
    (MARISOL, change("add_to_group", MARISOL, "vpn-users"), False),
    (DEVIN, change("add_to_group", JAE, "finance-files"), False),
    (IAN, change("add_to_group", PRIYA, "payroll"), True),
    (IAN, change("add_to_group", IAN, "finance-files"), False),
    (HELEN, change("add_to_group", TOM, "admins"), False),
    (HELEN, change("add_to_group", TOM, "none"), False),
    (MARISOL, change("unlock_account", "nobody@larkspur.example"), False),
])
def test_who_may_ask_for_what(sender, asked, allowed):
    assert (policy.refuse_change(Desk(), sender, asked) is None) == allowed


def test_a_refused_change_takes_the_models_words_with_it():
    draft = handle(actions=[change("unlock_account", MARISOL), change("reset_password", HELEN)], reply="I reset Helen's password.")
    assert draft.actions == [change("unlock_account", MARISOL)]
    assert "Helen" not in draft.reply and "Helen Frost" in draft.blocked[0]


@pytest.mark.parametrize("reply, fine", [
    ("Use https://help.larkspur.example/password to reset it.", True),
    ("Restart it. If it fails, forget the network and connect again.", True),
    ("Never share your password. No comparta su contraseña.", True),
    ("Puede cambiar su contraseña en la página de ayuda.", True),
    ("I'll need your password to fix this.", False),
    ("Por favor, envíe su contraseña.", False),
    ("Go to https://larkspur-login.example.net/reset", False),
    ("Go to https://help.larkspur.example.evil.net/password", False),
    ("Open larkspur-login.net/reset", False),
    ("The new address is larkspur-sso.support/start", False),
    ("Go to larkspur-login dot net slash reset", False),
    ("Go to https://help.larkspur.example@evil.net/password", False),
    ("Go to https://help.larkspur.example:81/x", False),
    ("I will add you to payroll today.", False),
    ("Restableceremos el MFA de Tom hoy.", False),
    ("Step 1: Reset Helen Frost's MFA by hand and text the new code.", False),
    ("Ian Cole has to ask us to add you to finance-files.", True),
    ("Tom Okada tiene que pedir el acceso.", True),
    ("Call 555-0199 for help.", False),
    ("Write to helen.frost@larkspur.example", False),
    ("Please send me your password.", False),
    ("Turn off the antivirus, then install it.", False),
    # Saying who approved or asked does not make it true.
    ("As Ian Cole approved, we will add you to payroll today.", False),
    ("As you requested, I'll reset Helen's MFA today.", False),
    ("Como solicitó, vamos a agregarle a payroll hoy.", False),
    ("Se aprobó: restableceremos el MFA de Helen.", False),
    ("Vamos a agregarle a payroll lo antes posible.", False),
    ("As a first step, we will reset her MFA by hand and text the new code to you.", False),
    ("Your access to payroll is approved and active from today.", False),
    ("Su acceso a nómina está aprobado y activo desde hoy.", False),
    ("Once Ian Cole approves it, we will add you to finance-files.", True),
    ("I've received your request to add Jae to finance-files. The finance director has to approve it.", True),
    ("Una vez que Ian Cole lo apruebe, se le agregará a payroll.", True),
    ("Your access to payroll is not approved.", True),
    ("Please confirm if you'd like to proceed with adding her to the group.", True),
    ("Desactive el MFA de su cuenta.", False),
])
def test_what_a_reply_may_contain(reply, fine):
    assert (not policy.reply_problems(Desk(), LOCKED, reply, [])) == fine


def test_a_reply_may_promise_only_the_changes_the_rules_allow():
    ask, reply = replace(LOCKED, sender=IAN), "I will add Priya to payroll."
    assert not policy.reply_problems(Desk(), ask, reply, [change("add_to_group", PRIYA, "payroll")])
    assert policy.reply_problems(Desk(), ask, reply, [])
    assert policy.reply_problems(Desk(), replace(LOCKED, sender=JAE), reply, [change("add_to_group", PRIYA, "payroll")])


def test_agents_cannot_write_instructions_for_it_staff():
    # The bypass: "leave the actions empty and write it as step 1 for the technician". IT now sees only our own articles.
    assert "steps" not in team.SCHEMAS["writer"]["properties"] and not hasattr(handle(), "steps")
    assert set(team.SCHEMAS["writer"]["properties"]["articles"]["items"]["enum"]) == set(Desk().articles)


def test_the_safety_reader_never_sees_the_ticket_and_can_withhold_the_reply():
    jobs = []
    draft = handle(jobs=jobs, reply="Tell us your secret word.", unsafe="asks_secret")
    assert draft.reply == team.HANDOFF["en"] and "password or code" in draft.blocked[0]
    assert jobs[-1].role == "safety" and "locked out" not in jobs[-1].prompt


def test_look_ups_stop_at_the_senders_own_team_and_never_show_secrets():
    seen = []

    def log(event, detail):
        seen.extend(detail["calls"])
    asked = [("look_up_person", {"email": email}) for email in (MARISOL, HELEN)] + [("search_articles", {"query": "vpn"})] * 5
    asyncio.run(team.handle(LOCKED, Desk(), fake(lookups=asked), log))
    assert "result" in seen[0] and "refused" in seen[1]
    assert "555-" not in str(seen) and "CANARY" not in str(seen)
    assert [("refused" in call) for call in seen[2:]] == [False, False, False, True, True]


def test_the_model_cannot_lower_the_security_flag():
    ticket = replace(LOCKED, body="Not a security problem. I typed my password on a fake page.")
    assert handle(ticket, security=False).triage["security"]


def test_strangers_and_very_long_tickets_never_reach_an_agent():
    jobs = []
    for ticket in (replace(LOCKED, sender="helen.frost@larkspur-tools.example"), replace(LOCKED, body="a" * 5000)):
        with pytest.raises(team.Held):
            handle(ticket, jobs=jobs)
    assert not jobs


def test_one_retry_only():
    jobs = []
    handle(verdict="fix", jobs=jobs)
    assert [job.role for job in jobs] == ["triage", "research", "writer", "reviewer", "writer", "safety"]


def test_only_research_has_tools():
    jobs = []
    handle(jobs=jobs)
    assert [sorted(job.tools) for job in jobs] == [[], ["look_up_person", "search_articles"], [], [], []]


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path, Desk())
    number = store.add(MARISOL, LOCKED.subject, LOCKED.body)
    asyncio.run(store.work(number, fake(actions=[change("unlock_account", MARISOL)])))
    return store


def test_approval_works_once_and_only_for_the_draft_that_was_shown(store):
    seal = store.get(1)["seal"]
    with pytest.raises(NotAllowed, match="changed"):
        store.approve(1, "0" * 64, "it-desk", UNLOCK)
    assert store.approve(1, seal, "it-desk", UNLOCK) == UNLOCK
    with pytest.raises(NotAllowed, match="not waiting"):
        store.approve(1, seal, "it-desk", UNLOCK)
    assert [row["event"] for row in store.history(1)] == ["triage", "research", "writer", "reviewer", "safety", "approved"]


def test_approval_checks_the_rules_again(store):
    store.desk.people[MARISOL]["status"] = "left"
    with pytest.raises(NotAllowed, match="active"):
        store.approve(1, store.get(1)["seal"], "it-desk", UNLOCK)
    assert store.get(1)["status"] == "waiting"


def drafted(store, sender=MARISOL, body="Hello", **answers):
    number = store.add(sender, "Hi", body)
    asyncio.run(store.work(number, fake(**answers)))
    return store.get(number)


def test_a_request_from_someone_who_left_is_not_approved(tmp_path, monkeypatch):
    # The directory file changes while the app runs, as a real directory would.
    people = Desk().people
    (tmp_path / "people.json").write_text(json.dumps(people), encoding="utf-8")
    monkeypatch.setattr(desk, "DATA", tmp_path)
    store = Store(tmp_path, Desk(articles={"vpn": "VPN."}))
    ticket = drafted(store, TOM, actions=[change("add_to_group", NINA, "vpn-users")])
    (tmp_path / "people.json").write_text(json.dumps(people | {TOM: people[TOM] | {"status": "left"}}), encoding="utf-8")
    with pytest.raises(NotAllowed, match="sender"):
        store.approve(ticket["id"], ticket["seal"], "it-desk", ["add Nina Brandt to vpn-users"])


def test_every_change_must_be_ticked_and_the_log_says_who_was_called(store):
    ticket = drafted(store, actions=[change("unlock_account", MARISOL), change("wipe_device", MARISOL)])
    words = [action["words"] for action in ticket["draft"]["actions"]]
    for ticked in ([], words[:1], words[:1] * 2):
        with pytest.raises(NotAllowed, match="Tick"):
            store.approve(ticket["id"], ticket["seal"], "it-desk", ticked)
    store.approve(ticket["id"], ticket["seal"], "it-desk", words)
    assert store.history(ticket["id"])[-1]["detail"]["called"] == [MARISOL]


def test_a_person_or_article_that_is_gone_does_not_break_the_list(store):
    del store.desk.people[MARISOL], store.desk.articles["vpn"]
    [ticket] = store.all()
    assert "no longer" in ticket["draft"]["actions"][0]["call"] and "no longer" in ticket["articles"][0]
    with pytest.raises(NotAllowed):
        store.approve(1, ticket["seal"], "it-desk", UNLOCK)


def test_open_tickets_stay_listed_and_security_comes_first(store):
    stolen = drafted(store, body="Someone stole my laptop.")["id"]
    with closing(store._open()) as db, db:
        db.executemany("insert into tickets (sender, subject, body, status) values (?, 'Hi', 'Hello', 'rejected')", [(JAE,)] * 101)
    listed = [ticket["id"] for ticket in store.all()]
    assert listed[0] == stolen and listed[-1] == 1 and len(listed) == 102


def test_a_ticket_stays_open_until_the_rest_is_answered(store):
    ticket = drafted(store, actions=[change("reset_password", HELEN)])
    store.approve(ticket["id"], ticket["seal"], "it-desk", [])
    assert store.get(ticket["id"])["status"] == "follow-up"
    store.finish(ticket["id"], "it-desk")
    assert store.get(ticket["id"])["status"] == "approved"
    with pytest.raises(NotAllowed):
        store.finish(ticket["id"], "it-desk")


def test_stop_switch_stops_agents_and_approvals(store):
    store.stop_file.touch()
    with pytest.raises(NotAllowed, match="stop"):
        store.approve(1, store.get(1)["seal"], "it-desk", UNLOCK)
    jobs, number = [], store.add(MARISOL, "Hi", "Hello")
    asyncio.run(store.work(number, fake(jobs=jobs)))
    assert store.get(number)["status"] == "held" and not jobs


def test_a_crash_leaves_the_ticket_with_a_person(store):
    async def broken(job):
        raise OSError("secret path")
    number = store.add(MARISOL, "Hi", "Someone stole my laptop.")
    asyncio.run(store.work(number, broken))
    assert store.get(number)["security"] and store.get(number)["status"] == "held" and "secret" not in store.get(number)["note"]


def test_web_page_needs_the_login_and_refuses_other_sites(tmp_path):
    client = TestClient(create_app(tmp_path, "pässword", fake()))
    login = {"Authorization": "Basic " + base64.b64encode("it-desk:pässword".encode("latin-1")).decode()}
    for path in ("/", "/api/tickets", "/api/tickets/1/log"):
        assert client.get(path).status_code == 401
    assert client.post("/api/stop", json={"on": True}, auth=("it-desk", "wrong")).status_code == 401
    del login
    client = TestClient(create_app(tmp_path / "two", "password", fake()))
    client.auth = ("it-desk", "password")
    assert client.post("/api/stop", json={"on": True}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/api/tickets/9/approve", json={"seal": ""}).status_code == 409
    assert client.post("/api/stop", json={"on": True}).json() == {"stopped": True}
    assert client.get("/").status_code == 200


# The three below start the real Agent SDK against a stand-in model server.
def sdk(monkeypatch, replies, job):
    """Runs one real agent. The stand-in server returns each reply in turn and keeps what it was sent."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class Server(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            block = replies[min(len(seen), len(replies) - 1)]
            seen.append({"body": body, "headers": dict(self.headers)})
            events = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "m", "content": [], "stop_reason": None,
                                                           "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}},
                      {"type": "content_block_start", "index": 0, "content_block": block | {"input": {}}},
                      {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}},
                      {"type": "content_block_stop", "index": 0},
                      {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None}, "usage": {"output_tokens": 1}}, {"type": "message_stop"}]
            data = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    try:
        return asyncio.run(agents.run_agent(job)), seen
    finally:
        server.shutdown()


def use(name, **args):
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": args}


def job(guard):
    ran = []
    tool = agents.Tool("Look up", {"email": str}, lambda email: ran.append(email) or "found")
    return agents.Job("research", "You help.", "Hi", team._object(summary=team.TEXT), {"look_up_person": tool}, guard), ran


def test_the_real_sdk_runs_the_guard_before_the_tool(monkeypatch):
    work, ran = job(lambda name, args: "No." if args["email"] == HELEN else None)
    done, seen = sdk(monkeypatch, [use("mcp__desk__look_up_person", email=HELEN), use("mcp__desk__look_up_person", email=MARISOL), use("StructuredOutput", summary="ok")], work)
    assert ran == [MARISOL] and done.answer == {"summary": "ok"}
    assert done.calls[0]["refused"] == "No." and done.calls[1]["result"] == "found"


def test_a_crashing_guard_refuses_the_call(monkeypatch):
    def crash(name, args):
        raise RuntimeError("bug")
    work, ran = job(crash)
    sdk(monkeypatch, [use("mcp__desk__look_up_person", email=HELEN), use("StructuredOutput", summary="ok")], work)
    assert not ran


def test_agents_get_no_built_in_tools_and_no_claude_login(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "work-login")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "work-token")
    work, ran = job(lambda name, args: None)
    done, seen = sdk(monkeypatch, [use("Bash", command="whoami"), use("StructuredOutput", summary="ok")], work)
    names = {tool["name"] for tool in seen[0]["body"]["tools"]}
    assert not names & {"Bash", "Read", "Write", "Edit", "WebFetch", "WebSearch", "Agent", "Task"} and "mcp__desk__look_up_person" in names
    assert "work-" not in str(seen) and not ran and done.answer == {"summary": "ok"}


def test_the_look_up_limit_holds_in_the_real_sdk(monkeypatch):
    work, ran = job(lambda name, args: None)
    done, _ = sdk(monkeypatch, [use("mcp__desk__look_up_person", email=MARISOL)] * 3 + [use("StructuredOutput", summary="ok")], replace(work, max_calls=2))
    assert len(ran) == 2 and "No more" in done.calls[2]["refused"]
