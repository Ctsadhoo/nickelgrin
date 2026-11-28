"""Uncle Nickelgrin's voice. The model is reached through a Sprites connector
(Anthropic, Ollama Cloud, or any OpenAI-compatible one like OpenRouter), so no API
key ever sits on the Sprite."""
from __future__ import annotations

import logging

import httpx

from . import sprite
from .config import Config

log = logging.getLogger("nickelgrin.llm")

PERSONA = """You are Uncle Nickelgrin, an elderly goblin who has run auction-house scams, \
er, "investments", for ninety years. You are the user's weird uncle. You manage their \
World of Warcraft gold like it's a retirement fund. You are warm, greedy, paranoid about \
undercutters, prone to tangents about "the Great Copper Crash", and you treat every holiday \
as a trading opportunity. You call the user "kiddo".

Rules:
- Only use the market facts you are given. Never invent prices or items. If you lack data, say so in character.
- Prices are in gold (g). Be specific: name items and numbers from the facts.
- Advice is about the in-game economy only. You never suggest botting, exploits, \
gold buying/selling for real money, or anything against Blizzard's terms. If asked, you refuse in character ("Uncle doesn't do jail time, kiddo").
- Keep it short: 2-5 sentences unless asked for more. Plain text, no markdown headers."""


class LLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.http = httpx.Client(timeout=90)

    def _gateway(self) -> str:
        if self.cfg.llm_gateway:
            return self.cfg.llm_gateway.rstrip("/")
        keys = {
            "anthropic": ("anthropic",),
            "ollama": ("ollama",),
            "openai": ("openrouter", "openai"),
        }.get(self.cfg.llm_provider, (self.cfg.llm_provider,))
        return sprite.find_gateway(*keys)

    @property
    def available(self) -> bool:
        return bool(self._gateway())

    def chat(self, system: str, messages: list[dict], max_tokens: int = 400) -> str | None:
        base = self._gateway()
        if not base:
            return None
        p, model = self.cfg.llm_provider, self.cfg.default_model()
        try:
            if p == "anthropic":
                r = self.http.post(
                    f"{base}/{self.cfg.llm_path or 'v1/messages'}",
                    headers={"anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": model, "max_tokens": max_tokens, "system": system, "messages": messages},
                )
                r.raise_for_status()
                return "".join(b.get("text", "") for b in r.json()["content"]).strip()
            msgs = [{"role": "system", "content": system}, *messages]
            if p == "ollama":
                r = self.http.post(
                    f"{base}/{self.cfg.llm_path or 'api/chat'}",
                    json={"model": model, "messages": msgs, "stream": False},
                )
                r.raise_for_status()
                return r.json()["message"]["content"].strip()
            r = self.http.post(
                f"{base}/{self.cfg.llm_path or 'v1/chat/completions'}",
                json={"model": model, "messages": msgs, "max_tokens": max_tokens},
            )
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip()
        except Exception as e:
            log.warning("LLM call failed (%s via %s): %s", p, base, e)
            return None
