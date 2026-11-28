"""Read-only client for Blizzard's official WoW Game Data and Profile APIs.

Nickelgrin never touches the game client. Everything comes from the public APIs
Blizzard publishes for third-party tools, so it is ToS-safe.
"""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass

import httpx

from .config import Config

log = logging.getLogger("nickelgrin.blizzard")


@dataclass
class ItemPrice:
    item_id: int
    min_price: int      # copper, cheapest unit
    market_price: int   # copper, price that clears the cheapest 10% of supply
    quantity: int


class Blizzard:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._token: str | None = None
        self._token_exp = 0.0
        self.http = httpx.Client(timeout=120, follow_redirects=True)

    # ---------- auth ----------
    def token(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        data = {"grant_type": "client_credentials"}
        if self.cfg.bnet_oauth_gateway:
            # Sprites Custom API connector adds "Authorization: Basic <b64 id:secret>" for us.
            r = self.http.post(self.cfg.bnet_oauth_gateway.rstrip("/") + "/token", data=data)
        else:
            r = self.http.post(
                "https://oauth.battle.net/token", data=data,
                auth=(self.cfg.bnet_client_id, self.cfg.bnet_client_secret),
            )
        r.raise_for_status()
        body = r.json()
        self._token = body["access_token"]
        self._token_exp = time.time() + int(body.get("expires_in", 3600))
        return self._token

    def get(self, path: str, namespace: str, **params) -> httpx.Response:
        params = {"namespace": f"{namespace}-{self.cfg.region}", "locale": self.cfg.locale, **params}
        for attempt in range(4):
            r = self.http.get(
                self.cfg.api_host + path, params=params,
                headers={"Authorization": f"Bearer {self.token()}"},
            )
            if r.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 401 and attempt == 0:
                self._token = None
                continue
            return r
        return r

    # ---------- auction house ----------
    def commodities(self) -> tuple[list[ItemPrice], str]:
        """Region-wide commodity auctions (herbs, ore, cloth, reagents, potions...). Updated hourly."""
        r = self.get("/data/wow/auctions/commodities", "dynamic")
        r.raise_for_status()
        rows = [
            (a["item"]["id"], int(a["unit_price"]), int(a.get("quantity", 1)))
            for a in r.json().get("auctions", [])
            if "unit_price" in a
        ]
        return aggregate(rows), r.headers.get("last-modified", "")

    def connected_realm_id(self) -> int | None:
        if not self.cfg.realm_slug:
            return None
        r = self.get(f"/data/wow/realm/{self.cfg.realm_slug}", "dynamic")
        if r.status_code != 200:
            log.warning("realm lookup failed (%s): %s", r.status_code, self.cfg.realm_slug)
            return None
        href = r.json().get("connected_realm", {}).get("href", "")
        m = re.search(r"connected-realm/(\d+)", href)
        return int(m.group(1)) if m else None

    def realm_auctions(self, connected_realm: int) -> list[ItemPrice]:
        """Non-commodity auctions (gear, pets, crafted items) on your connected realm."""
        r = self.get(f"/data/wow/connected-realm/{connected_realm}/auctions", "dynamic")
        r.raise_for_status()
        rows = []
        for a in r.json().get("auctions", []):
            qty = int(a.get("quantity", 1)) or 1
            price = a.get("buyout") or a.get("unit_price")
            if price:
                rows.append((a["item"]["id"], int(price) // qty, qty))
        return aggregate(rows)

    # ---------- static data ----------
    def item_name(self, item_id: int) -> str | None:
        r = self.get(f"/data/wow/item/{item_id}", "static")
        if r.status_code != 200:
            return None
        return r.json().get("name")

    def recipe(self, recipe_id: int) -> dict | None:
        r = self.get(f"/data/wow/recipe/{recipe_id}", "static")
        if r.status_code != 200:
            return None
        j = r.json()
        crafted = j.get("crafted_item") or j.get("alliance_crafted_item") or j.get("horde_crafted_item")
        if not crafted:
            return None
        cq = j.get("crafted_quantity", {})
        qty = cq.get("value") or ((cq.get("minimum", 1) + cq.get("maximum", 1)) / 2) or 1
        return {
            "id": recipe_id,
            "name": j.get("name", ""),
            "crafted_item_id": crafted["id"],
            "crafted_qty": float(qty),
            "reagents": [(x["reagent"]["id"], int(x["quantity"])) for x in j.get("reagents", [])],
        }

    # ---------- profile ----------
    def known_recipes(self) -> list[tuple[str, int, str]]:
        """[(profession, recipe_id, recipe_name)] for your character's current-expansion tiers."""
        if not (self.cfg.realm_slug and self.cfg.character):
            return []
        r = self.get(
            f"/profile/wow/character/{self.cfg.realm_slug}/{self.cfg.character}/professions", "profile"
        )
        if r.status_code != 200:
            log.warning("professions lookup failed (%s)", r.status_code)
            return []
        out = []
        for prof in r.json().get("primaries", []) + r.json().get("secondaries", []):
            pname = prof.get("profession", {}).get("name", "?")
            tiers = prof.get("tiers", [])
            # Highest tier id is (almost always) the current expansion.
            tiers = sorted(tiers, key=lambda t: t.get("tier", {}).get("id", 0), reverse=True)[:1]
            for t in tiers:
                for rec in t.get("known_recipes", []):
                    out.append((pname, rec["id"], rec.get("name", "")))
        return out


def aggregate(rows: list[tuple[int, int, int]]) -> list[ItemPrice]:
    """Collapse raw auctions (item_id, unit_price, qty) into one price row per item."""
    by_item: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for item_id, price, qty in rows:
        by_item[item_id].append((price, qty))
    out = []
    for item_id, lots in by_item.items():
        lots.sort()
        total = sum(q for _, q in lots)
        target = max(1, int(total * 0.10))
        seen, market = 0, lots[-1][0]
        for price, qty in lots:
            seen += qty
            if seen >= target:
                market = price
                break
        out.append(ItemPrice(item_id, lots[0][0], market, total))
    return out
