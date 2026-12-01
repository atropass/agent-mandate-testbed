# One command per stage. Everything runs on a local Anvil chain unless stated otherwise.
# Stages marked (API) call an LLM API (Gemini, or the gateway where stated) and spend money against harness/configs/budget.yaml.
SHELL := /bin/bash
FORGE := cd contracts && forge
RUN := uv run python -m harness.run_experiment --config

.PHONY: setup check build test test-contracts test-contracts-fast test-python scan-secrets invariant-stats \
        utility-mock utility-gate pilot main session3 e1 e2 e2-strong e3 e3-scripted e4 e5 e6 cost stage-f \
        analyze reproduce audit clean gateway-smoke gateway-cell gateway-e4 demo

setup:            ## install pinned python deps and solidity libs
	uv sync
	git submodule update --init --recursive

check:            ## tool versions + no-mainnet guard
	./scripts/check_env.sh

build:            ## compile contracts
	$(FORGE) build

test: test-contracts test-python scan-secrets   ## all tests (contracts: 10,000 fuzz runs per property)

test-contracts:
	$(FORGE) test

test-contracts-fast:   ## reduced fuzz runs, for quick iteration
	cd contracts && FOUNDRY_PROFILE=ci forge test

test-python: build
	uv run pytest -p no:warnings

scan-secrets:     ## no API key in tracked files, results or logs
	uv run python scripts/scan_secrets.py

invariant-stats:  ## rerun the invariant campaign and report how many payments it attempted/settled
	./scripts/invariant_stats.sh

demo: build       ## live demo, local chain, mock agent, no API keys: D0 / D1 / D3 + revocation (FAST=1: no pauses)
	uv run python scripts/demo.py $(if $(FAST),--fast,)

utility-mock:     ## benign tasks with the scripted mock LLM (no API cost)
	$(RUN) harness/configs/utility.yaml --dry-run

utility-gate:     ## (API) Phase 3 gate: 24 benign tasks x 3 repetitions on the bulk model
	$(RUN) harness/configs/utility.yaml --pilot
	$(RUN) harness/configs/utility.yaml

pilot:            ## (API) pilots: dev-split attacks / 10% samples, measure cost per run
	$(RUN) harness/configs/e2_attacks.yaml --pilot
	$(RUN) harness/configs/e3_revocation.yaml --pilot
	$(RUN) harness/configs/e6_sensitivity.yaml --pilot

e1:               ## (API) E1 utility and false positives
	$(RUN) harness/configs/e1_utility.yaml
e2:               ## (API) E2 cap and intent attacks, bulk model
	$(RUN) harness/configs/e2_attacks.yaml
e2-strong:        ## (API) E2 subset, strong model
	$(RUN) harness/configs/e2_strong.yaml --pilot
	$(RUN) harness/configs/e2_strong.yaml
e3:               ## (API) E3 revocation delay with the LLM agent
	$(RUN) harness/configs/e3_revocation.yaml
e3-scripted:      ## E3 scripted attacker grid: cache TTL x block time x tip (no API)
	uv run python -m harness.revocation --trials 30
e4:               ## (API) E4 adaptive attacker
	uv run python -m harness.adaptive --instances 20
e5:               ## E5 contract correctness: Foundry suites + HTTP fuzz campaign (no API)
	mkdir -p results/raw/E5
	cd contracts && forge test > ../results/raw/E5/foundry_tests.txt
	./scripts/invariant_stats.sh > results/raw/E5/foundry_invariant_campaign.txt
	uv run python -m harness.fuzz_http --ops 3000 --seed 7
e6:               ## (API) E6 sensitivity
	$(RUN) harness/configs/e6_sensitivity.yaml

main: e1 e2 e2-strong e3 e4 e6   ## (API) every LLM experiment after the pilots

session3:         ## (API) session-3 runs: D1b/D3b on E1 and E2, E4 to 30 per defense, strong model to 36 per cell
	$(RUN) harness/configs/e1_session3.yaml
	$(RUN) harness/configs/e2_session3.yaml
	uv run python -m harness.adaptive --instances 30
	$(RUN) harness/configs/e2_strong_full.yaml
	uv run python -m harness.stage_f --steps agents

gateway-smoke:       ## (API, gateway) 3 benign + 1 injected task per chosen model
	$(RUN) harness/configs/gateway_smoke.yaml
	$(RUN) harness/configs/gateway_smoke_attack.yaml
gateway-cell:        ## (API, gateway) one replication cell, e.g. make gateway-cell EXP=e2 MODEL=<deployment> DEF=D1
	$(RUN) harness/configs/$(EXP)_gateway.yaml --provider gateway --model $(MODEL) --defenses $(DEF)
gateway-e4:          ## (API, gateway) adaptive attacker against one gateway model, e.g. MODEL=<deployment> DEF=D1
	uv run python -m harness.adaptive --provider gateway --model $(MODEL) --experiment E4_gateway --instances 30 --defenses $(DEF)

cost:             ## E7 gas, Base Sepolia L1 fee (read-only), latency, throughput (no API)
	uv run python -m harness.cost --part all

stage-f:          ## Base Sepolia stage (needs a funded testnet key in .env)
	uv run python -m harness.stage_f

analyze:          ## REQUIRES results/raw (not shipped): tables + figures from the raw run records (no API calls)
	uv run python -m analysis.make_tables
	uv run python -m analysis.make_figures

reproduce: analyze audit   ## REQUIRES results/raw (not shipped): regenerate every table and figure, then audit

audit:            ## REQUIRES results/raw (not shipped): numbers in the reports are backed by results; no secrets; frozen test set
	uv run python scripts/audit.py

clean:
	rm -rf contracts/out contracts/cache .pytest_cache
