"""The approval page. Only the signed-in IT person can approve, and only the exact draft they saw."""
import asyncio
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from .desk import Desk
from .store import NotAllowed, Store

PAGE = Path(__file__).parent / "static" / "index.html"
APPROVER = "it-desk"


class NewTicket(BaseModel):
    sender: str = Field(max_length=200)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)


class Approval(BaseModel):
    seal: str = Field(max_length=64)
    ticked: list[str] = Field(default=[], max_length=50)  # the words of each change the approver ticked


class Switch(BaseModel):
    on: bool


def create_app(data: Path, password: str, run=None) -> FastAPI:
    desk = Desk()
    store = Store(data, desk)
    app = FastAPI(title="Ticket agent", docs_url=None, redoc_url=None, openapi_url=None)
    one_at_a_time, jobs = asyncio.Semaphore(1), set()

    # shortcut: one shared approver login, no lockout and no HTTPS. Use the company sign-in, with one login per person, before real use.
    def approver(login: Annotated[HTTPBasicCredentials, Depends(HTTPBasic())]) -> str:
        right = secrets.compare_digest(login.password.encode(), password.encode())
        if not (right and login.username == APPROVER):
            raise HTTPException(401, "Wrong name or password.", {"WWW-Authenticate": "Basic"})
        return login.username

    Approver = Annotated[str, Depends(approver)]

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # The browser resends the login by itself, so refuse requests started by another website.
        if request.method not in ("GET", "HEAD") and request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return JSONResponse({"detail": "Request came from another site."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(NotAllowed)
    async def not_allowed(_, error):
        return JSONResponse({"detail": str(error)}, 409)

    async def work(number: int) -> None:
        async with one_at_a_time:
            await store.work(number, run)

    @app.get("/")
    def page(who: Approver):
        return FileResponse(PAGE)

    @app.get("/api/tickets")
    def tickets(who: Approver):
        return {"tickets": store.all(), "stopped": store.stopped(), "people": sorted(desk.people)}

    @app.post("/api/tickets")
    async def add(who: Approver, body: NewTicket):
        # shortcut: the demo lets IT pick who is writing. In real use the sender comes from the employee's own sign-in.
        number = store.add(body.sender, body.subject, body.body)
        job = asyncio.create_task(work(number))
        jobs.add(job)
        job.add_done_callback(jobs.discard)
        return {"id": number}

    @app.get("/api/tickets/{number}/log")
    def history(who: Approver, number: int):
        return store.history(number)

    @app.post("/api/tickets/{number}/approve")
    def approve(who: Approver, number: int, body: Approval):
        return {"done": store.approve(number, body.seal, who, body.ticked)}

    @app.post("/api/tickets/{number}/finish")
    def finish(who: Approver, number: int):
        store.finish(number, who)
        return {"ok": True}

    @app.post("/api/tickets/{number}/reject")
    def reject(who: Approver, number: int):
        store.reject(number, who)
        return {"ok": True}

    @app.post("/api/stop")
    def stop(who: Approver, body: Switch):
        if body.on:
            store.stop_file.touch()
        else:
            store.stop_file.unlink(missing_ok=True)
        store.log(0, "stop switch", {"by": who, "on": body.on})
        return {"stopped": store.stopped()}

    return app
