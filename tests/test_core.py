import time

from nickelgrin.analysis import crafting_margins, find_signals, gold
from nickelgrin.blizzard import ItemPrice, aggregate
from nickelgrin.store import Store


def test_aggregate_uses_cheapest_tenth_of_supply():
    # 1 unit undercut at 1g shouldn't define the market when 99 units sit at 10g
    rows = [(1, 10_000, 1)] + [(1, 100_000, 99)]
    (p,) = aggregate(rows)
    assert p.min_price == 10_000
    assert p.market_price == 100_000
    assert p.quantity == 100


def test_dip_and_spike_detection(tmp_path):
    s = Store(tmp_path / "t.db")
    now = int(time.time()) // 3600 * 3600
    for h in range(24, 0, -1):
        s.save_snapshot(now - h * 3600, "commodity", [ItemPrice(1, 100_000, 100_000, 5000),
                                                     ItemPrice(2, 100_000, 100_000, 5000)])
    s.save_snapshot(now, "commodity", [ItemPrice(1, 50_000, 50_000, 5000), ItemPrice(2, 200_000, 200_000, 5000)])
    sig = {x.item_id: x for x in find_signals(s, min_quantity=100)}
    assert sig[1].kind == "dip" and round(sig[1].change, 2) == -0.5
    assert sig[2].kind == "spike"


def test_crafting_margin(tmp_path):
    s = Store(tmp_path / "t.db")
    s.save_snapshot(int(time.time()), "commodity", [
        ItemPrice(10, 10_000, 10_000, 100), ItemPrice(11, 20_000, 20_000, 100), ItemPrice(99, 100_000, 100_000, 10)])
    s.set_known_recipes([("Alchemy", 5, "Brew")])
    s.save_recipe("Alchemy", {"name": "Brew", "crafted_item_id": 99, "crafted_qty": 1,
                              "reagents": [(10, 2), (11, 1)]}, 5, "Brew")
    (c,) = crafting_margins(s)
    assert c.cost == 40_000 and c.revenue == 95_000 and c.profit == 55_000


def test_gold_format():
    assert gold(12_345_678) == "1,235g"
    assert gold(250_000) == "25.0g"
    assert gold(5_000) == "0.50g"


def test_demo_agent_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("NICKELGRIN_DATA", str(tmp_path))
    monkeypatch.setenv("NICKELGRIN_DEMO", "1")
    from nickelgrin.agent import Agent
    from nickelgrin.config import Config
    a = Agent(Config())
    assert a.store.snapshot_count() == 7 * 24
    assert a.store.ledger(), "the replayed week should have produced paper trades"
    out = a.tick(force=True)
    assert out["status"] == "ok", out
    assert out["rant"]
    assert "Uncle" in a.ask("what should I buy?") or "kiddo" in a.ask("hi").lower()


def test_blizzard_client_via_connector(monkeypatch):
    import httpx
    from nickelgrin.blizzard import Blizzard
    from nickelgrin.config import Config
    monkeypatch.setenv("BNET_OAUTH_GATEWAY", "https://api.sprites.dev/v1/gateway/custom/conn_x")
    monkeypatch.setenv("WOW_REALM", "area-52")
    monkeypatch.setenv("WOW_CHARACTER", "Gizzle")
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        p = req.url.path
        if p.endswith("/token"):
            assert "Authorization" not in req.headers  # the gateway adds Basic auth, not us
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86399})
        assert req.headers["Authorization"] == "Bearer tok"
        if p == "/data/wow/auctions/commodities":
            assert req.url.params["namespace"] == "dynamic-us"
            return httpx.Response(200, headers={"last-modified": "Thu, 26 Nov 2026 17:00:00 GMT"}, json={
                "auctions": [{"id": 1, "item": {"id": 7}, "quantity": 5, "unit_price": 900, "time_left": "SHORT"},
                             {"id": 2, "item": {"id": 7}, "quantity": 50, "unit_price": 1000}]})
        if p == "/data/wow/realm/area-52":
            return httpx.Response(200, json={"connected_realm": {"href": "https://us.api.blizzard.com/data/wow/connected-realm/3676?namespace=dynamic-us"}})
        if p == "/profile/wow/character/area-52/gizzle/professions":
            return httpx.Response(200, json={"primaries": [{"profession": {"name": "Alchemy"}, "tiers": [
                {"tier": {"id": 1}, "known_recipes": [{"id": 1, "name": "Old"}]},
                {"tier": {"id": 9}, "known_recipes": [{"id": 42, "name": "New Flask"}]}]}]})
        if p == "/data/wow/recipe/42":
            return httpx.Response(200, json={"name": "New Flask", "crafted_item": {"id": 99},
                                             "crafted_quantity": {"value": 1},
                                             "reagents": [{"reagent": {"id": 7}, "quantity": 3}]})
        return httpx.Response(404)

    b = Blizzard(Config())
    b.http = httpx.Client(transport=httpx.MockTransport(handler))
    prices, lm = b.commodities()
    assert prices[0].min_price == 900 and prices[0].quantity == 55 and lm
    assert b.connected_realm_id() == 3676
    assert b.known_recipes() == [("Alchemy", 42, "New Flask")]
    assert b.recipe(42)["reagents"] == [(7, 3)]
    assert str(seen[0].url) == "https://api.sprites.dev/v1/gateway/custom/conn_x/token"
