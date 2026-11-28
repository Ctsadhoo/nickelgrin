"""Helpers for things only a Fly.io Sprite can do.

* Connector discovery through the Sprites gateway (credentials never live on the Sprite).
* Holding a "task" so the Sprite doesn't pause in the middle of an hourly market run.
* Taking a filesystem checkpoint (a daily save point of the goblin's ledger).

Everything here is best-effort: on a laptop none of it exists and the agent carries on.
"""
from __future__ import annotations

import contextlib
import logging
import shutil
import subprocess
from pathlib import Path

import httpx

log = logging.getLogger("nickelgrin.sprite")

GATEWAY_LIST = "https://api.sprites.dev/v1/gateway/list"
API_SOCK = "/.sprite/api.sock"

_discovered: dict[str, str] | None = None


def on_sprite() -> bool:
    return Path(API_SOCK).exists()


def discover_connectors(refresh: bool = False) -> dict[str, str]:
    """Return {provider_name: gateway_base_url} for every connector this Sprite may use."""
    global _discovered
    if _discovered is not None and not refresh:
        return _discovered
    found: dict[str, str] = {}
    try:
        r = httpx.get(GATEWAY_LIST, timeout=10)
        r.raise_for_status()
        data = r.json()
        for entry in _walk(data):
            url = entry.get("gateway_base_url")
            if not url:
                continue
            # Index under every label we can see (custom connectors have a generic provider
            # like "custom_api" but a user-chosen name like "battlenet-oauth").
            for key in ("provider", "name", "slug", "display_name", "label"):
                if isinstance(entry.get(key), str) and entry[key]:
                    found.setdefault(entry[key].lower(), url.rstrip("/"))
    except Exception as e:  # not on a Sprite, or no connectors yet
        log.info("connector discovery unavailable: %s", e)
    _discovered = found
    return found


def _walk(obj):
    """Yield every dict in a nested JSON structure (the list format may evolve)."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def find_gateway(*keywords: str) -> str:
    for name, url in discover_connectors().items():
        if any(k in name for k in keywords):
            return url
    return ""


@contextlib.contextmanager
def hold_awake(name: str = "nickelgrin-tick", expire: str = "15m"):
    """Keep the Sprite from pausing while a run is in progress."""
    if not on_sprite():
        yield
        return
    transport = httpx.HTTPTransport(uds=API_SOCK)
    with httpx.Client(transport=transport, base_url="http://sprite", timeout=5) as c:
        try:
            c.post("/v1/tasks", json={"name": name, "expire": expire})
        except Exception as e:
            log.warning("could not create sprite task: %s", e)
        try:
            yield
        finally:
            with contextlib.suppress(Exception):
                c.delete(f"/v1/tasks/{name}")


def checkpoint(comment: str) -> str:
    """Snapshot the whole Sprite. Returns CLI output, or '' when unavailable."""
    exe = shutil.which("sprite-env")
    if not exe:
        return ""
    try:
        out = subprocess.run(
            [exe, "checkpoints", "create", "--comment", comment],
            capture_output=True, text=True, timeout=60,
        )
        return (out.stdout or out.stderr).strip()
    except Exception as e:
        log.warning("checkpoint failed: %s", e)
        return ""
