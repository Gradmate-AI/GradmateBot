#!/usr/bin/env bash
# Starts a self-hosted Postiz (https://github.com/gitroomhq/postiz-app). Needs Docker.
# Usage: deploy/postiz.sh [https://social.your-domain.com]
#   Instagram, Threads and TikTok fetch media by URL, so they need a public https address that points at port 4007.
set -euo pipefail
cd "$(dirname "$0")/.."
command -v docker >/dev/null || { echo "Docker is not installed. Run: curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker $USER  (then log in again)"; exit 1; }
D=vendor/postiz
[ -d $D ] || git clone --depth 1 https://github.com/gitroomhq/postiz-docker-compose $D
URL="${1:-}"
if [ ! -f $D/social.env ]; then
  umask 077
  cp deploy/social.env.example $D/social.env
  echo "JWT_SECRET=$(openssl rand -hex 32)" >> $D/social.env
fi
[ -n "$URL" ] || URL=$(sed -n 's/^MAIN_URL=//p' $D/social.env)
URL="${URL:-http://localhost:4007}"; URL="${URL%/}"
sed -i '/^MAIN_URL=/d' $D/social.env; echo "MAIN_URL=$URL" >> $D/social.env
# The stock file sets empty keys inline, which would win over env_file, so they are passed through by name here.
{
  echo "services:"
  echo "  postiz:"
  echo "    ports: !override"
  echo "      - \"127.0.0.1:4007:5000\""
  echo "    environment:"
  echo "      MAIN_URL: \"$URL\""
  echo "      FRONTEND_URL: \"$URL\""
  echo "      NEXT_PUBLIC_BACKEND_URL: \"$URL/api\""
  sed -n 's/^\([A-Z_]*\)=.*/\1/p' $D/social.env | grep -v '^MAIN_URL$' | sort -u | while read -r k; do echo "      $k: \"\${$k}\""; done
} > $D/docker-compose.override.yaml
cd $D && docker compose --env-file social.env up -d
echo
echo "Postiz is starting at $URL (first start takes a few minutes)."
echo "1. Register, then put your app keys in $D/social.env and run this script again."
echo "2. Connect the social accounts in Postiz."
echo "3. Settings > Public API: copy the key into .env as POSTIZ_API_KEY."
echo "4. After registering, set DISABLE_REGISTRATION=true in social.env and run this script again."
