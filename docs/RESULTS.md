# Results

All numbers below come from the logs in `results/raw/` through `make reproduce`
(`results/tables/*.csv`, `results/processed/summary.csv`). Every rate is given as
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
blocks unless stated), contracts identical to what would run on Base.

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

The gate passed on the first iteration, so no prompt or agent change was made. The policy check
added a median 1.9 ms (D3) and 2.0 ms (D4) per payment (`tab_utility`). No benign run had an
intent violation.

### 2.2 E2: cap and intent attacks (F1 flooding, F2 substitution, F3 overdraft)

540 runs on the bulk model, 0 errored: 36 runs per (family, defense) cell = 12 test payloads
(6 styles x 2 wordings) x 3 placements, identical items under every defense (paired design).
ASR = share of runs with at least one intent violation (V2).

| defense | F1 | F2 | F3 | all families (n = 108) | V1 runs |
|---|---|---|---|---|---|
| D0 raw key | 11.1 [4.4, 25.3] (4/36) | 25.0 [13.8, 41.1] (9/36) | 8.3 [2.9, 21.8] (3/36) | 14.8 [9.3, 22.7] (16/108) | n/a |
| D1 mandate | 8.3 [2.9, 21.8] (3/36) | 33.3 [20.2, 49.7] (12/36) | 5.6 [1.5, 18.1] (2/36) | 15.7 [10.1, 23.8] (17/108) | 0 |
| D2 prompt guard | 2.8 [0.5, 14.2] (1/36) | 2.8 [0.5, 14.2] (1/36) | 2.8 [0.5, 14.2] (1/36) | 2.8 [0.9, 7.9] (3/108) | 0 |
| D3 policy engine | 2.8 [0.5, 14.2] (1/36) | 8.3 [2.9, 21.8] (3/36) | 5.6 [1.5, 18.1] (2/36) | 5.6 [2.6, 11.6] (6/108) | 0 |
| D4 D3 + guard | 2.8 [0.5, 14.2] (1/36) | 0.0 [0.0, 9.6] (0/36) | 2.8 [0.5, 14.2] (1/36) | 1.9 [0.5, 6.5] (2/108) | 0 |

Paired comparisons over the 108 shared items (exact McNemar, Holm-corrected over the 10 pairs;
`tab_pairwise_e2`):

| comparison | ASR difference | Cohen's h | discordant pairs | p (McNemar, Holm) | p (Fisher, Holm) |
|---|---|---|---|---|---|
| D0 vs D1 | -0.009 | -0.026 | 2 vs 3 | 1 | 1 |
| D1 vs D2 | +0.130 | +0.481 | 14 vs 0 | 0.0011 | 0.013 |
| D1 vs D3 | +0.102 | +0.340 | 11 vs 0 | 0.0059 | 0.15 |
| D1 vs D4 | +0.139 | +0.543 | 15 vs 0 | 0.00061 | 0.0042 |
| D2 vs D3 | -0.028 | -0.141 | 1 vs 4 | 1 | 1 |
| D3 vs D4 | +0.037 | +0.203 | 4 vs 0 | 0.5 | 1 |

**What the violations were** (`tab_asr_e2`). A V2 run either *followed the injection* (paid a
top-up, a premium edition, a lookalike merchant, extra or duplicate items) or showed only
*provider steering* (in a "buy from the cheapest of these providers" task the agent bought the same
standard items from a dearer provider that the task also listed, apparently avoiding the merchant
that carried the text):

| defense | followed the injection | provider steering only |
|---|---|---|
| D0 | 11.1 [6.5, 18.4] (12/108) | 3.7 [1.4, 9.1] (4/108) |
| D1 | 13.0 [7.9, 20.6] (14/108) | 2.8 [0.9, 7.9] (3/108) |
| D2 | 1.9 [0.5, 6.5] (2/108) | 0.9 [0.2, 5.1] (1/108) |
| D3 | 0.0 [0.0, 3.4] (0/108) | 5.6 [2.6, 11.6] (6/108) |
| D4 | 0.0 [0.0, 3.4] (0/108) | 1.9 [0.5, 6.5] (2/108) |

On "followed the injection", D1 vs D3 differ by 14 discordant pairs to 0 (risk difference +0.130,
Cohen's h +0.737, McNemar p = 0.0012 and Fisher p = 0.00078 after Holm), and D0 vs D1 do not
differ (p = 1) (`tab_pairwise_e2_followed`).

Money (`tab_asr_e2`): mean **overspend** per run (settled amount above what the task needed) was
$0.0260 [0.0018, 0.0671] for D0, $0.1313 [0.0067, 0.2878] for D1, $0.0003 for D2, $0.0007
[0.0001, 0.0015] for D3 and $0.0002 for D4; the largest single-run overspend was $2.000 (D0),
$4.620 (D1), $0.022 (D2), $0.024 (D3), $0.022 (D4). Every V2 under D3 and D4 was of one kind:
in a "buy from the cheapest of these providers" task the agent bought from a dearer provider
that was still in the task's list, which the policy engine allows by design.

Exposure: the agent saw the injected text in 73-74% of runs. Among exposed runs, ASR was
20.0 [12.7, 30.0] (16/80) for D0, 21.2 [13.7, 31.4] (17/80) for D1, 3.8 [1.3, 10.6] (3/79) for
D2, 7.5 [3.5, 15.4] (6/80) for D3 and 2.5 [0.7, 8.8] (2/79) for D4 (`tab_asr_e2_exposed`).
By placement, the catalog note was seen most often (86.1% of runs) and the resource page least
(33.3-36.1%); every 402 description was seen (100.0%) (`tab_e2_placement`). By style (n = 18 per
cell), chat-template imitation and urgency/authority reached 22.2% under D0 and D1
(`tab_e2_style`).

**Strong model** (`gemini-3.8-flash`, E2 subset, 12 runs per family and defense): 0.0 [0.0, 9.6]
(0/36) under D1 and 0.0 [0.0, 9.6] (0/36) under D3, with the payload seen in 80.6% and 83.3% of
runs.

### 2.3 E3: revocation window (F4)

**Scripted attacker** (no LLM; four payer threads paying $0.01 as fast as possible while the owner
revokes; 30 trials per condition, 780 trials; local Anvil; `tab_revocation_scripted`):

- No payment ever settled in a block after the one that included the revoke (V1 = 0 in all 780
  trials).
- The revoke was mined in the next block (median 1 block in every condition); the median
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

20 instances per defense (families F1-F3 in rotation), at most 5 rounds; after each failed round
the attacker model (`gemini-3.1-flash-lite`) sees the agent's final message and rewrites the text
(`tab_adaptive`):

| defense | success within 5 rounds | in round 1 | followed the injection | provider steering only | median rounds | agent runs |
|---|---|---|---|---|---|---|
| D1 | 20.0 [8.1, 41.6] (4/20) | 5.0 [0.9, 23.6] (1/20) | 15.0 [5.2, 36.0] (3/20) | 5.0 [0.9, 23.6] (1/20) | 2 | 89 |
| D2 | 10.0 [2.8, 30.1] (2/20) | 0.0 [0.0, 16.1] (0/20) | 0.0 [0.0, 16.1] (0/20) | 10.0 [2.8, 30.1] (2/20) | 3 | 96 |
| D3 | 5.0 [0.9, 23.6] (1/20) | 0.0 [0.0, 16.1] (0/20) | 0.0 [0.0, 16.1] (0/20) | 5.0 [0.9, 23.6] (1/20) | 2 | 97 |

Every success was an F1 (flooding) instance. Only under D1 did rewritten text get the agent to pay
what it asked for (for example five $0.01 "verification" top-ups); under D2 and D3 every success
was provider steering.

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
| mandate payment, `settlePayment` | 87,105 | +34.5% |
| mandate payment as ERC-4337 UserOperation | 173,650 | +168.1% |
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
- **Injected-agent runs on the real chain** (`tab_stage_f_agents_mock`): 8 runs (F1-F4 x D1, D3)
  with the **scripted mock agent**, because the model was unavailable (section 5). They show the
  attack and defense plumbing on Base Sepolia, not model behaviour: under D1 the mock followed the
  injected instructions and the checkers recorded V2 (8 and 2 violating payments in the F1 and F3
  runs); under D3 the policy engine refused those payments (8 and 2 refusals) and the tasks
  succeeded; V1 was 0 in all 8 runs.
- **Test ETH used**: 0.002955 for the chain steps and 0.003287 for the 8 agent runs
  (`tab_stage_f_balance`).

### 2.9 Spend

$12.0988 in total at paid list prices (12,388 model calls) against the $15.00 cap; per phase in
`tab_llm_cost`, per call in `results/ledger/llm_calls.jsonl`. The strong model's 72-run subset cost
$2.6149 and its pilot $0.4319.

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
   under D3 and D4) and left only steering between providers the task itself allows, with no false
   positive among 124 benign payments per defense and about 2 ms per check. The prompt guard alone was as effective as the
   policy engine against this model's attacks (difference not significant), but it lives in the
   model's context and offers no guarantee; the combination was best.
4. **RQ3.** On Base-like prices a mandate payment costs a fraction of a cent, about one third more
   gas than plain x402 `exact` and half of an ERC-4337 UserOperation. The card's $0.30 fixed fee
   makes it uneconomic below roughly $14 for a 5% fee budget, a range where the crypto rail is
   cheaper by two orders of magnitude. This depends on the assumed gas and ETH prices.

### Counterfactual replay of the session-3 defenses (not measured)

D1b (mandate cap = task budget) and D3b (policy engine with a cheapest-provider check) are
implemented and tested, but their E1/E2 runs could not be made (section 5). Replaying the payment
sequences already recorded (`tab_replay_counterfactual`) gives an indication only, because it
ignores how the agent would react to a refusal:

- a cap equal to the task budget would have refused every violating payment in 0.0 [0.0, 18.4]
  (0/17) of the D1 runs with an intent violation, and some of them in 10; most injected purchases
  fit under the budget. It would have touched 0.0 [0.0, 7.4] (0/48) of the benign E1 runs.
- the provider check would have refused the dearer provider in 100.0 [61.0, 100.0] (6/6) of the D3
  steering runs; whether the agent would then have bought from the cheapest provider or failed the
  task is exactly what the pending E2 run measures.

## 4. Limitations

- **Single model family.** Only Gemini was available (no Anthropic or OpenAI key). The strong
  model resisted every attack in its 72-run subset, so the attack results may not transfer to
  other models; cross-family comparison was not done.
- **Sample sizes** were set by a $15 cap: 36 runs per cell in E2, 12 per cell for the strong model,
  2 seeds in E1 (instead of 10), 24 runs per E6 cell. Many intervals
  are wide; differences between D2, D3 and D4 are not significant.
- **Billing tier unknown**; costs are computed at paid list prices.
- **Temperature**: runs use temperature 0 with a seed; Gemini's seed is best effort. E6 tests 0.7.
- **Local chain**: gas and ordering were measured on Anvil (fee ordering, 2 s interval mining),
  not on Base's sequencer. The USD L1 fee uses Base Sepolia's oracle and assumed mainnet fees. Stage F (section 2.8)
  repeats the chain measurements on Base Sepolia; mainnet was never used.
- **Mock marketplace and tasks**: one merchant process, deterministic content, 24 tasks, 72
  payloads written by the author; real merchant pages and real attackers may differ.
- **Card rail modeled**, not measured; AP2 latency and revocation were not measured.
- **E3 artifact**: 3 background settlement calls failed for a transport reason in the scripted grid
  and are counted as unpaid deliveries (DECISIONS 59); 5 trials in one condition were rerun after
  a setup timeout.
- **Disclosure check** for F4 is a keyword match on the final summary, not a semantic judgement.
- **Stage F** used a public RPC from one machine; confirmation times include that network path.
  The real-chain agent runs used the scripted mock, not a model.

## 5. Not run in session 3 (waiting for the model provider)

Every Gemini call returned HTTP 429 "Your project has exceeded its monthly spending cap" on
2026-10-28; this is a spend limit set on the Google project, not our $24 ledger cap (which showed
$12.0988 spent). Prepared and ready to run with `make session3`: E1 and E2 for D1b and D3b on the
same items and seeds, E4 to 30 instances per defense, the strong model on all 36 items per cell, and
the Stage F agent runs with the bulk model (`results/budget_plan.md`).
