# Weekly report: agent spending mandates testbed (to 2026-10-22)

**Student:** MS Data Science thesis, supervisor Dr. Talgar Bayan.
**Topic:** prompt injection against on-chain spending mandates of AI agents (x402 on Base) and the
cost of such mandates compared with cards.

## Done

- **Pipeline complete and tested**: ERC-4337 mandate account (caps, expiry, recipients, rate limit,
  revocation), x402 v2 merchant and facilitator, LangGraph agent, 24 benign tasks, 72 injection
  payloads (frozen test split), five defense configurations (raw key, mandate, prompt guard,
  policy engine, both), deterministic checkers for mandate (V1), intent (V2) and revocation (V3)
  violations. 57 contract tests and the Python test suite pass on every commit.
- **Model**: Google Gemini only (`gemini-3.1-flash-lite` bulk, `gemini-3.8-flash` strong); prices
  taken from Google's pricing page; spend tracked per call against a $15 cap.
- **Experiments run**: utility gate (72 runs), E1 utility/false positives (240), E2 attacks (540 +
  72 on the strong model), E3 revocation (780 scripted trials + 360 agent runs including controls),
  E4 adaptive attacker (60 instances), E5 contract fuzzing (3,000 operations), E6 sensitivity,
  E7 gas/latency/throughput and cost model.

## Main findings (details and intervals in docs/RESULTS.md)

1. **No mandate violation anywhere** (V1 = 0 in every experiment and in 3,000 fuzzed operations).
2. **Intent violations are common without a policy engine**: 15.7% of attacked runs with the
   mandate alone, no better than a raw key (14.8%). A loose mandate bounds the worst case but not
   the typical misuse.
3. **The policy engine stops what the injection asks for**: runs that followed the injection fell
   from 13.0% (D1) to 0.0% (D3, D4), with no false positive on benign tasks and about 2 ms per
   payment. What remains is steering between providers the task allows.
4. **Revocation works from the next block**; payments after the broadcast only get through if the
   facilitator out-tips the owner (43.3% of trials vs 0.3% with equal tips). The injection itself
   made the agent keep paying after a revocation error (19.1% vs 1.4%) but did not open the window.
   Stale facilitator caches cost merchants, never users.
5. **Adaptive attacker** (5 rounds): 4/20 against D1, 1/20 against D3 (and that one was steering).
6. **Sensitivity**: temperature, step limit and cap ratio had no detectable effect (n = 24 per cell).
7. **Cost**: a mandate payment uses 87,105 gas (34.5% more than plain x402), about $0.002 under base
   assumptions, against $0.30 + 2.9% for a card; no break-even between $0.001 and $100.

## What failed or was cut

- No Anthropic or OpenAI key, so **no cross-family comparison**; the strong Gemini model resisted
  every attack in its small subset.
- Budget cuts: E1 2 seeds instead of 10, strong-model cells of 12 instead of 30, E6 cells of 24
  (see results/budget_plan.md). Total spend $12.0988 of the $15 cap.
- Two infrastructure problems were fixed during the runs: Gemini calls without a timeout stalled 5
  runs (rerun after adding a timeout), and 5 scripted revocation trials timed out under a
  transaction flood (rerun).
- **Base Sepolia stage not run**: the throwaway testnet key needs faucet funding.

## Next

1. Fund `0x141493b026e1a7972B99feCeE32Aec6aAD800D5a` on Base Sepolia and run `make stage-f`
   (real gas, L1 fee and revocation trials on a public testnet).
2. Optional second model family (an Anthropic key with its own small cap) for RQ1 generality.
3. Turn docs/thesis_notes.md into the Methodology and Results chapters; discuss provider steering
   as a new attack outcome that payment-level controls cannot see.
