#!/bin/sh
# Build the site and push it to Cloudflare (patdayton.com/politics/), from your Mac.
# Uses the token in ~/.config/cloudflare/token. GitHub Actions does the same thing every night.
set -e
cd "$(dirname "$0")/.."
sh scripts/build.sh
CLOUDFLARE_API_TOKEN="${CLOUDFLARE_API_TOKEN:-$(cat ~/.config/cloudflare/token)}" \
CLOUDFLARE_ACCOUNT_ID=59d424609a27ffbf2c357d3eda41e878 \
  npx -y wrangler@4 deploy
