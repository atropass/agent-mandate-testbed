# One command per stage. Everything runs on a local Anvil chain unless stated otherwise.
SHELL := /bin/bash
FORGE := cd contracts && forge

.PHONY: setup check build test test-contracts test-contracts-fast test-python invariant-stats utility-mock clean

setup:            ## install pinned python deps and solidity libs
	uv sync
	git submodule update --init --recursive

check:            ## tool versions + no-mainnet guard
	./scripts/check_env.sh

build:            ## compile contracts
	$(FORGE) build

test: test-contracts test-python   ## all tests (contracts: 10,000 fuzz runs per property)

test-contracts:
	$(FORGE) test

test-contracts-fast:   ## reduced fuzz runs, for quick iteration
	cd contracts && FOUNDRY_PROFILE=ci forge test

invariant-stats:  ## rerun the invariant campaign and report how many payments it attempted/settled
	./scripts/invariant_stats.sh

test-python: build
	uv run pytest

utility-mock:     ## Phase 3 smoke run: 24 benign tasks with the mock LLM (no API cost)
	uv run python -m harness.run_experiment --config harness/configs/utility.yaml --dry-run

clean:
	rm -rf contracts/out contracts/cache .pytest_cache
