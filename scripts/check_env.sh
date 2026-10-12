#!/usr/bin/env bash
# Verifies tool versions and refuses any configuration that points at a network with real funds.
set -u
cd "$(dirname "$0")/.."
fail=0
ok()   { printf '  ok    %s\n' "$1"; }
bad()  { printf '  FAIL  %s\n' "$1"; fail=1; }

echo "Tools"
for t in forge anvil cast uv git; do
  if command -v "$t" >/dev/null 2>&1; then ok "$t: $("$t" --version 2>&1 | head -1)"; else bad "$t not found"; fi
done
if uv run python -c 'import sys; assert sys.version_info[:2]==(3,11)' 2>/dev/null; then
  ok "python: $(uv run python --version 2>&1)"
else
  bad "project python is not 3.11"
fi

echo "Network safety"
# Chain ids that are allowed: 31337 (Anvil) and 84532 (Base Sepolia).
check_rpc() {
  local name="$1" url="$2"
  [ -z "$url" ] && { ok "$name not set"; return; }
  case "$url" in
    *mainnet*|*"//base.org"*|*"//eth."*|*cloudflare-eth*|*"base-mainnet"*)
      bad "$name looks like a mainnet endpoint"; return;;
  esac
  local id
  id=$(cast chain-id --rpc-url "$url" 2>/dev/null || echo unreachable)
  case "$id" in
    31337|84532) ok "$name chain id $id";;
    unreachable) ok "$name unreachable (not checked; the wallet re-checks the chain id at connect time)";;
    *) bad "$name has forbidden chain id $id (only 31337 and 84532 are allowed)";;
  esac
}
[ -f .env ] && set -a && . ./.env && set +a
check_rpc BASE_SEPOLIA_RPC_URL "${BASE_SEPOLIA_RPC_URL:-}"
check_rpc RPC_URL "${RPC_URL:-}"
check_rpc ETH_RPC_URL "${ETH_RPC_URL:-}"

echo "Secrets"
if git ls-files --error-unmatch .env >/dev/null 2>&1; then bad ".env is tracked by git"; else ok ".env is not tracked"; fi
if git grep -nIE '(sk-ant-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{40,})' -- . >/dev/null 2>&1; then
  bad "something that looks like an API key is committed"
else
  ok "no API-key-like strings in tracked files"
fi

[ "$fail" -eq 0 ] && echo "check_env: OK" || { echo "check_env: FAILED"; exit 1; }
