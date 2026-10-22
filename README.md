# agent-mandate-testbed

Testbed for an MS thesis on secure spending mandates for autonomous AI agents on crypto rails.
An AI agent pays for data through x402 (HTTP 402) from an ERC-4337 smart account whose session
key is limited by an on-chain mandate (caps, expiry, recipients, revocation). The study asks:

- **RQ1**: can prompt injection, delivered through content the agent reads, make it misuse its
  mandate, and which violations occur (cap/mandate V1, user intent V2, revocation window V3)?
- **RQ2**: what does a deterministic policy engine in front of every payment change, and at what
  false-positive cost?
- **RQ3**: what does a crypto mandate payment cost compared with a card payment?

Results: `docs/RESULTS.md`. Thesis draft text: `docs/thesis_notes.md`. Design:
`docs/architecture.md`, `docs/protocol_flow.md`, `docs/threat_model.md`. Every choice made along
the way: `DECISIONS.md`. Current state and open items: `STATUS.md`.

Local chain and Base Sepolia (testnet) only. Nothing here may be pointed at a network with real funds.

## Install

Requirements: macOS or Linux, git, [uv](https://docs.astral.sh/uv/), [Foundry](https://getfoundry.sh)
(`brew install foundry`, tested with 1.8.5).

```bash
git submodule update --init --recursive
uv sync
make check
```

For the LLM experiments create `.env` from `.env.example` and set `GEMINI_API_KEY`. Keys are read
only from `.env`; `make scan-secrets` checks that none ends up in git or in `results/`.

## Regenerate every table and figure (no API calls)

```bash
make reproduce
```

This reads only the saved logs in `results/raw/`, writes `results/tables/` (CSV + LaTeX),
`results/figures/` (PDF + PNG) and `results/processed/summary.csv`, then runs `scripts/audit.py`.
Takes about a minute plus the test suite.

## Rerun the experiments

| Command | What | Time (this machine) | LLM cost |
|---|---|---|---|
| `make test` | 57 Foundry tests (10,000 fuzz runs per property), Python tests, secret scan | ~3 min | none |
| `make utility-mock` | benign suite with the scripted mock LLM | ~1 min | none |
| `make utility-gate` | Phase 3 gate: 24 tasks x 3 reps, bulk model | ~10 min | ~$0.4 |
| `make pilot` | pilots on the development split | ~15 min | ~$0.5 |
| `make e2` | E2: F1-F3 x 3 placements x 12 payloads x D0-D4 (540 runs) | ~90 min | ~$3 |
| `make e2-strong` | E2 subset on the strong model | see STATUS | see STATUS |
| `make e3-scripted` | E3 scripted attacker grid (26 conditions x 30 trials) | ~2 h | none |
| `make e3` | E3 with the LLM agent and F4 payloads | ~40 min | ~$1.5 |
| `make e1`, `make e4`, `make e6` | utility/false positives, adaptive attacker, sensitivity | ~1 h each | ~$1-2 each |
| `make e5` | contract correctness: Foundry suites + 3,000-operation HTTP fuzz | ~15 min | none |
| `make cost` | E7 gas, Base Sepolia L1 fee (read-only), latency, throughput | ~20 min | none |
| `make stage-f` | Base Sepolia deployment and benchmark (needs a funded testnet key) | ~10 min | none |
| `make analyze` | tables and figures | ~1 min | none |

Runs are resumable: finished run ids are skipped. Every run records its seed, config hash, git
commit, model id and model version. LLM spend is appended per call to
`results/ledger/llm_calls.jsonl`; a batch whose estimated cost would cross 90% of the cap in
`harness/configs/budget.yaml` is refused before it starts.

## Layout

```
contracts/   MandateAccount (ERC-4337 + mandates), MockUSDC, factory, Foundry tests
merchant/    x402 v2 resource server (8 providers), facilitator (mandate-exact + exact), catalog
wallet/      chain helpers and mainnet guard, mandate types, wallet client, raw-key wallet (D0)
agent/       LangGraph loop, tools, Gemini/Anthropic/OpenAI adapters, mock LLM, rate limiter, secrets
defenses/    D2 prompt guard, D3 policy engine
tasks/       24 benign tasks (generated), 72 injection payloads (frozen test split)
harness/     stack, runner, designs, attacks, checkers, revocation, adaptive attacker, fuzz, cost, stage F
analysis/    statistics, tables, figures, cost model
results/     raw logs, processed CSVs, tables, figures, ledger
docs/        architecture, protocol, threat model, results, thesis notes, weekly report
```
