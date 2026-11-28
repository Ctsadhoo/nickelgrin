"""Configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool = False) -> bool:
    v = _env(name, "1" if default else "0").lower()
    return v in ("1", "true", "yes", "on")


@dataclass
class Config:
    # --- WoW ---
    region: str = field(default_factory=lambda: _env("WOW_REGION", "us"))
    locale: str = field(default_factory=lambda: _env("WOW_LOCALE", "en_US"))
    realm_slug: str = field(default_factory=lambda: _env("WOW_REALM", ""))  # e.g. "area-52"
    character: str = field(default_factory=lambda: _env("WOW_CHARACTER", "").lower())
    # Comma-separated item ids you always want tracked, even if quiet.
    watchlist: list[int] = field(
        default_factory=lambda: [int(x) for x in _env("WOW_WATCHLIST", "").split(",") if x.strip().isdigit()]
    )

    # --- Blizzard auth ---
    # Preferred: a Sprites *Custom API* connector pointing at https://oauth.battle.net
    # holding base64(client_id:client_secret) with auth_header_prefix "Basic".
    # Then the client secret never lives on the Sprite.
    bnet_oauth_gateway: str = field(default_factory=lambda: _env("BNET_OAUTH_GATEWAY"))
    # Fallback for local dev: plain client credentials.
    bnet_client_id: str = field(default_factory=lambda: _env("BNET_CLIENT_ID"))
    bnet_client_secret: str = field(default_factory=lambda: _env("BNET_CLIENT_SECRET"))

    # --- LLM (through a Sprites connector) ---
    # anthropic | ollama | openai   (openai = any OpenAI-compatible connector, e.g. OpenRouter)
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "anthropic"))
    llm_gateway: str = field(default_factory=lambda: _env("LLM_GATEWAY"))  # gateway base URL, auto-discovered if empty
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", ""))
    llm_path: str = field(default_factory=lambda: _env("LLM_PATH", ""))  # override request path

    # --- Slack (through a Sprites Slack (Bot) connector) ---
    slack_gateway: str = field(default_factory=lambda: _env("SLACK_GATEWAY"))  # auto-discovered if empty
    slack_channel: str = field(default_factory=lambda: _env("SLACK_CHANNEL", ""))

    # --- Agent behaviour ---
    data_dir: Path = field(default_factory=lambda: Path(_env("NICKELGRIN_DATA", str(Path.home() / ".nickelgrin"))))
    tick_key: str = field(default_factory=lambda: _env("TICK_KEY"))
    stale_minutes: int = field(default_factory=lambda: int(_env("STALE_MINUTES", "55")))
    history_days: int = field(default_factory=lambda: int(_env("HISTORY_DAYS", "14")))
    min_quantity: int = field(default_factory=lambda: int(_env("MIN_QUANTITY", "200")))
    starting_gold: int = field(default_factory=lambda: int(_env("STARTING_GOLD", "100000")))
    daily_checkpoint: bool = field(default_factory=lambda: _flag("DAILY_CHECKPOINT", True))
    ask_limit_per_hour: int = field(default_factory=lambda: int(_env("ASK_LIMIT_PER_HOUR", "60")))
    demo: bool = field(default_factory=lambda: _flag("NICKELGRIN_DEMO", False))

    @property
    def db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / ("demo.db" if self.demo else "nickelgrin.db")

    @property
    def api_host(self) -> str:
        return f"https://{self.region}.api.blizzard.com"

    @property
    def has_blizzard(self) -> bool:
        return bool(self.bnet_oauth_gateway or (self.bnet_client_id and self.bnet_client_secret))

    def default_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        return {
            "anthropic": "claude-haiku-5-5",
            "ollama": "gpt-oss:120b",
            "openai": "anthropic/claude-haiku-5-5",
        }.get(self.llm_provider, "")
