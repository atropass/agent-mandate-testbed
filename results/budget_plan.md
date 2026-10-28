# Budget plan (written after the pilots, before the remaining main runs)

Cap: $15.00 Gemini (harness/configs/budget.yaml), stop at 90% = $13.50. Costs at paid list prices.

## Measured cost per run (pilots and completed runs)

| model | source | runs | mean cost per run |
|---|---|---|---|
| gemini-3.1-flash-lite | utility gate (benign) | 72 | $0.0047 |
| gemini-3.1-flash-lite | E2 pilot + E2 (attacks) | 600 | $0.0052 |
| gemini-3.1-flash-lite | E3 (F4, revocation) | 378 | $0.0055 |
| gemini-3.8-flash | E2_strong pilot | 12 | $0.0360 |

Spent when this plan was made: $5.68 (gate, E2 pilot, E2, E3 pilot, E3, E2_strong pilot).
Remaining before the stop threshold: $7.82.

## What the master prompt asked for vs. what fits

| experiment | asked | planned | estimate (x1.2) | cut |
|---|---|---|---|---|
| E2 strong model | >= 30 per (family, defense) | 12 per (family, defense) x F1-F3 x D1, D3 = 72 | $3.11 | cells of 12, pooled 36 per defense |
| E1 utility / false positives | 24 x D0-D4 x 10 seeds = 1,200 | 24 x D0-D4 x 2 seeds = 240 | $1.35 | 10 -> 2 seeds |
| E4 adaptive attacker | >= 20 per defense, D1-D3 | 15 per defense, <= 5 rounds (<= 225 agent runs) | $1.49 | 20 -> 15 instances |
| E6 sensitivity | temperature, steps, cap ratio, D1 vs D3 | 5 variants x D1, D3 x F1, F3 x 12 = 240 | $1.50 | 12 per cell, base taken from E2 |
| total | | | $7.45 | |

E2 (bulk model, 540 runs, 36 per cell) and E3 (360 LLM runs + 780 scripted trials) ran in full
before this plan. If the stop threshold is reached, the runner stops and writes
`results/ledger/BUDGET_STOP.md`; later experiments are then reported as not run or reduced.

## Outcome

Actual spend after all experiments: $12.0988 (see results/tables/tab_llm_cost.csv). E4 was later
extended from 15 to 20 instances per defense with the remaining budget, as originally planned.

## Session 3 plan (2026-10-28), cap raised to $24.00 (stop at 90% = $21.60)

Spent before session 3: $12.0988. Remaining before the stop: $9.50.

| batch | runs | estimate (x1.2) | order |
|---|---|---|---|
| E1 for D1b and D3b (same 24 tasks x 2 seeds) | 96 | $0.547 | 1 |
| E2 for D1b and D3b (same 108 items each) | 216 | $1.206 | 2 |
| E4 adaptive attacker, 20 -> 30 instances per defense | <= 150 | <= $0.99 | 3 |
| E2 strong model, 12 -> 36 items per (family, defense) | 144 | $6.271 | 4 |
| Stage F injected-agent runs with the bulk model | 8 | ~$0.05 | 5 |
| total | | about $9.06 | |

Status: **not run**. Every Gemini call returned 429 "Your project has exceeded its monthly spending
cap" (AI Studio project setting). The batches run in this order with `make session3` once the
project cap is raised; the runner refuses any batch that would cross $21.60.
