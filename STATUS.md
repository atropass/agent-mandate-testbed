# Status

Last update: 2026-10-28, session 3. **Stopped: waiting for you (Gemini project spending cap).**

## Needed from you

1. **Raise the Gemini project spending cap** in AI Studio (https://ai.studio/spend). Since
   2026-10-28 every Gemini call returns HTTP 429 "Your project has exceeded its monthly spending cap".
   This is the Google project's own limit, not our ledger cap ($24.00, of which $12.0988 is spent).
2. Then run, in this order (the runner refuses any batch that would cross 90% of $24):

   ```
   make session3
   make reproduce
   ```

   `make session3` runs E1 and E2 for D1b and D3b, E4 to 30 instances per defense, the strong model
   on all 36 items per cell, and the Stage F agent runs with the bulk model; estimated $9.06 at list
   prices (`results/budget_plan.md`). The Base Sepolia key still has 0.0108 test ETH, enough for the
   Stage F agent runs.

## TODO

- [x] Budget cap raised to $24 (`harness/configs/budget.yaml`)
- [x] Stage F on Base Sepolia: deploy, 50 direct payments, 20 revocation trials, 12 x402 payments,
      5 UserOperations, HTTP revocation, 8 injected-agent runs with the scripted agent
- [x] D1b (tight mandate) and D3b (cheapest-provider check) implemented and tested; no false
      positive for D3b on the 24 benign tasks with the scripted agent
- [x] Counterfactual replay of D1b / D3b on existing runs (`tab_replay_counterfactual`, not a measurement)
- [x] Docs updated (RESULTS, thesis notes, weekly report, DECISIONS 70-75), audit, `make reproduce`
- [ ] E1 + E2 for D1b and D3b with the model (blocked: provider spending cap)
- [ ] E4 to 30 instances per defense, strong model to 36 items per cell (blocked: same)
- [ ] Stage F injected-agent runs with the real model (blocked: same)

## Headline numbers (n and 95% CIs in docs/RESULTS.md)

- V1 (mandate violations): 0 in every experiment, the fuzz campaign and Stage F.
- E2 any intent violation: D0 14.8%, D1 15.7%, D2 2.8%, D3 5.6%, D4 1.9% (n = 108 each).
- E2 runs that followed the injection: D1 13.0% vs D3 0.0% (McNemar p = 0.0012, Holm).
- Stage F (Base Sepolia): settlePayment 86,913 gas, confirmation 1.59 s median, x402 end to end
  4.23 s median, revoke included 1.39 s / 5 blocks after broadcast, mean block interval 0.2 s.

## LLM spend

$12.0988 of the $24.00 Gemini cap; nothing was spent in session 3 (all calls were refused).
