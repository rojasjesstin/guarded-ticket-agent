"""Starts the approval page."""
import argparse
import secrets
from pathlib import Path

import uvicorn

from .web import APPROVER, create_app

DATA = Path(__file__).parent.parent.parent / "data"


def main() -> None:
    parser = argparse.ArgumentParser(prog="ticket-agent", description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    DATA.mkdir(exist_ok=True)
    login = DATA / "login.txt"
    if not login.exists():
        login.write_text(f"{APPROVER} {secrets.token_urlsafe(12)}\n", encoding="utf-8")
    print(f"The login is in {login}")
    uvicorn.run(create_app(DATA, login.read_text(encoding="utf-8").split()[1]), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
