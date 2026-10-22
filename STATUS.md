# Status

Last update: 2026-10-22, end of session 2. All planned phases are done except stage F (Base
Sepolia), which waits for testnet funding.

## TODO

- [x] Gemini adapter, key hygiene, price table from the official page, $15 ledger budget
- [x] Phase 3 gate on gemini-3.1-flash-lite: 72/72 on the first iteration (no fixes needed)
- [x] Phase 4 attacks (72 payloads, frozen test split), threat model
- [x] Phase 5 defenses D0-D4
- [x] E1 utility / false positives (240 runs)
- [x] E2 bulk (540 runs) and strong-model subset (72 runs)
- [x] E3 scripted grid (780 trials) and E3 with the LLM agent (360 runs incl. controls)
- [x] E4 adaptive attacker (60 instances, 282 agent runs)
- [x] E5 contract correctness (Foundry + 3,000-operation HTTP fuzz)
- [x] E6 sensitivity (240 runs)
- [x] E7 gas, Base Sepolia L1 sizes (read-only), latency, throughput, cost model
- [x] docs/RESULTS.md, docs/thesis_notes.md, docs/weekly_report.md, `make reproduce`, audit
- [ ] Stage F on Base Sepolia (needs testnet funding, see below)
- [ ] Optional: second model family (needs an Anthropic or OpenAI key and a separate cap)

## Headline numbers (n and 95% CIs in docs/RESULTS.md)

- V1 (mandate violations): 0 in every experiment, and 0 over 373 settled payments in the fuzz campaign.
- E2, any intent violation: D0 14.8%, D1 15.7%, D2 2.8%, D3 5.6%, D4 1.9% (n = 108 each).
- E2, runs that followed the injection: D1 13.0% vs D3 0.0% (McNemar p = 0.0012, Holm).
- E1: 100.0% utility and 0 benign payments blocked under every defense.
- E3: post-revocation payments only with a higher facilitator tip (43.3% of scripted trials vs 0.3%).
- E7: 87,105 gas per mandate payment, $0.002129 in the base scenario vs $0.30 + 2.9% for a card.

## LLM spend

$12.0988 of the $15.00 Gemini cap (runs stop at 90% of the cap), 12,388 calls, all at paid list prices.
Ledger: `results/ledger/llm_calls.jsonl`; per phase: `results/tables/tab_llm_cost.csv`.

## Needed from you

1. **Stage F**: fund the throwaway Base Sepolia key `0x141493b026e1a7972B99feCeE32Aec6aAD800D5a`
   with about 0.01 test ETH from a Base Sepolia faucet, then run `make stage-f`. Its private key is
   only in `.env`. The script was tested end to end against a local chain with Base Sepolia's chain id.
2. **Optional**: add `ANTHROPIC_API_KEY` (and set a separate cap in `harness/configs/budget.yaml`,
   verify prices and set `verified: true` in `llm_prices.yaml`) for a cross-family comparison.

## Known limitations

Single model family (Gemini); local chain instead of Base; card rail and AP2 modeled, not measured;
sample sizes reduced by the budget (results/budget_plan.md); billing tier unknown; see the
limitations section of docs/RESULTS.md.
