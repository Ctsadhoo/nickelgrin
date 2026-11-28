# Uncle Nickelgrin 🪙

**Your weird goblin uncle who lives on a Fly.io Sprite and watches the World of Warcraft Auction House every hour so you don't have to.**

Uncle Nickelgrin is a personal agent that wakes up every hour on a Fly.io Sprite, pulls the entire WoW Auction House from Blizzard's official API, and remembers every price so he can spot panic-sell dips, market-reset spikes and which of *your* character's recipes are profitable right now. He paper-trades a virtual bankroll to prove his picks, rants about the market in Slack, and answers your questions in character. Every model and Slack call goes through Sprites connectors, so no credentials live on the Sprite.

> Built for [Fly.io Hacksgiving 2026](https://fly.io/hacksgiving/). It uses only Blizzard's official read-only APIs. It never touches the game client, doesn't bot and never deals in real money. *"Uncle doesn't do jail time, kiddo."*

---

## Why it needs a Sprite

| Sprite feature | What Uncle does with it |
|---|---|
| **Persistent disk** | Keeps two weeks of hourly market snapshots plus his trade ledger and chat memory in SQLite. A stateless bot can't tell you that something is 40% under its weekly price. |
| **Sleeps when idle, wakes on HTTP** | Costs nothing between checks. An hourly GitHub Action pings `/tick`, and any page visit also triggers a catch-up if his data is stale. |
| **Tasks API** | Holds a task during each run so the Sprite doesn't pause halfway through downloading the AH. |
| **Checkpoints** | Takes a whole-Sprite checkpoint once a day, so you can roll Uncle's ledger back if he makes a terrible trade. |
| **Connectors** | **Battle.net OAuth** (a Custom API connector that holds the client secret and adds Basic auth), **Anthropic / Ollama Cloud / OpenRouter** for his voice, and **Slack (Bot)** for alerts. Credentials stay off the Sprite. |

```
 GitHub Action (hourly) ──POST /tick──▶ ┌────────────── Sprite ───────────────┐
 You / judges ──── GET / ─────────────▶ │ FastAPI service :8080               │
                                        │  ├─ agent.tick()                    │
                                        │  │   ├─ Blizzard API ◀─ token via ──┼─▶ Battle.net connector
                                        │  │   ├─ SQLite history (disk)       │
                                        │  │   ├─ signals · crafts · trades   │
                                        │  │   ├─ rant ───────────────────────┼─▶ LLM connector
                                        │  │   └─ alert ──────────────────────┼─▶ Slack connector
                                        │  └─ daily checkpoint                │
                                        └─────────────────────────────────────┘
```

## What he does each hour

1. Downloads region-wide **commodity** auctions (herbs, ore, cloth, reagents, potions). If you set a realm, he also downloads your **realm's** auctions for gear and crafted items.
2. Collapses them into a per-item "market price": what it costs to buy into the cheapest 10% of supply, so a single 1-copper undercut can't fool him.
3. Compares each item with its 7-day median. An item ≥25% below is a **dip** and ≥35% above is a **spike**.
4. Reads your character's professions, fetches each known recipe and prices **cost vs. sale after the 5% AH cut**.
5. **Paper-trades.** He buys dips with up to 5% of his virtual bankroll (never more than 3% of what's listed, plus slippage) and sells on recovery or after 72 hours.
6. Writes an in-character market rant, posts the big moves to Slack, and updates the dashboard.

---

## Run it locally (2 minutes, no credentials)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
NICKELGRIN_DEMO=1 TICK_KEY=dev uvicorn nickelgrin.web:app --port 8080
# open http://localhost:8080. It's a simulated market with invented items, clearly labelled as demo data.
```

Run the tests with `pip install pytest && pytest`.

## Deploy to a Sprite

### 1. Blizzard API client
Go to <https://develop.battle.net/access/clients>, create a client, and note the **Client ID** and **Client Secret**.

### 2. Create the Sprite
```bash
curl https://sprites.dev/install.sh | bash      # installs the `sprite` CLI
sprite login
sprite create --skip-console nickelgrin
sprite use nickelgrin
sprite info                                      # note the URL: https://nickelgrin-<org>.sprites.app
```

### 3. Add connectors (Fly.io dashboard → **Connectors**)
Grant each connector access to the `nickelgrin` Sprite in its access policy.

* **Battle.net OAuth** uses **Custom API**:
  * Name: `battlenet-oauth`
  * Base URL: `https://oauth.battle.net`
  * Auth method: header, prefix `Basic`
  * Token: base64 of `CLIENT_ID:CLIENT_SECRET`
    * macOS/Linux: `printf '%s:%s' "$ID" "$SECRET" | base64`
    * PowerShell: `[Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("ID:SECRET"))`
* **LLM:** **Anthropic** (API key). **Ollama Cloud** or **OpenRouter** also work; set `LLM_PROVIDER=ollama` or `openai`.
* **Slack (Bot)** is optional. Invite the bot to a channel and put the channel ID in `SLACK_CHANNEL`.

### 4. Install Uncle on the Sprite
```bash
sprite console
git clone https://github.com/<you>/nickelgrin && cd nickelgrin
cp .env.example .env && nano .env      # set WOW_REALM, WOW_CHARACTER, SLACK_CHANNEL
bash bin/setup-sprite.sh               # installs deps and creates the service; prints TICK_KEY
exit
sprite config update --url-auth public # so the dashboard link works for anyone
```

### 5. Hourly wake-up
In your GitHub repo, go to **Settings → Secrets → Actions** and add:
* `SPRITE_URL`: the URL from `sprite info`
* `TICK_KEY`: printed by the setup script (also in `.env`)

Then go to **Actions → hourly-tick → Run workflow** to kick off the first market check.

> Uncle needs about 6 hourly snapshots before he flags dips and spikes, because he won't call something a dip without history. Deploy early so he has a few days of memory by demo time. Crafting margins and the dashboard work from the first run.

## Endpoints
* `GET /`: dashboard
* `GET /api/state`: everything Uncle knows, as JSON
* `POST /api/ask` `{"question": "..."}`: ask Uncle (rate-limited)
* `POST /tick` (header `x-tick-key`): run the hourly check now; add `?force=true` to re-run
* `GET /healthz`

## Layout
```
nickelgrin/
  agent.py      hourly loop, paper trading, persona, alerts, checkpoints
  blizzard.py   Game Data + Profile API client, auction aggregation
  analysis.py   dips/spikes vs 7-day median, crafting margins
  store.py      SQLite memory on the Sprite's disk
  sprite.py     connector discovery, Tasks API, checkpoints
  llm.py        Anthropic / Ollama / OpenAI-compatible through connectors
  slack.py      Slack (Bot) connector
  demo.py       simulated market for local dev
  web.py        FastAPI app (the Sprite service)
  static/       dashboard
bin/setup-sprite.sh, bin/run.sh
.github/workflows/tick.yml
```

MIT licensed. World of Warcraft is a trademark of Blizzard Entertainment. This project isn't affiliated with or endorsed by Blizzard.
