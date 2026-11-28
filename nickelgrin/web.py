"""HTTP face of the agent. Runs as a Sprite service on port 8080.

Any request wakes the Sprite; if the market data is stale the goblin catches up
in the background. An hourly ping to /tick (GitHub Actions) keeps him on schedule."""
from __future__ import annotations

import hmac
import logging
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import sprite
from .agent import Agent
from .analysis import crafting_margins, find_signals
from .config import Config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
cfg = Config()
agent = Agent(cfg)
app = FastAPI(title="Uncle Nickelgrin")
STATIC = Path(__file__).parent / "static"


def _background_tick(force: bool = False) -> None:
    threading.Thread(target=agent.tick, kwargs={"force": force}, daemon=True).start()


@app.on_event("startup")
def catch_up() -> None:
    if agent.mode != "unconfigured" and agent.is_stale():
        _background_tick()


@app.middleware("http")
async def wake_catch_up(request: Request, call_next):
    if agent.mode != "unconfigured" and agent.is_stale() and request.url.path != "/tick":
        _background_tick()
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
def healthz():
    return {"ok": True, "mode": agent.mode}


@app.post("/tick")
def tick(request: Request, key: str = "", force: bool = False):
    supplied = request.headers.get("x-tick-key", key)
    if not cfg.tick_key or not hmac.compare_digest(supplied, cfg.tick_key):
        raise HTTPException(401, "bad tick key")
    _background_tick(force=force)
    return JSONResponse({"status": "started", "mode": agent.mode}, status_code=202)


@app.get("/api/state")
def state():
    s = agent.store
    signals = find_signals(s, cfg.min_quantity, cfg.watchlist)
    agent._name_signals(signals)
    crafts = crafting_margins(s)
    cnames = s.names([c.item_id for c in crafts[:12]])
    positions = s.positions()
    pnames = s.names([p["item_id"] for p in positions] + [r["item_id"] for r in s.ledger(25)])
    prices = s.current_prices()

    def sig(x):
        d = x.dict()
        d["history"] = [p for _, p in s.history(x.item_id, days=7)]
        return d

    connectors = sprite.discover_connectors()
    return {
        "mode": agent.mode,
        "now": int(time.time()),
        "last_fetch": s.get("last_fetch"),
        "last_error": s.get("last_error"),
        "snapshots": s.snapshot_count(),
        "on_sprite": sprite.on_sprite(),
        "connectors": sorted(connectors),
        "llm": agent.llm.available,
        "slack": agent.slack.available,
        "character": f"{cfg.character.title()}-{cfg.realm_slug}" if cfg.character else None,
        "dips": [sig(x) for x in signals if x.kind == "dip"][:12],
        "spikes": [sig(x) for x in signals if x.kind == "spike"][:8],
        "crafts": [dict(c.dict(), item_name=cnames.get(c.item_id, f"Item #{c.item_id}")) for c in crafts[:12]],
        "positions": [
            {"item_id": p["item_id"], "name": pnames.get(p["item_id"], f"Item #{p['item_id']}"),
             "qty": p["qty"], "cost": p["cost"], "opened": p["opened"],
             "value": int(prices[p["item_id"]]["market_price"] * p["qty"] * 0.95) if p["item_id"] in prices else p["cost"]}
            for p in positions
        ],
        "ledger": [dict(r) | {"name": pnames.get(r["item_id"], f"Item #{r['item_id']}")} for r in s.ledger(25)],
        "cash": s.get("cash", 0),
        "start": cfg.starting_gold * 10_000,
        "equity": s.equity_curve(),
        "rants": [dict(m) for m in s.messages(limit=6, roles=("rant",))][::-1],
        "chat": [dict(m) for m in s.messages(limit=12, roles=("user", "uncle"))],
    }


class Ask(BaseModel):
    question: str


@app.post("/api/ask")
def ask(body: Ask):
    q = body.question.strip()
    if not q:
        raise HTTPException(400, "ask something, kiddo")
    return {"answer": agent.ask(q)}
