"""A simulated market for local development and for the public demo when no
Blizzard credentials are configured. Item names are invented. The UI labels this
mode clearly as DEMO DATA."""
from __future__ import annotations

import math
import random

from .blizzard import ItemPrice

# (id, name, base price in gold, typical quantity)
ITEMS = [
    (900001, "Duskbloom Petal", 18, 40000),
    (900002, "Brineroot", 9, 65000),
    (900003, "Gloamsteel Ore", 24, 52000),
    (900004, "Hollowcopper Ore", 6, 90000),
    (900005, "Mothsilk Cloth", 4, 120000),
    (900006, "Emberhide Leather", 14, 30000),
    (900007, "Shardglass Dust", 31, 15000),
    (900008, "Flask of the Patient Goblin", 210, 4000),
    (900009, "Potion of Questionable Luck", 55, 9000),
    (900010, "Starlit Truffle", 72, 6000),
    (900011, "Tidewine Cask", 12, 22000),
    (900012, "Gearspring Coil", 140, 3500),
]
# (recipe_id, profession, crafted item, crafted qty, reagents[(item, qty)])
RECIPES = [
    (800001, "Alchemy", 900008, 1, [(900001, 3), (900002, 4), (900010, 1)]),
    (800002, "Alchemy", 900009, 2, [(900001, 2), (900011, 2)]),
    (800003, "Engineering", 900012, 1, [(900003, 3), (900004, 5), (900007, 1)]),
]


def _price(item_id: int, base: float, t: float, rng: random.Random) -> float:
    # Daily rhythm + slow drift + noise, with occasional market-dump events.
    phase = (item_id % 7) / 7 * 2 * math.pi
    daily = 1 + 0.08 * math.sin(2 * math.pi * t / 86400 + phase)
    drift = 1 + 0.12 * math.sin(2 * math.pi * t / (86400 * 5.3) + phase * 2)
    noise = rng.uniform(0.95, 1.05)
    hour = int(t // 3600)
    event = 1.0
    cycle, pos = divmod(hour + item_id * 7, 61)
    if pos < 9:                                 # someone dumps their bags for a few hours...
        event = 0.62 + 0.01 * pos
    elif (cycle * 31 + item_id) % 5 < 2:        # ...but sometimes it was a patch nerf and it never recovers
        event = 0.72
    elif (hour + item_id * 11) % 89 < 6:        # someone tries to reset the market
        event = 1.55
    return base * daily * drift * noise * event


def snapshot(t: float) -> list[ItemPrice]:
    rng = random.Random(int(t // 3600))
    out = []
    for item_id, _name, base_g, qty in ITEMS:
        p = int(_price(item_id, base_g, t, rng) * 10_000)
        q = int(qty * rng.uniform(0.7, 1.3))
        out.append(ItemPrice(item_id, int(p * 0.97), p, q))
    return out
