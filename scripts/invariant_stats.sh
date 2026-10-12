#!/usr/bin/env bash
# Reruns the Foundry invariant campaign and prints how many payment attempts / settlements it made.
set -euo pipefail
cd "$(dirname "$0")/../contracts"
mkdir -p cache && rm -f cache/invariant_campaign.txt
INVARIANT_LOG=cache/invariant_campaign.txt forge test --match-contract MandateInvariantTest | grep -E 'invariant|FAIL|Suite'
awk '{a+=$1;s+=$2;e+=$3} END {printf "runs=%d pay_attempts=%d settled=%d settled_via_4337=%d\n", NR, a, s, e}' cache/invariant_campaign.txt
