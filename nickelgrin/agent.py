"""The hourly loop: wake, fetch the market, remember it, trade on paper, nag the user."""
from __future__ import annotations

import logging
import threading
import time
from email.utils import parsedate_to_datetime

from . import demo, sprite
from .analysis import AH_CUT, Craft, Signal, crafting_margins, find_signals, gold
from .blizzard import Blizzard
from .config import Config
from .llm import LLM, PERSONA
from .slack import Slack
from .store import Store

log = logging.getLogger("nickelgrin.agent")

MAX_POSITIONS = 8
NEW_PER_TICK = 3
POSITION_BUDGET = 0.05   # of cash per new position
MAX_SHARE = 0.03         # never buy more than 3% of what's listed
SLIPPAGE = 1.04          # buying a stack eats through the cheapest listings
MAX_HOLD_S = 72 * 3600
TAKE_PROFIT = 0.97       # sell once price recovers to 97% of baseline


class Agent:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = Store(cfg.db_path)
        if not cfg.demo and not cfg.bnet_oauth_gateway and sprite.on_sprite():
            cfg.bnet_oauth_gateway = sprite.find_gateway("battle", "bnet", "blizzard")
        self.bnet = None if cfg.demo or not cfg.has_blizzard else Blizzard(cfg)
        self.llm = LLM(cfg)
        self.slack = Slack(cfg)
        self.lock = threading.Lock()
        if self.store.get("cash") is None:
            self.store.set("cash", cfg.starting_gold * 10_000)
        if cfg.demo and self.store.snapshot_count() == 0:
            self._seed_demo()

    @property
    def mode(self) -> str:
        return "demo" if self.cfg.demo else ("live" if self.bnet else "unconfigured")

    # ------------------------------------------------------------------ tick
    def is_stale(self) -> bool:
        return time.time() - self.store.get("last_fetch", 0) >= self.cfg.stale_minutes * 60

    def tick(self, force: bool = False) -> dict:
        if not self.lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            if not force and not self.is_stale():
                return {"status": "fresh", "last_fetch": self.store.get("last_fetch")}
            with sprite.hold_awake():
                return self._tick()
        except Exception as e:
            log.exception("tick failed")
            self.store.set("last_error", f"{type(e).__name__}: {e}")
            return {"status": "error", "error": str(e)}
        finally:
            self.lock.release()

    def _tick(self) -> dict:
        now = int(time.time())
        new_data = self._fetch(now)
        self.store.prune(self.cfg.history_days)
        signals = find_signals(self.store, self.cfg.min_quantity, self.cfg.watchlist)
        self._fill_names([s.item_id for s in signals[:40]])
        crafts = crafting_margins(self.store)
        self._fill_names([c.item_id for c in crafts[:20]])
        trades = self._paper_trade(now, signals) if new_data else []
        self._name_signals(signals)
        rant = self._rant(signals, crafts, trades) if new_data else None
        if rant:
            self.store.add_message("rant", rant)
        self._alert(signals, crafts, rant)
        self._maybe_checkpoint(now)
        self.store.set("last_fetch", now)
        self.store.set("last_error", None)
        return {"status": "ok", "new_data": new_data, "signals": len(signals),
                "crafts": len(crafts), "trades": trades, "rant": rant}

    # ------------------------------------------------------------------ data
    def _fetch(self, now: int) -> bool:
        if self.cfg.demo:
            ts = now // 3600 * 3600
            if self.store.latest_ts("commodity") == ts:
                return False
            self.store.save_snapshot(ts, "commodity", demo.snapshot(ts))
            return True
        if not self.bnet:
            raise RuntimeError("No Blizzard credentials configured (see README).")

        prices, last_mod = self.bnet.commodities()
        ts = int(parsedate_to_datetime(last_mod).timestamp()) if last_mod else now
        new = self.store.latest_ts("commodity") != ts
        if new:
            n = self.store.save_snapshot(ts, "commodity", prices)
            log.info("saved %d commodity prices @ %s", n, ts)

        if self.cfg.realm_slug:
            crid = self.store.get("connected_realm") or self.bnet.connected_realm_id()
            if crid:
                self.store.set("connected_realm", crid)
                if new:
                    self.store.save_snapshot(ts, "realm", self.bnet.realm_auctions(crid))

        # Character professions: refresh daily, then backfill recipe details a few per hour.
        if self.cfg.character and now - self.store.get("recipes_refreshed", 0) > 86400:
            known = self.bnet.known_recipes()
            if known:
                self.store.set_known_recipes(known)
                self.store.set("recipes_refreshed", now)
        for row in self.store.recipes_missing_details(limit=60):
            self.store.save_recipe(row["profession"], self.bnet.recipe(row["recipe_id"]),
                                   row["recipe_id"], row["name"])
        return new

    def _fill_names(self, ids: list[int]) -> None:
        if not self.bnet:
            return
        have = self.store.names(ids)
        for i in [i for i in ids if i not in have][:40]:
            name = self.bnet.item_name(i)
            if name:
                self.store.set_name(i, name)

    def _name_signals(self, signals: list[Signal]) -> None:
        names = self.store.names([s.item_id for s in signals])
        for s in signals:
            s.name = names.get(s.item_id, f"Item #{s.item_id}")

    # ------------------------------------------------------------------ paper trading
    def _paper_trade(self, now: int, signals: list[Signal]) -> list[str]:
        """The goblin's virtual portfolio: buy dips, sell the recovery. No real gold moves."""
        prices = self.store.current_prices()
        base = self.store.baselines()
        names = self.store.names([p["item_id"] for p in self.store.positions()] + [s.item_id for s in signals])
        cash = self.store.get("cash", 0)
        log_lines = []

        for pos in self.store.positions():
            row = prices.get(pos["item_id"])
            if not row:
                continue
            price, b = row["market_price"], base.get(pos["item_id"], row["market_price"])
            held = now - pos["opened"]
            reason = "took profit" if price >= b * TAKE_PROFIT else "gave up" if held > MAX_HOLD_S else None
            if reason:
                proceeds = int(price * pos["qty"] * AH_CUT)
                pnl = proceeds - pos["cost"]
                cash += proceeds
                self.store.close_position(now, pos["item_id"], price, pnl, reason)
                log_lines.append(f"SOLD {pos['qty']}x {names.get(pos['item_id'], pos['item_id'])} "
                                 f"@ {gold(price)} ({reason}, {'+' if pnl >= 0 else ''}{gold(pnl)})")

        held_ids = {p["item_id"] for p in self.store.positions()}
        slots = MAX_POSITIONS - len(held_ids)
        for s in [s for s in signals if s.kind == "dip" and s.item_id not in held_ids][:min(NEW_PER_TICK, slots)]:
            budget = int(cash * POSITION_BUDGET)
            fill = int(s.price * SLIPPAGE)
            qty = min(budget // fill, int(s.quantity * MAX_SHARE))
            if qty < 1:
                continue
            cash -= qty * fill
            self.store.open_position(now, s.item_id, qty, fill, f"dip {s.change:+.0%}")
            log_lines.append(f"BOUGHT {qty}x {names.get(s.item_id, s.item_id)} @ {gold(fill)} "
                             f"({s.change:+.0%} vs week)")

        self.store.set("cash", cash)
        self.store.record_equity(now, self.equity(prices))
        return log_lines

    def equity(self, prices=None) -> int:
        prices = prices or self.store.current_prices()
        held = sum(
            int(prices[p["item_id"]]["market_price"] * p["qty"] * AH_CUT) if p["item_id"] in prices else p["cost"]
            for p in self.store.positions()
        )
        return self.store.get("cash", 0) + held

    # ------------------------------------------------------------------ voice
    def facts(self, signals: list[Signal] | None = None, crafts: list[Craft] | None = None) -> str:
        if signals is None:
            signals = find_signals(self.store, self.cfg.min_quantity, self.cfg.watchlist)
            self._name_signals(signals)
        crafts = crafting_margins(self.store) if crafts is None else crafts
        cnames = self.store.names([c.item_id for c in crafts])
        pnames = self.store.names([p["item_id"] for p in self.store.positions()])
        start = self.cfg.starting_gold * 10_000
        eq = self.equity()
        lines = [f"Data mode: {self.mode}. Snapshots remembered: {self.store.snapshot_count()}."]
        dips = [s for s in signals if s.kind == "dip"][:8]
        spikes = [s for s in signals if s.kind == "spike"][:5]
        lines.append("DIPS (buy candidates): " + ("; ".join(
            f"{s.name} {gold(s.price)} ({s.change:+.0%} vs 7-day median {gold(s.baseline)}, {s.quantity:,} listed)"
            for s in dips) or "none"))
        lines.append("SPIKES (sell candidates): " + ("; ".join(
            f"{s.name} {gold(s.price)} ({s.change:+.0%} vs {gold(s.baseline)})" for s in spikes) or "none"))
        lines.append("CRAFTS for the user's professions (after 5% AH cut): " + ("; ".join(
            f"{c.name} -> {cnames.get(c.item_id, c.item_id)}: cost {gold(c.cost)}, sells {gold(c.revenue)}, "
            f"profit {gold(c.profit)} ({c.roi:+.0%})" for c in crafts[:8]) or "no character/recipes configured"))
        lines.append(f"PAPER PORTFOLIO: equity {gold(eq)} vs {gold(start)} start ({(eq - start) / start:+.1%}); "
                     f"cash {gold(self.store.get('cash', 0))}; holding " + (", ".join(
                         f"{p['qty']}x {pnames.get(p['item_id'], p['item_id'])}" for p in self.store.positions())
                         or "nothing"))
        return "\n".join(lines)

    def _rant(self, signals, crafts, trades) -> str | None:
        facts = self.facts(signals, crafts)
        if trades:
            facts += "\nTRADES THIS HOUR: " + "; ".join(trades)
        text = self.llm.chat(PERSONA, [{"role": "user", "content":
            "Here is this hour's auction house report. Give the kiddo your hourly market rant: "
            "the single best move right now, plus one aside.\n\n" + facts}], max_tokens=300)
        return text or self._template_rant(signals, crafts, trades)

    @staticmethod
    def _template_rant(signals, crafts, trades) -> str:
        dips = [s for s in signals if s.kind == "dip"]
        parts = []
        if dips:
            s = dips[0]
            parts.append(f"Kiddo! {s.name} is {abs(s.change):.0%} under its weekly price at {gold(s.price)}. "
                         f"Somebody panicked. We don't panic. We buy.")
        if crafts and crafts[0].profit > 0:
            c = crafts[0]
            parts.append(f"{'And c' if parts else 'C'}raft {c.name}: {gold(c.profit)} profit each. "
                         f"Free money, practically stealing.")
        if trades:
            parts.append("Uncle's ledger this hour: " + "; ".join(trades) + ".")
        return " ".join(parts) or "Quiet market, kiddo. Quiet markets make loud fortunes. Sit tight."

    def ask(self, question: str) -> str:
        hour_ago = int(time.time()) - 3600
        if self.store.count_messages_since("user", hour_ago) >= self.cfg.ask_limit_per_hour:
            return "Uncle's taking his nap, kiddo. Too many questions this hour. Come back later."
        self.store.add_message("user", question[:1000])
        history = [
            {"role": "user" if m["role"] == "user" else "assistant", "content": m["text"]}
            for m in self.store.messages(limit=10, roles=("user", "uncle"))
        ][:-1]
        # Anthropic needs alternating roles starting with user.
        while history and history[0]["role"] != "user":
            history.pop(0)
        prompt = (f"CURRENT MARKET FACTS:\n{self.facts()}\n\nThe kiddo asks: {question[:1000]}")
        answer = self.llm.chat(PERSONA, _alternate(history + [{"role": "user", "content": prompt}]))
        if not answer:
            signals = find_signals(self.store, self.cfg.min_quantity, self.cfg.watchlist)
            self._name_signals(signals)
            answer = (self._template_rant(signals, crafting_margins(self.store), [])
                      + "\n\n(Uncle's voice box isn't hooked up yet. Add an LLM connector and he'll actually "
                        "answer your question.)")
        self.store.add_message("uncle", answer)
        return answer

    # ------------------------------------------------------------------ outputs
    def _alert(self, signals: list[Signal], crafts: list[Craft], rant: str | None) -> None:
        if not self.slack.available:
            return
        big = [s for s in signals if s.kind == "dip" and s.change <= -0.35][:3]
        fresh = [s for s in big if self.store.alert_once(f"dip:{s.item_id}", 12 * 3600)]
        hot = [c for c in crafts[:3] if c.profit > 0 and c.roi >= 0.25
               and self.store.alert_once(f"craft:{c.recipe_id}", 24 * 3600)]
        if not (fresh or hot):
            return
        lines = [rant or "", ""]
        lines += [f"• *{s.name}* {gold(s.price)} ({s.change:+.0%} vs week)" for s in fresh]
        lines += [f"• Craft *{c.name}*: +{gold(c.profit)} each ({c.roi:+.0%})" for c in hot]
        self.slack.post("\n".join(lines).strip())

    def _maybe_checkpoint(self, now: int) -> None:
        if not self.cfg.daily_checkpoint or not sprite.on_sprite():
            return
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self.store.get("last_checkpoint_day") == day:
            return
        out = sprite.checkpoint(f"Nickelgrin ledger {day}: equity {gold(self.equity())}")
        self.store.set("last_checkpoint_day", day)
        log.info("daily checkpoint: %s", out)

    def _seed_demo(self) -> None:
        """Replay a simulated week hour by hour so the demo has real trading history."""
        log.info("seeding demo market...")
        names = {i: n for i, n, *_ in demo.ITEMS}
        for i, n in names.items():
            self.store.set_name(i, n)
        for rid, prof, out, qty, reagents in demo.RECIPES:
            self.store.save_recipe(prof, {"name": names[out], "crafted_item_id": out,
                                          "crafted_qty": qty, "reagents": reagents}, rid, "")
        self.store.set_known_recipes([(p, rid, names[out]) for rid, p, out, *_ in demo.RECIPES])
        now = int(time.time()) // 3600 * 3600
        for h in range(7 * 24, 0, -1):
            ts = now - h * 3600
            self.store.save_snapshot(ts, "commodity", demo.snapshot(ts))
            sig = find_signals(self.store, self.cfg.min_quantity)
            self._paper_trade(ts, sig)


def _alternate(msgs: list[dict]) -> list[dict]:
    """Merge consecutive same-role messages (required by some providers)."""
    out: list[dict] = []
    for m in msgs:
        if out and out[-1]["role"] == m["role"]:
            out[-1] = {"role": m["role"], "content": out[-1]["content"] + "\n\n" + m["content"]}
        else:
            out.append(dict(m))
    return out
