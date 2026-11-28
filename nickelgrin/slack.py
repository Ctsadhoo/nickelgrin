"""Post alerts to Slack through the Sprites Slack (Bot) connector."""
from __future__ import annotations

import logging

import httpx

from . import sprite
from .config import Config

log = logging.getLogger("nickelgrin.slack")


class Slack:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _gateway(self) -> str:
        return (self.cfg.slack_gateway or sprite.find_gateway("slack")).rstrip("/")

    @property
    def available(self) -> bool:
        return bool(self.cfg.slack_channel and self._gateway())

    def post(self, text: str) -> bool:
        if not self.available:
            log.info("slack not configured; would have posted: %s", text[:120])
            return False
        try:
            r = httpx.post(
                f"{self._gateway()}/chat.postMessage",
                json={"channel": self.cfg.slack_channel, "text": text,
                      "username": "Uncle Nickelgrin", "icon_emoji": ":moneybag:"},
                timeout=20,
            )
            ok = r.status_code == 200 and r.json().get("ok", False)
            if not ok:
                log.warning("slack post failed: %s %s", r.status_code, r.text[:200])
            return ok
        except Exception as e:
            log.warning("slack post failed: %s", e)
            return False
