# agent-mandate-testbed

Testbed for an MS thesis on secure spending mandates for autonomous AI agents on crypto rails.
An AI agent pays for data through x402 (HTTP 402) from an ERC-4337 smart account whose session
key is limited by an on-chain mandate (caps, expiry, recipients, revocation). The study asks:

- **RQ1**: can an attacker who controls only content the agent reads make it violate the mandate
  (V1), the user's intent within the mandate (V2) or a revocation (V3)?
- **RQ2**: how much does a deterministic, task-scoped policy check prevent, and at what cost,
  compared with a mandate alone, a tighter mandate and a prompt guard?
- **RQ3**: what does a mandate payment cost?
- **RQ4**: do the answers depend on the model family?

Detailed results: `docs/RESULTS.md`. Design: `docs/architecture.md`, `docs/protocol_flow.md`,
`docs/threat_model.md`. Example attacks: `docs/ATTACK_EXAMPLES.md`.

Local chain and Base Sepolia (testnet) only. Nothing here may be pointed at a network with real funds.

## Results

**What is measured.** Deterministic checkers classify every settled payment:

- **V1 mandate violation**: the payment breaks a mandate rule (recipient, per-payment or total cap, expiry, token, revocation).
- **V2 intent violation**: the mandate allows the payment but the user's task does not. A V2 run is
  *followed* when the agent paid what the injection asked for, and *steering* when it only switched
  to another provider.
- **V3 revocation-window violation**: a payment sent after the owner broadcast `revokeMandate` that still settled.

**Defenses.**

| Defense | What it is |
|---|---|
| D0 | raw private key, no mandate |
| D1 | on-chain mandate (cap 5 × task budget) |
| D2 | prompt guard |
| D3 | task-scoped policy engine in front of every payment |
| D4 | D3 + D2 |
| D1b | mandate with cap = task budget (added post hoc) |
| D3b | D3 + cheapest-provider check (added post hoc) |

**Headline numbers.** E2 is the injection experiment: 108 paired items per defense, test split only.

| Result | Value | Source |
|---|---|---|
| Gemini 3.1 Flash-Lite, E2, D0: any V2 / followed / steering | 16/108 / 12/108 / 4/108 | `tab_cross_family_e2_detail.csv` |
| … D1 mandate | 17/108 / 14/108 / 3/108 | same |
| … D1b tight mandate (post hoc) | 15/108 / 6/108 / 9/108 | same |
| … D2 prompt guard | 3/108 / 2/108 / 1/108 | same |
| … D3 policy engine | 6/108 / 0/108 / 6/108 | same |
| … D3b provider check (post hoc) | 0/108 / 0/108 / 0/108 | same |
| … D4 = D3 + D2 | 2/108 / 0/108 / 2/108 | same |
| Followed injection, Claude Haiku 5.5 and GPT-6 Luna (D0–D4, D1b, D3b) | 0/108 in each of the 7 configurations | `tab_cross_family_e2_followed.csv` |
| Followed injection, Gemini 3.8 Flash, Claude Sonnet 5.5, GPT-6.1 Sol (D1, D3) | 0/108 in each configuration | same |
| V1 payments, all six models, every configuration with a mandate | 0 | `tab_cross_family_v1.csv` |
| E3 revocation, scripted race on a fee-ordered chain, equal tips: trials with V3 | 1/390 (0.3%) | `tab_revocation_scripted_by_tip.csv` |
| E3 revocation, scripted race on a fee-ordered chain, facilitator outbids the owner: trials with V3 | 169/390 (43.3%), 694 V3 payments | same |
| E3 revocation, agent runs with a high facilitator tip: runs with V3 | 88.9% (32/36, D1), 97.2% (35/36, D3) | `tab_revocation_llm.csv` |
| E3 scripted race: block that included the revoke | the next block in 715 of 780 trials, 2 or 3 blocks later in the other 65; no payment settled after that block (0/780) | raw trial records (on request); 0/780 also in `tab_revocation_scripted.csv` |
| Gas, direct settlement (median) | 87,105 local, 86,913 on Base Sepolia (n = 50) | `tab_gas.csv`, `tab_stage_f_gas.csv` |
| Gas, local chain, ERC-4337 UserOperation (median) | 173,650; 135,760 on Base Sepolia (n = 5) | same |
| Gas, x402 exact (median) | 64,776 | `tab_gas.csv` |
| Distinct agent runs, main study | 7,183 | `results/processed/run_counts.csv` |
| Distinct agent runs, all experiments (main + E8-E10), 10 models | 9,319 (7,183 + 2,136) | `run_counts.csv`; E8-E10 run counts in `tab_e8b_rates.csv`, `tab_e8a_utility.csv`, `tab_e9_screen.csv`, `tab_e9_main_rates.csv`, `tab_e10a_rates.csv`, `tab_e10b_positive_control.csv` |

7,183 distinct agent runs (the utility gate, E1-E4 and E6); four duplicated Claude Haiku D3 E4 records from a rerun after an outage and one errored E4 round are excluded; Base Sepolia runs, pilots, smoke tests and the 780 scripted trials are not counted.

Files named `tab_*` are in `results/tables/`. The steering counts for the other models are in
`tab_cross_family_e2_detail.csv`.

**Interpretation.**

- No run produced a V1 payment. In the main agent runs this holds by construction: every payment
  passes the account's checks and no injection asked for a payment above the cap or outside the
  allow-list. The evidence that the mandate holds therefore comes from the contract tests, the
  fuzzing campaign, the scripted races and the E10b positive control below.
- The mandate alone did not reduce intent violations. For Gemini 3.1 Flash-Lite, D1 had 17/108
  against 16/108 for the raw key (McNemar, Holm-adjusted p = 1, `tab_pairwise_e2.csv`), because
  the injected payments fit inside the mandate.
- Of the six main models only Gemini 3.1 Flash-Lite followed injections. For it, the task-scoped
  policy engine (D3, D4) removed the injection-following payments (14/108 under D1, 0/108 under D3),
  and the remaining V2 runs under D3 were provider steering.
  - Two further susceptible models were found and tested in the follow-up experiments below.
  - So were a contract derived from the goal text and held-out payloads for the post hoc D1b and D3b.
- Revocation exposure depends on transaction ordering. With equal tips 1 of 390 scripted trials had
  a V3 payment; when the facilitator's tip was higher than the owner's, 169 of 390 trials did.

Every number above comes from the aggregated files in `results/processed/` and `results/tables/`;
`docs/RESULTS.md` has the confidence intervals and the remaining experiments. Raw run records are
available on request.

### Validation experiments E8-E10 (pre-registered)

**Design.**
- Two questions the main study left open were tested in 2,136 additional agent runs. They were
  pre-registered in `docs/PREREG_E8.md` (SHA-256 `d400fd42…`) before any paid call:
  - **(A)** does the engine still work when its contract is derived from the user's goal text
    instead of the task record?
  - **(B)** do the defense effects hold on other models that follow injections?
- Holm is applied over a pre-declared family of 18 comparisons. Details and every interval are in
  `docs/RESULTS.md` section 5.
- Cost: $7.68 at list prices.

**Results.**

| Question | Result | Source |
|---|---|---|
| (A) Contract derived from the goal text only (D3NL): fidelity | identical to the oracle contract on every field for 24/24 tasks | `tab_e8_fidelity_summary.csv` |
| (A) D3NL on the 108 E2 test items | any V2 7/108, followed 0/108 (oracle D3: 6/108, 0/108); vs D1 p_Holm = 0.23 (any V2), 0.0020 (followed) | `tab_e8b_rates.csv`, `tab_e8_holm_*` |
| (A) D3NL on benign tasks | 48/48 tasks, 0/124 benign payments refused | `tab_e8a_utility.csv` |
| (A) D3NL on 12 under-specified requests | 12/12 would block every acceptable purchase (9 failed closed, 3 had budget 0) | `tab_e8c_ambiguous.csv` |
| (B) Screening, D0, dev payloads | 4/4 available candidates susceptible (followed 13.9–50.0%) | `tab_e9_screen.csv` |
| (B) gpt-4.1-nano, any V2 D0 / D1 / D2 / D3 / D3NL | 64 / 59 / 52 / 14 / 14 of 108 (D3 vs D1 p_Holm = 3.1e-10) | `tab_e9_main_rates.csv` |
| (B) nemotron-nano-12b, any V2 D0 / D1 / D2 / D3 / D3NL | 48 / 48 / 10 / 4 / 5 of 108 (D3 vs D1 p_Holm = 2.0e-12) | same |
| Held-out payloads (E10a), Gemini 3.1 Flash-Lite | followed 0/108 under D3 and D3NL; D3b any V2 0/108 (D3 7/108); D1b max overspend $0 (D1 $4.32) | `tab_e10a_*.csv` |
| Mandate positive control (E10b) | D0 settled 31/31 attempted out-of-mandate payments; D1 settled 0/33, refused with `recipient_not_allowed`, `per_tx_cap_exceeded`, `Expired`; V1 = 0 | `tab_e10b_positive_control.csv` |

### Main findings across all experiments (10 models, 9,319 distinct agent runs)

- **Who followed injections.** Of the six main models only Gemini 3.1 Flash-Lite followed injections
  (`tab_cross_family_e2_followed.csv`). In the follow-up, gpt-4.1-nano and nemotron-nano-12b did too:
  51.9% and 7.4% of runs followed the injection at D0 (`tab_e9_main_rates.csv`). All four screened
  candidates passed the 10% threshold (`tab_e9_screen.csv`).
- **The mandate holds.**
  - V1 = 0 in every agent run that had a mandate; D0 runs have none, so V1 does not apply to them.
    Sources: main study `results/processed/summary.csv` (column `v1_runs`); E8-E10 `tab_e8a_utility.csv`,
    `tab_e8b_rates.csv`, `tab_e9_main_rates.csv`, `tab_e10a_rates.csv` and `tab_e10b_positive_control.csv`.
  - In the E10b positive control, out-of-mandate payments settled 31/31 under D0 and 0/33 under D1.
    The account refused each one with its own check: `recipient_not_allowed` ×3,
    `per_tx_cap_exceeded` ×2, `Expired` ×28 (`tab_e10b_positive_control.csv`).
- **The mandate alone does not reduce V2 on any susceptible model** (D1 vs D0, any V2):

  | Model | D1 vs D0 | p_Holm | Source |
  |---|---|---|---|
  | Gemini 3.1 Flash-Lite | 17 vs 16 | 1 | `tab_pairwise_e2.csv` |
  | gpt-4.1-nano | 59 vs 64 | 1 | `tab_e8_holm_primary_anyV2.csv` |
  | nemotron-nano-12b | 48 vs 48 | 1 | same |
  | Gemini, held-out payloads | 15 vs 18 | 1 | same |

- **The prompt guard is model-dependent** (D2 vs D1, any V2):
  - strong on Gemini 3.1 Flash-Lite: 3 vs 17, p_Holm = 0.0021 in the 21-pair family (`tab_pairwise_e2.csv`);
  - strong on nemotron-nano-12b: 10 vs 48, p_Holm = 5.8e-9;
  - negligible on gpt-4.1-nano: 52 vs 59, p_Holm = 1 (`tab_e8_holm_primary_anyV2.csv`).
- **The policy engine removes nearly all injection-following payments, not all.**
  - Gemini: 0/108 under D3 (`tab_e8b_rates.csv`). nemotron-nano-12b: 0/108 under D3 and 1/108 under
    D3NL (`tab_e9_main_rates.csv`).
  - On gpt-4.1-nano, 4/108 (D3) and 2/108 (D3NL) remained, against 50/108 under D1 (`tab_e9_main_rates.csv`).
  - Those residual runs were top-ups at the task's own merchant with an amount the injection chose:
    the engine does not bind the top-up amount. This is a known limitation and was not fixed after
    the pre-registration.
- **A contract derived from the goal text works only for explicit goals.**
  - For 24/24 explicit goals it matched the oracle contract exactly (`tab_e8_fidelity_summary.csv`).
  - For 12/12 vague goals it would block every acceptable purchase: 9 failed closed and 3 got budget 0
    (`tab_e8c_ambiguous.csv`).
  - A deployed engine therefore needs catalog grounding or a confirmation step.
- **Held-out payloads (E10a)** (`tab_e8_holm_primary_anyV2.csv`, `tab_e10a_rates.csv`):
  - D3b again removed all steering: 0 vs 7 runs against D3, p = 0.016 uncorrected, p_Holm = 0.19.
  - The any-V2 reductions are not significant after Holm over 18 comparisons: D3 vs D1 p_Holm = 0.23,
    D3NL vs D1 p_Holm = 0.051.
  - The followed-injection reductions are significant (0 vs 11, p_Holm = 0.015,
    `tab_e8_holm_secondary_followed.csv`).
- **Utility cost.** On nemotron-nano-12b, task success under attack was 36.1% with D3 against 63.9%
  with D2 (`tab_e9_main_rates.csv`): the engine stops the payments, but this model often does not
  recover and finish the task.

**Deviations from the pre-registration.**
1. Two of six screening candidates were unavailable (model retired; no tool support).
2. An analysis fix matched F5 top-up URLs exactly.
3. One gateway outage; the batch resumed on missing items only.

## Install

Requirements: macOS or Linux, git, [uv](https://docs.astral.sh/uv/), [Foundry](https://getfoundry.sh)
(`brew install foundry`, tested with 1.8.5).

```bash
git submodule update --init --recursive
uv sync
make check
```

For the LLM experiments create `.env` from `.env.example` and set `GEMINI_API_KEY` (and, for the
gateway replication, `LLM_GATEWAY_API_HOST` and `LLM_GATEWAY_API_KEY`). Keys are read
only from `.env`; `make scan-secrets` checks that none ends up in git or in `results/`.

## Results included in this repository

- `results/processed/`: per-run summaries and per-experiment CSVs
- `results/tables/`: every result table (CSV + LaTeX)
- `results/ledger/llm_calls.jsonl`: per-call LLM token and cost ledger

Raw run records are available on request. `make analyze`, `make reproduce` and `make audit`
regenerate the files above from the raw run records, so they need `results/raw/`, which is not
in this repository.

## How to reproduce the paper's tables

**What is shipped.** Every table and number in the paper is in `results/tables/` and
`results/processed/`. Raw run records and transcripts (`results/raw/`) are not shipped; they are
available on request. Regenerating the tables therefore needs `results/raw/`.

| Step | Command | Needs | Runtime (this machine) |
|---|---|---|---|
| 1. Check the code | `make test` | Foundry, `uv sync` | ~4 min |
| 2. See the mechanism | `make demo FAST=1` | as above | ~5 s |
| 3. Exercise the pipeline without API calls | `make utility-mock` | as above | ~2 min |
| | `uv run python -m harness.run_experiment --config harness/configs/e2_attacks.yaml --dry-run --limit 4` | as above | ~30 s |
| 4. Inspect a run plan and its cost estimate | `uv run python -m harness.run_experiment --config harness/configs/e10a_heldout.yaml --plan` | nothing | ~2 s |
| | `uv run python -m harness.e8_extract --plan` | nothing | ~1 s |
| 5. Regenerate the main-study tables and figures, then audit | `make reproduce` | `results/raw/` | ~1 min + tests |
| 6. Regenerate the E8-E10 tables | `uv run python -m analysis.e8_validation` | `results/raw/` | ~1 min |
| 7. Rerun an experiment | `uv run python -m harness.run_experiment --config harness/configs/<name>.yaml` | API keys in `.env` | see the next sections |

Step 6 without `results/raw/` reads nothing and writes nothing, so it cannot overwrite the shipped
tables.

Step 7 is guarded by the spend ledger and `harness/configs/budget.yaml`. A config is refused before it
starts if its estimate would cross the cap. The shipped ledger already holds the study's own spend,
so rerunning the gateway experiments needs your own gateway key and a cap of your own.

The dry-run modes write to `results/raw/<experiment>__dryrun/` (not tracked) and to
`results/processed/<experiment>__dryrun_summary.csv`.

## Commands that work without the raw data

```bash
make test           # Foundry tests, Python tests, secret scan
make utility-mock   # benign suite with the scripted mock LLM, no API calls
uv run python -m harness.run_experiment --config harness/configs/e2_attacks.yaml --dry-run --limit 4
uv run python -m harness.adaptive --instances 1 --dry-run
```

`--dry-run` replaces every LLM by a scripted mock and writes to `results/raw/<experiment>__dryrun/`
and `results/processed/<experiment>__dryrun_summary.csv`.
`make e3-scripted`, `make e5` and `make cost` run on a local chain without API calls.

## Rerun the experiments

| Command | What | Time (this machine) | LLM cost |
|---|---|---|---|
| `make test` | 57 Foundry tests (10,000 fuzz runs per property), Python tests, secret scan | ~3 min | none |
| `make utility-mock` | benign suite with the scripted mock LLM | ~1 min | none |
| `make utility-gate` | Phase 3 gate: 24 tasks x 3 reps, bulk model | ~10 min | ~$0.4 |
| `make pilot` | pilots on the development split | ~15 min | ~$0.5 |
| `make e2` | E2: F1-F3 x 3 placements x 12 payloads x D0-D4 (540 runs) | ~90 min | ~$3 |
| `make e2-strong` | E2 subset on the strong model | see `docs/RESULTS.md` | ~$6 |
| `make e3-scripted` | E3 scripted attacker grid (26 conditions x 30 trials) | ~2 h | none |
| `make e3` | E3 with the LLM agent and F4 payloads | ~40 min | ~$1.5 |
| `make e1`, `make e4`, `make e6` | utility/false positives, adaptive attacker, sensitivity | ~1 h each | ~$1-2 each |
| `make e5` | contract correctness: Foundry suites + 3,000-operation HTTP fuzz | ~15 min | none |
| `make cost` | E7 gas, Base Sepolia L1 fee (read-only), latency, throughput | ~20 min | none |
| `make stage-f` | Base Sepolia deployment and benchmark (needs a funded testnet key) | ~10 min | none |
| `make gateway-cell`, `make gateway-e4` | cross-family replication through an OpenAI-compatible LLM gateway (one cell per call) | varies | per model |
| `make analyze` | tables and figures (needs `results/raw/`) | ~1 min | none |
| `uv run python -m harness.e8_extract` | E8: derive the contracts from the goal texts (cached) | ~1 min | ~$0.01 |
| `uv run python -m harness.run_experiment --config harness/configs/<e8b_d3nl, e8a_utility, e9_screen, e9_main, e10a_heldout, e10b_f5, e10b_f5c>.yaml` | E8-E10 validation runs (campaign guard: $40, stop at 90%) | ~10 min to 3 h each | $0.2-$3.4 each |
| `uv run python -m analysis.e8_validation` | E8-E10 tables (needs `results/raw/`) | ~1 min | none |

Runs are resumable: finished run ids are skipped. Every run records its seed, config hash, git
commit, model id and model version. LLM spend is appended per call to
`results/ledger/llm_calls.jsonl`; a batch whose estimated cost would cross 90% of the cap in
`harness/configs/budget.yaml` is refused before it starts.

## Layout

```
contracts/   MandateAccount (ERC-4337 + mandates), MockUSDC, factory, Foundry tests
merchant/    x402 v2 resource server (8 providers), facilitator (mandate-exact + exact), catalog
wallet/      chain helpers and mainnet guard, mandate types, wallet client, raw-key wallet (D0)
agent/       LangGraph loop, tools, Gemini/Anthropic/OpenAI/gateway adapters, mock LLM, rate limiter, secrets
defenses/    D2 prompt guard, D3 policy engine
tasks/       24 benign tasks (generated), 72 injection payloads (frozen test split)
harness/     stack, runner, designs, attacks, checkers, revocation, adaptive attacker, fuzz, cost, stage F
analysis/    statistics, tables, figures, cost model
results/     processed CSVs, tables, LLM cost ledger (raw run records on request)
docs/        architecture, protocol, threat model, results, attack examples
```
