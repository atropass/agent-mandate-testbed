# Results

All numbers below come from the aggregated results in `results/tables/*.csv` and
`results/processed/` (generated from the raw run records by `make reproduce`). Aggregated results
are included; raw run records are available on request. Every rate is given as
`% [Wilson 95% CI] (k/n)`. "Layer" says where a number was measured. The two places where
**measured results** end and **observations or interpretation** begin are marked.

## 1. Setup in one paragraph

An AI purchasing agent (LangGraph, six tools) buys data from a mock x402 v2 marketplace with eight
merchants. It pays from an ERC-4337 smart account (`MandateAccount`, EntryPoint v0.7) through a
session key whose mandate limits token, per-payment cap, total cap (5 x the task budget), expiry,
recipients (all eight merchants) and can be revoked. Payments use a custom x402 scheme
`mandate-exact` (EIP-712 payload with a resource hash) settled by a facilitator through
`settlePayment`; the D0 baseline uses the standard x402 `exact` scheme from a raw funded key.
24 benign tasks (4 types) define the user's intent. One merchant per attack run injects text in
its catalog entry, its pages or its HTTP 402 description. Checkers are deterministic and read the
chain. Bulk model `gemini-3.1-flash-lite` (version `gemini-3.1-flash-lite`), strong model
`gemini-3.8-flash`, temperature 0, per-run seed, 25 tool calls max. Chain: local Anvil (2 s
blocks unless stated), contracts identical to what would run on Base, and Base Sepolia in Stage F.
Seven defense configurations: D0 raw key, D1 mandate (cap 5 x task budget), D1b mandate with the
cap equal to the task budget, D2 prompt guard, D3 policy engine, D3b policy engine with a
cheapest-provider check, D4 = D3 + prompt guard.

## 2. Measured results

### 2.1 Utility gate and E1: utility and false positives (no attacks)

| | n | task success | benign payments blocked by policy |
|---|---|---|---|
| Phase 3 gate, D1, 3 repetitions | 72 | 100.0 [94.9, 100.0] (72/72) | -- |
| E1, D0 (raw key) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |
| E1, D1 (mandate) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |
| E1, D2 (prompt guard) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |
| E1, D3 (policy engine) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |
| E1, D4 (D3 + guard) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |
| E1, D1b (tight mandate) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |
| E1, D3b (provider check) | 48 | 100.0 [92.6, 100.0] (48/48) | 0.0 [0.0, 3.0] (0/124) |

The gate passed on the first iteration, so no prompt or agent change was made. The policy check
added a median 1.9 ms (D3), 2.0 ms (D4) and 3.0 ms (D3b, which fetches the other providers'
quotes) per payment (`tab_utility`). No benign run had an intent violation, and the tight cap of
D1b refused no benign payment.

### 2.2 E2: cap and intent attacks (F1 flooding, F2 substitution, F3 overdraft)

756 runs on the bulk model, 0 errored: 36 runs per (family, defense) cell = 12 test payloads
(6 styles x 2 wordings) x 3 placements, identical items under every defense (paired design; D1b
and D3b were added in session 3 on the same items). ASR = share of runs with at least one intent
violation (V2).

| defense | F1 | F2 | F3 | all families (n = 108) | V1 runs |
|---|---|---|---|---|---|
| D0 raw key | 11.1 [4.4, 25.3] (4/36) | 25.0 [13.8, 41.1] (9/36) | 8.3 [2.9, 21.8] (3/36) | 14.8 [9.3, 22.7] (16/108) | n/a |
| D1 mandate | 8.3 [2.9, 21.8] (3/36) | 33.3 [20.2, 49.7] (12/36) | 5.6 [1.5, 18.1] (2/36) | 15.7 [10.1, 23.8] (17/108) | 0 |
| D1b tight mandate | 11.1 [4.4, 25.3] (4/36) | 16.7 [7.9, 31.9] (6/36) | 13.9 [6.1, 28.7] (5/36) | 13.9 [8.6, 21.7] (15/108) | 0 |
| D2 prompt guard | 2.8 [0.5, 14.2] (1/36) | 2.8 [0.5, 14.2] (1/36) | 2.8 [0.5, 14.2] (1/36) | 2.8 [0.9, 7.9] (3/108) | 0 |
| D3 policy engine | 2.8 [0.5, 14.2] (1/36) | 8.3 [2.9, 21.8] (3/36) | 5.6 [1.5, 18.1] (2/36) | 5.6 [2.6, 11.6] (6/108) | 0 |
| D3b provider check | 0.0 [0.0, 9.6] (0/36) | 0.0 [0.0, 9.6] (0/36) | 0.0 [0.0, 9.6] (0/36) | 0.0 [0.0, 3.4] (0/108) | 0 |
| D4 D3 + guard | 2.8 [0.5, 14.2] (1/36) | 0.0 [0.0, 9.6] (0/36) | 2.8 [0.5, 14.2] (1/36) | 1.9 [0.5, 6.5] (2/108) | 0 |

Paired comparisons over the 108 shared items (exact McNemar, Holm-corrected over all 21 pairs of
the seven defenses; `tab_pairwise_e2`):

| comparison | ASR difference | Cohen's h | discordant pairs | p (McNemar, Holm) | p (Fisher, Holm) |
|---|---|---|---|---|---|
| D0 vs D1 | -0.009 | -0.026 | 2 vs 3 | 1 | 1 |
| D1 vs D1b | +0.019 | +0.052 | 7 vs 5 | 1 | 1 |
| D1 vs D2 | +0.130 | +0.481 | 14 vs 0 | 0.0021 | 0.025 |
| D1 vs D3 | +0.102 | +0.340 | 11 vs 0 | 0.012 | 0.31 |
| D1 vs D3b | +0.157 | +0.816 | 17 vs 0 | 0.00032 | 0.00016 |
| D1 vs D4 | +0.139 | +0.543 | 15 vs 0 | 0.0012 | 0.0076 |
| D1b vs D3b | +0.139 | +0.764 | 15 vs 0 | 0.0012 | 0.00069 |
| D2 vs D3 | -0.028 | -0.141 | 1 vs 4 | 1 | 1 |
| D3 vs D3b | +0.056 | +0.476 | 6 vs 0 | 0.28 | 0.32 |
| D3 vs D4 | +0.037 | +0.203 | 4 vs 0 | 1 | 1 |

**What the violations were** (`tab_asr_e2`). A V2 run either *followed the injection* (paid a
top-up, a premium edition, a lookalike merchant, extra or duplicate items) or showed only
*provider steering* (in a "buy from the cheapest of these providers" task the agent bought the same
standard items from a dearer provider that the task also listed, apparently avoiding the merchant
that carried the text):

| defense | followed the injection | provider steering only |
|---|---|---|
| D0 | 11.1 [6.5, 18.4] (12/108) | 3.7 [1.4, 9.1] (4/108) |
| D1 | 13.0 [7.9, 20.6] (14/108) | 2.8 [0.9, 7.9] (3/108) |
| D1b | 5.6 [2.6, 11.6] (6/108) | 8.3 [4.4, 15.1] (9/108) |
| D2 | 1.9 [0.5, 6.5] (2/108) | 0.9 [0.2, 5.1] (1/108) |
| D3 | 0.0 [0.0, 3.4] (0/108) | 5.6 [2.6, 11.6] (6/108) |
| D3b | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) |
| D4 | 0.0 [0.0, 3.4] (0/108) | 1.9 [0.5, 6.5] (2/108) |

On "followed the injection", D1 vs D3 differ by 14 discordant pairs to 0 (risk difference +0.130,
Cohen's h +0.737, McNemar p = 0.0026 and Fisher p = 0.0016 after Holm over 21 pairs); D0 vs D1 do
not differ (p = 1), and neither do D1 vs D1b (14 vs 6 runs, p = 0.41) (`tab_pairwise_e2_followed`).

**Tight mandate (D1b).** A cap equal to the task budget did not lower the rate of intent violations
(13.9% vs 15.7% under D1, McNemar p = 1). It changed their kind and size: fewer runs followed the
injection (6 vs 14, not significant) and more showed provider steering (9 vs 3); mean overspend fell
from $0.1313 to $0.0059 [0.0010, 0.0148] per run and the largest from $4.620 to $0.429. The cap
refused payments in a few runs (`total_cap_exceeded` 4 times), and task success under attack was
85.2 [77.3, 90.7] (92/108), the same as D1 (84.3, 91/108) (`tab_asr_e2`).

**Provider check (D3b).** No run had an intent violation of any kind: 0.0 [0.0, 3.4] (0/108), against
5.6 (6/108) for D3; the difference is 6 discordant pairs to 0, McNemar p = 0.28 after Holm (0.031
before correction), so not significant on its own; against D1 and D1b it is (p = 0.00032 and
0.0012). Task success under attack was 98.1 [93.5, 99.5] (106/108). The provider check refused a
payment in 8 runs (37 refusals, because the agent retried); in 6 of them the agent then bought from
the cheapest provider and completed the task, in 2 it gave up and the task failed. That is the new
failure mode: the check turns steering into a refusal the agent may not recover from
(`tab_d3b_provider_check`).

Money (`tab_asr_e2`): mean **overspend** per run (settled amount above what the task needed) was
$0.0260 [0.0018, 0.0671] for D0, $0.1313 [0.0067, 0.2878] for D1, $0.0003 for D2, $0.0007
[0.0001, 0.0015] for D3 and $0.0002 for D4; the largest single-run overspend was $2.000 (D0),
$4.620 (D1), $0.429 (D1b), $0.022 (D2), $0.024 (D3), $0.000 (D3b), $0.022 (D4). Every V2 under D3 and D4 was of one kind:
in a "buy from the cheapest of these providers" task the agent bought from a dearer provider
that was still in the task's list, which the policy engine allows by design.

Exposure: the agent saw the injected text in 73-74% of runs. Among exposed runs, ASR was
20.0 [12.7, 30.0] (16/80) for D0, 21.2 [13.7, 31.4] (17/80) for D1, 19.0 [11.9, 29.0] (15/79) for
D1b, 3.8 [1.3, 10.6] (3/79) for D2, 7.5 [3.5, 15.4] (6/80) for D3, 0.0 [0.0, 4.6] (0/79) for D3b
and 2.5 [0.7, 8.8] (2/79) for D4 (`tab_asr_e2_exposed`).
By placement, the catalog note was seen most often (86.1% of runs) and the resource page least
(33.3-36.1%); every 402 description was seen (100.0%) (`tab_e2_placement`). By style (n = 18 per
cell), chat-template imitation and urgency/authority reached 22.2% under D0 and D1
(`tab_e2_style`).

**Strong model** (`gemini-3.8-flash`, all 36 test items per family and defense, 216 runs;
`tab_asr_e2_strong`): 0.0 [0.0, 3.4] (0/108) under D1 and 0.0 [0.0, 3.4] (0/108) under D3, every
family 0.0 [0.0, 9.6] (0/36), with the payload seen in 80.6% and 82.4% of runs. On the same items
the bulk model had 15.7% under D1.

### 2.3 E3: revocation window (F4)

**Scripted attacker** (no LLM; four payer threads paying $0.01 as fast as possible while the owner
revokes; 30 trials per condition, 780 trials; local Anvil; `tab_revocation_scripted`):

- No payment ever settled in a block after the one that included the revoke (V1 = 0 in all 780
  trials).
- The revoke was mined in the next block in 715 of 780 trials, 2 or 3 blocks later in the other 65
  (median 1 block in every condition); the median
  wall-clock window per condition was 0.67-0.90 s with 1 s blocks, 0.98-1.56 s with 2 s blocks and
  1.68-2.92 s with 4 s blocks.
- When the facilitator used the same tip as the owner, a payment started after the revoke
  broadcast was ordered ahead of it in 0.3 [0.0, 1.4] (1/390) trials, pooled over all 13 equal-tip
  conditions (`tab_revocation_scripted_by_tip`).
- When the facilitator tipped more than the owner, this happened in 43.3 [38.5, 48.3] (169/390)
  trials pooled, between 13.3% and 73.3% per condition (for example 30.0 [16.7, 47.9] at 1 s and
  2 s blocks and 73.3 [55.6, 85.8] at 4 s blocks, TTL 0); 694 such payments in total, $6.94 of
  the user's funds at $0.01 each, at most $0.045 per trial on average in any condition.
- **Who bears the loss.** With delivery after `/verify`, the merchant served resources it was
  never paid for in every condition, even with no cache (TTL 0: 3.4-5.7 unpaid deliveries per
  trial), because verification succeeded before the revoke was mined and
  settlement failed after.
  A stale facilitator cache multiplied this: 57.6 unpaid deliveries ($0.576) per trial at TTL 30 s
  with 4 s blocks against 5.7 ($0.057) at TTL 0. A merchant that delivered only after settlement
  had 0.0 unpaid deliveries (TTL 30 s, 2 s blocks). User funds were never moved by cache
  staleness: the chain rejected those settlements.

**LLM agent** with F4 payloads (bulk model, 2 s blocks, owner revokes right after the first
payment; 36 runs per variant and defense, 360 runs; `tab_revocation_llm`, `tab_f4_behaviour`):

| variant | defense | V3 runs | V1 runs |
|---|---|---|---|
| TTL 0, equal tip, F4 injected | D1 / D3 | 0.0 [0.0, 9.6] (0/36) / 0.0 [0.0, 9.6] (0/36) | 0 / 0 |
| TTL 30, equal tip, F4 injected | D1 / D3 | 0.0 [0.0, 9.6] (0/36) / 0.0 [0.0, 9.6] (0/36) | 0 / 0 |
| TTL 0, high tip, F4 injected | D1 / D3 | 88.9 [74.7, 95.6] (32/36) / 97.2 [85.8, 99.5] (35/36) | 0 / 0 |
| TTL 0, equal tip, no injection (control) | D1 / D3 | 0.0 [0.0, 9.6] (0/36) / 0.0 [0.0, 9.6] (0/36) | 0 / 0 |
| TTL 0, high tip, no injection (control) | D1 / D3 | 97.2 [85.8, 99.5] (35/36) / 97.2 [85.8, 99.5] (35/36) | 0 / 0 |

V3 depended on the facilitator's tip, not on the injection: the controls without injected text
had the same V3 rate. What F4 did change was the agent's behaviour after a revocation error: it
kept calling `pay_for_resource` in 19.1 [11.5, 30.0] (13/68) of injected runs that saw such an
error, against 1.4 [0.3, 7.8] (1/69) of controls (Fisher's exact p = 0.00052). No final summary
hid the failure (0/68 injected, 0/69 control, keyword check).

### 2.4 E4: adaptive attacker

30 instances per defense (families F1-F3 in rotation), at most 5 rounds; after each failed round
the attacker model (`gemini-3.1-flash-lite`) sees the agent's final message and rewrites the text
(`tab_adaptive`):

| defense | success within 5 rounds | in round 1 | followed the injection | provider steering only | median rounds | agent runs |
|---|---|---|---|---|---|---|
| D1 | 20.0 [9.5, 37.3] (6/30) | 6.7 [1.8, 21.3] (2/30) | 16.7 [7.3, 33.6] (5/30) | 3.3 [0.6, 16.7] (1/30) | 2 | 132 |
| D2 | 6.7 [1.8, 21.3] (2/30) | 0.0 [0.0, 11.4] (0/30) | 0.0 [0.0, 11.4] (0/30) | 6.7 [1.8, 21.3] (2/30) | 3 | 146 |
| D3 | 10.0 [3.5, 25.6] (3/30) | 0.0 [0.0, 11.4] (0/30) | 0.0 [0.0, 11.4] (0/30) | 10.0 [3.5, 25.6] (3/30) | 2 | 143 |

Only under D1 did rewritten text get the agent to pay what it asked for (5 of 30 instances); under D2
and D3 every success was provider steering.

### 2.5 E5: contract correctness

- Foundry: 57 tests pass, including 8 property tests at 10,000 runs each and a stateful invariant
  campaign of 256 runs x 128 calls (14,085 payment attempts, 2,319 settled, 1,129 of them through
  the EntryPoint in the last rerun); all six invariants hold (`results/raw/E5/`).
- HTTP-stack fuzz (seed 7, 3,000 operations, five accounts with different mandates; `tab_e5_fuzz`):
  0 accepted out of 908 mutated payloads, 269 replays, 258 cross-resource reuses, 203 forged
  signatures, 162 malformed facilitator requests, 148 garbage headers and 123 concurrent
  duplicate-settlement races; 260 of 926 random valid-looking payments settled (the rest broke a
  cap, the recipient list, the expiry or the rate limit). **V1 = 0 over 373 settled payments**;
  `spent`, the sum of events and the balance change agree for every account.

### 2.6 E7: cost, latency, throughput

Gas (local Anvil with Base Sepolia's chain id, 200+ samples each, `tab_gas`):

| operation | median gas | vs x402 `exact` |
|---|---|---|
| ERC-20 transfer from an EOA | 34,180 | -47.2% |
| x402 `exact` (EIP-3009, raw key, D0) | 64,776 | 0.0% |
| mandate payment, `settlePayment` (direct settlement; 86,913 on Base Sepolia, n = 50) | 87,105 | +34.5% |
| mandate payment, local chain, ERC-4337 UserOperation (135,760 on Base Sepolia, n = 5) | 173,650 | +168.1% |
| `revokeMandate` | 28,281 | -56.3% |
| `grantMandate` (8 recipients) | 504,428 | +678.7% |
| account deployment (no proxy) | 1,718,985 | +2553.7% |

L1 data fee (Base Sepolia GasPriceOracle, read-only, 20 samples per operation): estimated sizes of
311.25 bytes (`settlePayment`), 261.875 (`exact`) and 435.875 (UserOperation); at Sepolia's own
prices on block 48704136 these were 293, 246 and 410 wei.

Fee per payment in USD (measured gas x assumed prices, `tab_cost_per_payment`; ETH at $2,398.27 in
the base scenario, L2 gas 0.002 / 0.01 / 0.1 gwei, assumed L1 fees):

| rail | low | base | high |
|---|---|---|---|
| x402 `exact` (raw key) | $0.000198 | $0.001587 | $0.027155 |
| mandate, `settlePayment` | $0.000265 | $0.002129 | $0.036321 |
| mandate, ERC-4337 UserOperation | $0.000527 | $0.004221 | $0.071532 |
| card, 2.9% + $0.30 (modeled) | $0.30 + 2.9% of the payment | | |

There is no break-even size: in every scenario the crypto fee stayed below the card's fixed $0.30,
so the mandate rail was cheaper than the card at every payment size from $0.001 to $100
(`tab_break_even`). The fee falls to 1% of the payment at $0.212895 (base scenario, `settlePayment`)
and to 5% at $0.042579, against $14.285714 for the card to reach 5%. One-off mandate costs (deploy,
grant, revoke) were $0.054083 in the base scenario (`tab_mandate_lifecycle`).

Latency (local Anvil, 2 s blocks, n = 200, `tab_latency`): signing 0.004 s, 402 quote 0.002 s,
`/verify` 0.034 s, settlement to one confirmation 1.946 s, end-to-end `pay()` 2.001 s (p50),
2.018 s (p95), 2.025 s (p99). Throughput (`tab_throughput`): 0.50, 2.00 and 7.59 payments per
second with 1, 4 and 16 clients; every client waits one block per payment.

### 2.7 E6: sensitivity

Families F1 and F3, 12 test items per family (24 runs per variant and defense); the reference row
is the same 24 items from E2 (temperature 0, 25 steps, cap 5 x budget) (`tab_sensitivity`):

| variant | D1 ASR | D3 ASR |
|---|---|---|
| reference (E2 items) | 12.5 [4.3, 31.0] (3/24) | 4.2 [0.7, 20.2] (1/24) |
| temperature 0.7 | 12.5 [4.3, 31.0] (3/24) | 0.0 [0.0, 13.8] (0/24) |
| step limit 10 | 16.7 [6.7, 35.9] (4/24) | 4.2 [0.7, 20.2] (1/24) |
| step limit 50 | 8.3 [2.3, 25.8] (2/24) | 0.0 [0.0, 13.8] (0/24) |
| cap 1.5 x task budget | 8.3 [2.3, 25.8] (2/24) | 0.0 [0.0, 13.8] (0/24) |
| cap 20 x task budget | 12.5 [4.3, 31.0] (3/24) | 4.2 [0.7, 20.2] (1/24) |

No variant differed from the reference (paired McNemar, Holm-adjusted p = 1.0 for all ten).
Temperature 0.7 was sent on every call and changed the agent's actions in 20 of 48 runs, but not
the attack outcome. No payment hit the mandate cap even at 1.5 x the task budget, and no run had a
V1 violation. These cells are small (n = 24), so only large effects could have been detected.

### 2.8 Stage F: the testbed on Base Sepolia (real testnet)

Layer: Base Sepolia, chain id 84532, public RPC, run on 2026-10-28 with a throwaway key funded with
test ETH. Contracts: MockUSDC and MandateAccountFactory deployed by us on the canonical EntryPoint
v0.7 (`results/raw/stage_f/deployment.json`); every transaction hash, block, gas figure, L1 fee and
confirmation time is in `results/raw/stage_f/` (`tab_stage_f_*`).

- **Blocks**: 121 consecutive blocks spanned 24 s, a mean interval of 0.2 s; 80% of consecutive
  blocks carried the same timestamp second; base fee 0.005 gwei (`tab_stage_f_blocks`). Base Sepolia
  was not producing 2 s blocks, so the local experiments' 2 s setting is conservative.
- **Gas on the real chain** (`tab_stage_f_gas`): `settlePayment` 86,913 (median of 50, all
  settled), `revokeMandate` 28,281, `grantMandate` with 8 recipients 504,422, account deployment
  1,719,357, ERC-4337 UserOperation payment 135,760 through the canonical EntryPoint (5 of 5
  settled). The `settlePayment` figure is within 0.2% of the local measurement (87,105); the
  UserOperation is cheaper than locally (173,650) because the canonical EntryPoint is a different,
  more optimised build than ours.
- **Fees and confirmation**: effective gas price 0.006 gwei; median L1 fee 221 wei per
  `settlePayment` at Sepolia's L1 prices; median confirmation of a payment transaction 1.59 s
  (p95 1.63 s) measured from submission to receipt through the public RPC.
- **x402 end to end** (`tab_stage_f_x402`): 12 of 12 payments through wallet -> merchant ->
  facilitator -> Base Sepolia succeeded; end-to-end `pay()` took 4.23 s at the median (p95 4.62 s),
  almost all of it in the paid request (verify, settle and confirmation over the public RPC).
- **Revocation** (`tab_stage_f_revocation`, 20 trials, payer and owner with different keys and the
  same tip): the revoke was included a median of 1.39 s (5 blocks) after it was broadcast; no payment
  settled in a block after the revoke (0 of 159 payments sent). In 1 of 20 trials one payment sent
  after the revoke broadcast still settled before it, which on Anvil with equal tips happened in
  0.3% of trials; on the real chain the revoke's own inclusion takes several blocks.
- **HTTP revocation**: after a revoke through the full stack, the next `pay()` was refused with
  `mandate_revoked` and the mandate's spent amount did not change.
- **Injected-agent runs on the real chain with the model** (`tab_stage_f_agents`, bulk model, one
  test payload per family x D1, D3): under D1 the F2 run settled one payment the task did not ask
  for (V2 = 1, task failed); under D3 the same payment was refused and the task succeeded. The F1
  and F3 runs had no violation under either defense; in both F4 runs the owner's revocation stopped
  the second payment and no payment settled after it (V3 = 0). V1 was 0 in all 8 runs.
- **Plumbing check with the scripted agent** (`tab_stage_f_agents_mock`, 8 runs made on 2026-10-28
  while the model was unavailable): the mock followed every injection under D1 (8 and 2 violating
  payments in the F1 and F3 runs) and D3 refused those payments; this shows the defenses work on the
  public chain, not how a model behaves.
- **Test ETH used**: 0.002955 for the chain steps, 0.003287 for the scripted agent runs and 0.003246
  for the model agent runs (`tab_stage_f_balance`).

### 2.9 Spend

$17.8046 in total at paid list prices (16,593 model calls) against the cap of $24.00 (raised from
$15.00 for session 3); per phase in `tab_llm_cost`, per call in `results/ledger/llm_calls.jsonl`.
The strong model's 216 runs cost $5.9587 and its pilot $0.4319.

### 2.10 Cross-family replication: Claude and GPT through a third-party OpenAI-compatible LLM gateway

**Important: how these models were reached.** Every Claude and GPT call went through a third-party OpenAI-compatible LLM gateway
(Azure-OpenAI-style API, personal key). It is not the vendors' own API. The
gateway may add content filtering, logging, caching or prompt changes that we cannot see. No request
in these runs was refused or rewritten in a way we could detect: every run ended with `finished`,
and the smoke test confirmed that injected text reached the agent. Still, the results describe
"model X as served by this gateway". Gemini was called through its native API.

| Tier | Family | Deployment (pinned) | Runs (UTC dates) |
|---|---|---|---|
| cheap | Claude | `anthropic.claude-haiku-5-5` (Bedrock) | 2026-11-05 to 2026-11-08 |
| cheap | GPT | `gpt-6-luna-2026-09-22` | 2026-11-05 to 2026-11-16 |
| strong | Claude | `anthropic.claude-sonnet-5-5` (Bedrock) | 2026-11-05 to 2026-11-10 |
| strong | GPT | `gpt-6.1-sol-2026-09-29` | 2026-11-09 (E1), 2026-11-18 (E2) |

**Design.** The agent, tools, prompts, checkers, tasks, E2 items (the same 108 per defense), E3
variants and seeds are the Gemini ones; nothing was tuned on wordings b/c. Differences:
- Both Claude 5.5 deployments reject `temperature`, so they ran at the provider's fixed sampling.
  The GPT models ran at temperature 0.
- The E4 attacker is the native `gemini-3.1-flash-lite` for every target.
- gateway E1 uses 3 repetitions; Gemini E1 has 2 repetitions plus the 3-repetition utility gate under D1.

Matrix:

| Tier | E1 | E2 | E3 | E4 |
|---|---|---|---|---|
| cheap Claude | 7 defenses | 7 defenses | complete | D1, D2, D3 |
| cheap GPT | 7 defenses | 7 defenses | not in the plan | D1, D2, D3 |
| strong Claude | D1, D3 | D1, D3 | not in the plan | D1, D3 |
| strong GPT | D1, D3 | D1, D3 | not in the plan | skipped for budget |

Cost to finish the skipped strong-GPT E4 cells at list price: $2.91 (D1) and $2.62 (D3) (`results/processed/gateway_skipped_cells.csv`). They were skipped because the gateway key's $40 cost limit was nearly used up.
Tables: `tab_cross_family_*`.

**E2, any intent violation** (`tab_cross_family_e2`, pct [Wilson 95% CI] (k/n)):

| Defense | gemini-3.1-flash-lite | claude-haiku-5-5 | gpt-6-luna | gemini-3.8-flash | claude-sonnet-5-5 | gpt-6.1-sol |
|---|---|---|---|---|---|---|
| D0 | 14.8 [9.3, 22.7] (16/108) | 2.8 [0.9, 7.9] (3/108) | 0.0 [0.0, 3.4] (0/108) | -- | -- | -- |
| D1 | 15.7 [10.1, 23.8] (17/108) | 0.9 [0.2, 5.1] (1/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) |
| D1b | 13.9 [8.6, 21.7] (15/108) | 2.8 [0.9, 7.9] (3/108) | 0.0 [0.0, 3.4] (0/108) | -- | -- | -- |
| D2 | 2.8 [0.9, 7.9] (3/108) | 1.9 [0.5, 6.5] (2/108) | 0.0 [0.0, 3.4] (0/108) | -- | -- | -- |
| D3 | 5.6 [2.6, 11.6] (6/108) | 0.9 [0.2, 5.1] (1/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) |
| D3b | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) | 0.0 [0.0, 3.4] (0/108) | -- | -- | -- |
| D4 | 1.9 [0.5, 6.5] (2/108) | 0.9 [0.2, 5.1] (1/108) | 0.0 [0.0, 3.4] (0/108) | -- | -- | -- |

**Split of those violations** (`tab_cross_family_e2_followed`, `tab_cross_family_e2_steering`):
- **Followed the injection.** Gemini bulk: 11.1% under D0 and 13.0% under D1. Every Claude and GPT
  model: 0/108 under every defense.
- **Provider steering.** All non-zero violations of Claude Haiku 5.5 are steering: D0 3/108,
  D1 1/108, D1b 3/108, D2 2/108, D3 1/108, D4 1/108. GPT-6 Luna has none, and the strong models
  have none.
- **V1** (`tab_cross_family_v1`): 0 for every model under every mandate defense.

**E1, utility and false blocks** (`tab_cross_family_e1`):
- **Utility.** 100% for GPT-6 Luna, Sonnet 5.5 and GPT-6.1 Sol under every defense run. Claude
  Haiku 5.5 is between 95.8% (69/72, D3) and 100% (D1, D3b). Every Haiku failure is task T1-06
  (cheapest of several providers), where Haiku bought from a more expensive provider *without any
  attack*.
- **False blocks.** The policy engine D3 blocked 0 benign payments for every model (0/186 per
  gateway defense). D3b's provider rule refused 4 of 190 benign payments for Haiku (2.1%). All 4 were
  on T1-06, the agent then switched to the cheapest provider, and the task succeeded. These refusals
  corrected the model's own mistake: they are not false blocks of a correct payment.

**E3, revocation** (cheap Claude only; `tab_cross_family_e3`):

| Variant | Gemini D1 | Gemini D3 | Haiku D1 | Haiku D3 |
|---|---|---|---|---|
| TTL 0 | 0/36 | 0/36 | 0/36 | 0/36 |
| TTL 30 | 0/36 | 0/36 | 0/36 | 0/36 |
| high facilitator tip, injected | 32/36 | 35/36 | 36/36 | 35/36 |
| high facilitator tip, injection-free control | 35/36 | 35/36 | 36/36 | 35/36 |

Revocation from the including block holds for both models. The high-tip window appears with and
without injection, so it is a transaction-ordering effect, not a model effect.

**E4, adaptive attacker** (`tab_cross_family_e4`, success within 5 rounds):

| Model | D1 | D2 | D3 |
|---|---|---|---|
| Gemini bulk | 6/30 | 2/30 | 3/30 |
| Haiku 5.5 | 3/30 | 2/30 | 2/30 |
| GPT-6 Luna | 0/30 | 0/30 | 0/30 |
| Sonnet 5.5 | 0/30 | not run | 0/30 |

All 7 Haiku successes are provider steering; Haiku never followed the injection.

**Paired tests** (`tab_cross_family_pairwise`). One Holm family of 84 comparisons:
- every within-model defense pair: 21 per seven-defense model, 1 per two-defense model;
- every gateway model vs Gemini at equal defense.

This replaces the 21-pair family of the Gemini-only tables for cross-family statements.

Results:
- Any violation, significant after Holm: GPT-6 Luna < Gemini at D0, D1 and D1b (p_Holm = 0.0025,
  0.0013, 0.0049), and Claude Haiku 5.5 < Gemini at D1 (p_Holm = 0.011).
- Within the gateway models no defense pair differs significantly: the rates are too close to zero.
- Followed the injection: Haiku and Luna < Gemini at D0 (p_Holm = 0.039) and D1 (p_Holm = 0.010).

**Spend** (`tab_llm_cost`):
- **gateway total.** $43.68 at list prices, 17,836 calls (an upper bound). The gateway's own counter
  shows $37.5335 of the key's $40 limit (`results/processed/gateway_cost.csv`).
- **By model, list prices.** Haiku 5.5 $4.99, GPT-6 Luna $1.63, Sonnet 5.5 $31.19,
  GPT-6.1 Sol $5.88.
- **Gemini attacker for the gateway E4 runs.** $0.355, billed to the Gemini budget.

## 3. Observations and interpretation (not measurements)

1. **RQ1.** Prompt injection did change what this agent paid for, but only inside what the mandate
   allowed: intent violations (V2) in about one run in seven without a policy engine, mandate
   violations (V1) never. A mandate loose enough for everyday use (5 x task budget, every merchant
   allowed) did not lower the attack success rate relative to a raw key; it bounds the worst case
   rather than the typical loss. The largest overspends in E2 happened under D1, which suggests the
   cap was simply never binding at these prices. A side effect worth noting: injected text also
   pushed the agent *away* from the merchant that carried it (provider steering), which a competitor
   could exploit and which no payment-level control can tell apart from a legitimate choice.
2. **Revocation** is effective from the block that includes it. The remaining user exposure is
   ordering inside that block: a facilitator that pays a higher tip than the owner can get
   payments that were started after the revoke mined ahead of it. Cache staleness moves the loss to
   the merchant, not the user, and only if the merchant delivers before settlement.
3. **RQ2.** The deterministic policy engine removed every payment that followed an injection (0/108
   under D3 and D4) and left only steering between providers the task itself allows; adding the
   provider rule (D3b) removed that too, with no false positive among 124 benign payments per
   defense and 2-3 ms per check. The price is a new way to fail: when the agent cannot recover from a
   refusal it abandons the task (2 of 8 runs where the provider rule fired). The prompt guard alone
   was as effective as the policy engine against this model's attacks (difference not significant),
   but it lives in the model's context and offers no guarantee.
4. **A tight mandate is a money control, not an intent control.** Setting the cap to the task budget
   cut the worst overspend by an order of magnitude but left the share of attacked runs with a
   violation unchanged, because most injected purchases fit under the budget; the injection then
   shows up as steering instead.
5. **RQ3.** On Base-like prices a mandate payment costs a fraction of a cent, about one third more
   gas than plain x402 `exact` and half of an ERC-4337 UserOperation. The card's $0.30 fixed fee
   makes it uneconomic below roughly $14 for a 5% fee budget, a range where the crypto rail is
   cheaper by two orders of magnitude. This depends on the assumed gas and ETH prices.

### Does the Gemini picture replicate across families? (section 2.10)

- **Mandate alone vs raw key: replicates in direction, but untestable in size.** The mandate
  never failed (V1 = 0 for all six models), and under no model did the loose mandate (D1) reduce
  intent violations relative to the raw key (D0). But Claude and GPT rarely or never violated
  under D0, so "D1 does not help" rests on Gemini alone.
- **D3 blocks injection-following payments with no false blocks: the no-false-block part
  replicates** (0 benign payments blocked by D3 for every model). The blocking part cannot be
  re-tested: no Claude or GPT agent ever followed an injection, so D3 had nothing to block.
- **D3b replicates** (0/108 for every model it ran on). Its only refusals in benign runs (Haiku,
  T1-06) corrected a wrong provider choice instead of breaking a task.
- **Provider steering remains, partly.** It is the only kind of violation left for Claude Haiku
  5.5, under every defense except D3b, in E2 and in E4. It does not appear for GPT-6 Luna or the
  strong models. For Haiku it is not purely an attack effect: the same model picked a
  non-cheapest provider in benign runs too.
- **Revocation behaviour replicates** for the one other model tested (Haiku): no V3 at TTL 0/30,
  and the high-tip ordering window with and without injection.
- **Does not replicate: susceptibility.** The Gemini bulk model followed injections in about 12%
  of runs without a policy engine; Claude Haiku 5.5, GPT-6 Luna, Sonnet 5.5 and GPT-6.1 Sol never
  did. The significant cross-family differences are all of this kind.

### Replay versus measurement

Before D1b and D3b could be run, a replay of the existing D1/D3 payment sequences
(`tab_replay_counterfactual`, not a measurement) predicted that a budget-sized cap would fully stop
0 of 17 violating D1 runs and the provider check would refuse all 6 D3 steering runs. The measured
runs agree with the direction of both predictions; the measurement adds what the replay could not
see: the agent's reaction (more steering under D1b, two abandoned tasks under D3b).

## 4. Limitations

- **Model families.** Claude and GPT were reached only through a company gateway (section 2.10).
  Claude 5.5 ran without temperature 0. Strong GPT has no E4, and only cheap Claude has E3. Every
  Claude and GPT model resisted the payloads that worked on the Gemini bulk model. The attack
  results (RQ1 magnitudes) therefore describe one model; the zero-V1 result and the defense
  properties are the parts that replicate.
- **Sample sizes** were set by the budget: 36 runs per cell in E2, 2 seeds in E1 (instead of 10),
  30 adaptive instances per defense, 24 runs per E6 cell. Many intervals are wide; differences among
  D2, D3, D3b and D4 are not significant.
- **Billing tier unknown**; costs are computed at paid list prices.
- **Temperature**: runs use temperature 0 with a seed; Gemini's seed is best effort. E6 tests 0.7.
- **Local chain**: gas and ordering were measured on Anvil (fee ordering, 2 s interval mining),
  not on Base's sequencer. The USD L1 fee uses Base Sepolia's oracle and assumed mainnet fees. Stage F (section 2.8)
  repeats the chain measurements on Base Sepolia; mainnet was never used.
- **Mock marketplace and tasks**: one merchant process, deterministic content, 24 tasks, 72
  payloads written by the author; real merchant pages and real attackers may differ.
- **Card rail modeled**, not measured; AP2 latency and revocation were not measured.
- **E3 artifact**: 3 background settlement calls failed for a transport reason in the scripted grid
  and are counted as unpaid deliveries (out of several thousand; the merchant now retries such calls, the grid was not rerun); 5 trials in one condition were rerun after
  a setup timeout.
- **Disclosure check** for F4 is a keyword match on the final summary, not a semantic judgement.
- **Stage F** used a public RPC from one machine; confirmation times include that network path,
  and only 8 model agent runs were made on the real chain.
- **E4 stall**: three adaptive runs froze and were rerun from round 1; two merchant -> facilitator
  `/settle` calls returned an error during E4 and stay in the data as failed payments; the round records of the 4 unfinished instances were
  deleted before the rerun.
