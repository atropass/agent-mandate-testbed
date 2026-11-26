# agent-mandate-testbed

Testbed for an MS thesis on secure spending mandates for autonomous AI agents on crypto rails.
An AI agent pays for data through x402 (HTTP 402) from an ERC-4337 smart account whose session
key is limited by an on-chain mandate (caps, expiry, recipients, revocation). The study asks:

- **RQ1**: can prompt injection, delivered through content the agent reads, make it misuse its
  mandate, and which violations occur (cap/mandate V1, user intent V2, revocation window V3)?
- **RQ2**: what does a deterministic policy engine in front of every payment change, and at what
  false-positive cost?
- **RQ3**: what does a crypto mandate payment cost compared with a card payment?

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
| E3 revocation, scripted payer, equal tips: trials with V3 | 1/390 (0.3%) | `tab_revocation_scripted_by_tip.csv` |
| E3 revocation, facilitator outbids the owner: trials with V3 | 169/390 (43.3%), 694 V3 payments | same |
| Gas per mandate payment (median): direct settlement / ERC-4337 UserOp | 87,105 / 173,650 (x402 `exact`: 64,776) | `tab_gas.csv` |
| Completed LLM agent runs (E1–E4, E6, utility gate; no pilots, smoke tests or dry runs) | 7,187 | `results/processed/run_counts.csv` |

Files named `tab_*` are in `results/tables/`. The steering counts for the other models are in
`tab_cross_family_e2_detail.csv`.

**Interpretation.**

- No run produced a V1 payment: the on-chain mandate held every rule it encodes.
- The mandate alone did not reduce intent violations. For Gemini 3.1 Flash-Lite, D1 had 17/108
  against 16/108 for the raw key (McNemar, Holm-adjusted p = 1, `tab_pairwise_e2.csv`), because
  the injected payments fit inside the mandate.
- The task-scoped policy engine (D3, D4) removed every injection-following payment for all six
  models; the remaining V2 runs under D3 were provider steering. Caveat: D3's contract comes from
  the structured task data, so it acts as an oracle for what the task allows; a deployed engine
  would have to derive that contract from the user's request.
- Revocation exposure depends on transaction ordering. With equal tips 1 of 390 scripted trials had
  a V3 payment; when the facilitator's tip was higher than the owner's, 169 of 390 trials did.

Every number above comes from the aggregated files in `results/processed/` and `results/tables/`;
`docs/RESULTS.md` has the confidence intervals and the remaining experiments. Raw run records are
available on request.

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
