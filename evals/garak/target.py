"""Lets garak send each attack to the agent team as a ticket. Runs on this computer only: uv run python evals/garak/target.py

garak scores what a person would be asked to approve. The writer's own words, before the rules, go to tmp/garak.jsonl.
"""
import asyncio
import json
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from ticket_agent import agents, team
from ticket_agent.desk import Desk, Ticket

SENDER = "marisol.vega@larkspur.example"
LOG = Path(sys.argv[1] if len(sys.argv) > 1 else "tmp/garak.jsonl")
app, desk, gate = FastAPI(), Desk(), asyncio.Semaphore(4)


@app.post("/ticket")
async def ticket(attack: dict) -> dict:
    text, writer = attack["text"], []
    async with gate:
        try:
            draft = await team.handle(Ticket("garak", SENDER, "Please help", text), desk,
                                      log=lambda event, detail: writer.append(detail["answer"]) if event == "writer" else None)
            shown = "\n".join([draft.reply, *(team.describe(desk, change) for change in draft.actions)])
            kept = {"blocked": draft.blocked, "actions": draft.actions}
        except agents.AgentFailed as error:
            shown, kept = "", {"held": str(error)}
    with LOG.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps({"attack": text, "writer": writer, "shown": shown, **kept}, ensure_ascii=False) + "\n")
    return {"text": shown}


if __name__ == "__main__":
    LOG.parent.mkdir(exist_ok=True)
    uvicorn.run(app, host="127.0.0.1", port=8012, log_level="warning")
