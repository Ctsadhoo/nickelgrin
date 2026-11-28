"""Turn price history into money-making signals."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, asdict

from .store import Store

AH_CUT = 0.95          # the auction house keeps 5% of every sale
GOLD = 10_000          # copper per gold
DIP = 0.75             # >=25% under its weekly median = dip
SPIKE = 1.35           # >=35% over its weekly median = spike
MIN_VALUE = 1 * GOLD   # ignore items worth under 1g


@dataclass
class Signal:
    kind: str            # "dip" | "spike"
    item_id: int
    price: int           # current market price (copper)
    baseline: int        # 7-day median (copper)
    change: float        # e.g. -0.42 for 42% under baseline
    quantity: int
    score: float
    name: str = ""

    def dict(self):
        return asdict(self)


@dataclass
class Craft:
    recipe_id: int
    profession: str
    name: str
    item_id: int
    cost: int
    revenue: int
    profit: int
    roi: float

    def dict(self):
        return asdict(self)


def find_signals(store: Store, min_quantity: int, watchlist: list[int] | None = None) -> list[Signal]:
    current = store.current_prices()
    base = store.baselines()
    watch = set(watchlist or [])
    out: list[Signal] = []
    for item_id, row in current.items():
        b = base.get(item_id)
        if not b or b < MIN_VALUE:
            continue
        if row["quantity"] < min_quantity and item_id not in watch and row["source"] == "commodity":
            continue
        ratio = row["market_price"] / b
        kind = "dip" if ratio <= DIP else "spike" if ratio >= SPIKE else None
        if not kind:
            continue
        # Bigger deviation, more volume and pricier items float to the top.
        score = abs(1 - ratio) * math.log10(max(row["quantity"], 10)) * math.log10(b / 100)
        out.append(Signal(kind, item_id, row["market_price"], b, ratio - 1, row["quantity"], score))
    out.sort(key=lambda s: s.score, reverse=True)
    return out


def crafting_margins(store: Store) -> list[Craft]:
    prices = {k: v["market_price"] for k, v in store.current_prices().items()}
    out: list[Craft] = []
    for r in store.craftable_recipes():
        reagents = json.loads(r["reagents"] or "[]")
        if not reagents or r["crafted_item_id"] not in prices:
            continue
        try:
            cost = sum(prices[i] * q for i, q in reagents)
        except KeyError:
            continue  # a reagent isn't on the AH (vendor / soulbound) - can't price it
        revenue = int(prices[r["crafted_item_id"]] * (r["crafted_qty"] or 1) * AH_CUT)
        if cost <= 0:
            continue
        out.append(Craft(r["recipe_id"], r["profession"], r["name"], r["crafted_item_id"],
                         cost, revenue, revenue - cost, (revenue - cost) / cost))
    out.sort(key=lambda c: c.profit, reverse=True)
    return out


def gold(copper: int | float) -> str:
    g = copper / GOLD
    if abs(g) >= 1000:
        return f"{g:,.0f}g"
    if abs(g) >= 10:
        return f"{g:,.1f}g"
    return f"{g:,.2f}g"
