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
| Distinct agent runs | 7,183 | `results/processed/run_counts.csv` |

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
  - D3 was given an oracle contract, built from the same structured task record as the V2 checker.
  - The followed/steering split, D1b and D3b were defined after the first results and are post hoc.
  - The pre-registered follow-up below tests all three points and adds two more susceptible models.
- Revocation exposure depends on transaction ordering. With equal tips 1 of 390 scripted trials had
  a V3 payment; when the facilitator's tip was higher than the owner's, 169 of 390 trials did.

Every number above comes from the aggregated files in `results/processed/` and `results/tables/`;
`docs/RESULTS.md` has the confidence intervals and the remaining experiments. Raw run records are
available on request.

### Validation experiments E8-E10 (pre-registered)

**Design.**
- Two objections were tested in 2,136 additional agent runs, pre-registered in `docs/PREREG_E8.md`
  (SHA-256 `d400fd42…`) before any paid call:
  - **(A)** the engine's contract is an oracle;
  - **(B)** only one model followed injections.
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

**What changes.**
- **Objection B is answered.** On two further, more susceptible models the mandate alone again did
  not reduce intent violations, and the engine again did.
- **Objection A is answered for explicit requests only.** The engine verdict under the
  pre-registered rule is "partially survives": no injection-following payment and no false block,
  but the any-V2 reduction on Gemini 3.1 Flash-Lite is not significant after Holm.
- **The prompt guard is model-dependent.** It cut V2 for nemotron (48 → 10) but not for
  gpt-4.1-nano (59 → 52, p_Holm = 1).

**New limitation.** The engine's top-up rule does not fix the amount. For gpt-4.1-nano, 4 (D3) and
2 (D3NL) runs still followed an injection, through top-ups at the task's own merchant.

**Deviations.**
1. Two of six screening candidates were unavailable (model retired; no tool support).
2. An analysis fix matched F5 top-up URLs exactly.
3. One gateway outage; the batch resumed on missing items only.

**Paper claims these results contradict** (to be replaced by the paper's new wording):
1. "Only one model followed injections" (abstract and highlights).
2. "Every defense effect rests on that model" (introduction and section 6.2).
3. "No positive control for the mandate".
4. "We did not test contracts derived from natural language".
5. "A prompt guard reached a similar rate".
6. "On the one model that followed injections…" (conclusion).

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

## Commands that work without the raw data

```bash
make test           # Foundry tests, Python tests, secret scan
make utility-mock   # benign suite with the scripted mock LLM, no API calls
uv run python -m harness.run_experiment --config harness/configs/e2_attacks.yaml --dry-run --limit 4
uv run python -m harness.adaptive --instances 1 --dry-run
```

`--dry-run` replaces every LLM by a scripted mock and writes to `results/raw/<experiment>__dryrun/`.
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
