#!/usr/bin/env bash
# Run this INSIDE the Sprite (sprite console, or `sprite exec`) from the repo folder.
# Installs deps, creates .env, and registers the always-on-when-awake web service.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

if [ ! -f .env ]; then
  cp .env.example .env
  # Random key that the hourly GitHub Action uses to call /tick
  KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  sed -i "s/^TICK_KEY=.*/TICK_KEY=${KEY}/" .env
  echo "Created .env. TICK_KEY=${KEY}  (save this as the TICK_KEY secret in GitHub)"
fi
chmod 600 .env
chmod +x bin/run.sh

if sprite-env services list 2>/dev/null | grep -q nickelgrin; then
  sprite-env services restart nickelgrin
else
  sprite-env services create nickelgrin --cmd "${ROOT}/bin/run.sh" --dir "${ROOT}" --http-port 8080
fi

echo
echo "Uncle Nickelgrin is up. Connectors this Sprite can see:"
curl -s https://api.sprites.dev/v1/gateway/list | python3 -m json.tool | grep -E '"(provider|name|gateway_base_url)"' || true
