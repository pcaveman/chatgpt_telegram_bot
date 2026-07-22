#!/bin/bash
# Rebuild and restart one docker-compose service without touching the other bot's container.
# Usage: ./rebuild_run.sh <service-name>   (chatgpt_telegram_bot1 | secretary_telegram_bot_pi)
set -e

SERVICE="${1:?Usage: ./rebuild_run.sh <service-name>  (e.g. chatgpt_telegram_bot1 or secretary_telegram_bot_pi)}"

docker-compose stop "$SERVICE" || true
docker-compose rm -f "$SERVICE" || true
docker-compose build "$SERVICE"
docker-compose up -d "$SERVICE"
