#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/"
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker Desktop isn't running. Start it, then run this script again."
  exit 1
fi

echo "Building and starting Vapor Sim (first run downloads OpenFOAM — a few minutes)…"
docker compose -f docker-compose.standalone.yml up --build -d

echo -n "Waiting for the app to be ready"
for _ in $(seq 1 150); do
  if curl -sf http://localhost:7888/health >/dev/null 2>&1; then echo " — ready!"; break; fi
  echo -n "."; sleep 2
done

URL="http://localhost:7888"
if   command -v open   >/dev/null 2>&1; then open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL"
else echo "Open $URL in your browser."; fi
