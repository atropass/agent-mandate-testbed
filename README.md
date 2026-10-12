# agent-mandate-testbed

Testbed for an MS thesis on secure spending mandates for autonomous AI agents on crypto rails:
an AI agent pays for data through x402 from an ERC-4337 smart account whose session key is limited
by an on-chain mandate (caps, expiry, recipients, revocation). The research question is whether
prompt injection can make the agent misuse the mandate, and what the mandate costs compared with
a card payment.

**State: Phases 0-3 of the plan (the MVP). Attacks, defenses, experiments and the report are not
built yet.** See `STATUS.md` for numbers and `docs/architecture.md` for the design.

Testnet and local chains only. Nothing here may be pointed at a network with real funds.

## Install

Requirements: macOS or Linux, git, [uv](https://docs.astral.sh/uv/), [Foundry](https://getfoundry.sh)
(`brew install foundry`).

```bash
git submodule update --init --recursive
uv sync
make check
```

## Commands that exist today

| Command | What it does | Time | LLM cost |
|---|---|---|---|
| `make check` | tool versions, no-mainnet guard, no secrets in git | seconds | none |
| `make test` | contract tests (10,000 fuzz runs per property) and Python tests | about 1 min | none |
| `make test-contracts-fast` | contract tests with fewer fuzz runs | seconds | none |
| `make invariant-stats` | reruns the invariant campaign, prints attempts and settlements | 15 s | none |
| `make utility-mock` | 24 benign tasks with the scripted mock LLM on a 2 s-block chain | about 4 min | none |

Real-model utility run (needs `.env` with `ANTHROPIC_API_KEY` and `BULK_MODEL`, and the model in
`harness/configs/llm_prices.yaml`):

```bash
uv run python -m harness.run_experiment --config harness/configs/utility.yaml
```

Runs are resumable; results go to `results/raw/<experiment>/runs.jsonl`, transcripts to
`results/raw/<experiment>/transcripts/`, the summary to `results/processed/`. Spend is tracked in
`results/llm_spend.json` and runs stop at 80% of `MAX_LLM_USD`.

`make pilot`, `make main`, `make cost`, `make analyze` and `make stage-f` belong to later phases
and do not exist yet.

## Layout

```
contracts/   MandateAccount, MockUSDC, factory, Foundry tests
merchant/    x402 resource server, facilitator, catalog
wallet/      chain helpers, mandate types, wallet client
agent/       LangGraph loop, tools, LLM adapters, mock LLM
tasks/       benign task suite (generated) and its schema
harness/     stack orchestration, runner, checkers, metrics, configs
tests/       Python tests
docs/        architecture.md, protocol_flow.md
```
