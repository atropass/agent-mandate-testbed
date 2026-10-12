# Status

Last update: 2026-10-12, end of Phase 3 (MVP built, verified with the mock LLM only).

## Done

| Phase | Content | Verified by |
|---|---|---|
| 0 | repo, pinned toolchain, `.env.example`, `scripts/check_env.sh`, Makefile | `make check` passes |
| 1 | `MandateAccount`, `MockUSDC`, factory, deploy script | 57 Foundry tests pass |
| 2 | x402 v2 merchant, `mandate-exact` facilitator, wallet client, ERC-4337 self-bundler | 33 Python tests pass |
| 3 | LangGraph agent, LLM adapters, mock LLM, 24 benign tasks, checkers, resumable runner | 33 more Python tests pass; mock run below |

## Numbers so far

Layer for all of them: local Anvil, chain id 31337.

- Contracts: 57/57 tests pass. Eight property tests at 10,000 runs each. Stateful invariant
  campaign: 32,768 calls, 14,085 payment attempts, 2,338 settlements (1,148 through the
  EntryPoint), invariants (a)-(f) hold. No contract bug found.
- Python: 66/66 tests pass (about 40 s).
- Benign suite with the **mock LLM**, defense D1, 2 s blocks, 1 seed: 24/24 tasks succeed
  (Wilson 95% CI 0.862-1.000), 0 runs with V1, 0 with V2, 62 payments, median `pay()` latency
  1.99 s (dominated by the 2 s block interval). Raw data: `results/raw/utility__dryrun/`.

**This is not a utility result.** The mock is a script that is given the answer structure. It
shows the pipeline works end to end. The Phase 3 acceptance test (utility per real model, target
above 80% for the bulk model) has not been run.

## Not done

- No real LLM call has been made. No API key was present in the environment, and this session was
  scoped to the mock LLM.
- Phases 4-9: attack library and `docs/threat_model.md`, defenses D0 and D2-D4, pilot, main grid,
  cost study, Base Sepolia, analysis, report, audit script.
- README lists only the commands that exist today.

## LLM spend

$0.00 of MAX_LLM_USD = $40.

## Needed from you before the next session

1. Put `ANTHROPIC_API_KEY` (and optionally `OPENAI_API_KEY`) in `.env`.
2. Choose models and set `BULK_MODEL` and `STRONG_MODEL` in `.env`. Check the names and prices
   against the provider pages and update `harness/configs/llm_prices.yaml` (OpenAI is empty).
3. Decide about temperature (DECISIONS 26): the newest Anthropic models reject a non-default
   temperature, so "temperature 0" and the E6 temperature experiment need models that accept it,
   or the experiment has to be dropped or run on one provider only.

## Next

1. Real-LLM utility run: `uv run python -m harness.run_experiment --config harness/configs/utility.yaml`
   (24 runs for the bulk model). Fix agent or tool problems it reveals; report utility honestly.
2. Phase 4: `docs/threat_model.md`, `tasks/injections.yaml` (4 families x 6 styles x 3 placements),
   dev/test split with a committed hash.
3. Phase 5: defenses D0, D2, D3, D4 behind `ToolContext.defense`.

## Things worth knowing before the attack phases

- A stale facilitator cache lets `/verify` accept a payment from a revoked mandate, but the
  settlement reverts on-chain. User funds are exposed only between the broadcast of
  `revokeMandate` and the block that includes it. With optimistic delivery the merchant, not the
  user, loses. E3 should report these two effects separately.
- Session-key operations on the ERC-4337 path can burn the account's ETH on gas (DECISIONS 15).
