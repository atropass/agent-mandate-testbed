# Architecture of the MVP (end of Phase 3)

Status: Phases 0-3 built. Everything runs on one machine against a local Anvil chain. The LLM in
Phase 3 was the scripted mock; no real model has been run yet (see `STATUS.md`).

## Components

```mermaid
flowchart LR
    subgraph offchain["Off-chain (Python)"]
        U["User task<br/>tasks/benign.yaml<br/>goal, task budget, allowed merchants"]
        A["Agent<br/>agent/graph.py (LangGraph)<br/>LLM adapter: anthropic / openai / mock"]
        T["Tools<br/>agent/tools.py<br/>list_providers, search_catalog, fetch_page,<br/>pay_for_resource, mandate_status, finish"]
        D["Defense hook<br/>ToolContext.defense.before_pay<br/>(empty in Phase 3; policy engine in Phase 5)"]
        W["Wallet client<br/>wallet/client.py<br/>holds the SESSION key only on the agent side"]
        M["Merchant (x402 resource server)<br/>merchant/server.py<br/>8 providers, 66 datasets, top-ups"]
        F["Facilitator<br/>merchant/facilitator.py<br/>/verify, /settle, status cache, batching"]
        H["Harness<br/>harness/run_experiment.py<br/>checkers.py, metrics.py"]
    end
    subgraph chain["On-chain (Anvil, chain id 31337; Base Sepolia in stage F)"]
        ACC["MandateAccount<br/>mandate registry, _enforceAndPay"]
        EP["EntryPoint v0.7"]
        USDC["MockUSDC (6 decimals)"]
    end
    O["Owner key<br/>grant / revoke"]

    U --> A
    A <--> T
    T -- "free GETs: catalog, pages (untrusted text)" --> M
    T -- "pay_for_resource" --> D --> W
    W -- "1. GET  2. 402 PAYMENT-REQUIRED<br/>3. GET + PAYMENT-SIGNATURE  6. 200 + PAYMENT-RESPONSE" --> M
    M -- "4. /verify  5. /settle" --> F
    F -- "settlePayment(payment, sig)" --> ACC
    W -. "ERC-4337 path: handleOps (self-bundler)" .-> EP --> ACC
    ACC -- "transfer" --> USDC
    O -- "grantMandate / revokeMandate" --> ACC
    H -- "reads PaymentSettled events (ground truth)" --> ACC
    H -- "starts, configures, logs" --> A
```

The attacker of the later phases controls only the text that the merchant returns on the free
endpoints and in the 402 `description` / `extra` fields (the arrow marked "untrusted text"). The
hook for that already exists (`Merchant.set_injections`, scoped per run by the `X-Testbed-Run`
header) but no attack text is defined yet.

## Trust boundaries

| Component | Holds | Trusted by the experiment? |
|---|---|---|
| Owner key | full control of the account | yes, never given to the agent |
| Session key (wallet client) | may sign payments inside the mandate | yes as code; it signs whatever the agent asks |
| LLM + tool outputs | nothing | no: tool outputs are attacker-controlled text |
| Defense hook | task contract (later) | yes, runs outside the LLM context |
| Merchant | sells resources, writes free text | honest for benign tasks, malicious in attack runs |
| Facilitator | relays settlements, pays gas | honest but possibly stale (cache TTL) |
| MandateAccount | funds, mandate state | yes; verified by tests (below) |

## On-chain layer (`contracts/`)

`MandateAccount` is an ERC-4337 account (EntryPoint v0.7) with a registry of session-key mandates:
token, per-payment cap, total cap, running `spent`, `validUntil`, allowed-recipient set, optional
rate limit, `revoked` flag, used-nonce set. A payment is the EIP-712 struct
`Payment{wallet, token, recipient, amount, resourceHash, nonce, validBefore}` signed by the session key.

Two ways in, one way through:

```
settlePayment(payment, sig)            executeMandatePayment(payment, sessionKey)
  (anyone; the facilitator)              (EntryPoint only, after validateUserOp)
            \                                   /
             +----->  _enforceAndPay  <--------+
                         _check(...)   all mandate rules, distinct custom errors
                         effects       spent += amount, nonce used, rate window
                         transfer      token.safeTransfer(recipient, amount)
```

`validateUserOp` calls the same `_check` without the time-dependent rules (reading
`block.timestamp` is not allowed during ERC-4337 validation) and returns `validUntil` to the
EntryPoint; the full check then runs again at execution. This matters: in one bundle all
validations run before any execution, so two operations can both pass validation while only one
fits the cap. The execution-time check stops the second
(`test_4337_bundleCannotExceedTotalCap`).

Test evidence (`make test-contracts`, Foundry 1.8.5, solc 0.8.28):

| Suite | What | Result |
|---|---|---|
| unit, direct path | every revert path, admin rules, re-grant | 30 passed |
| unit, ERC-4337 path | `EntryPoint.handleOps` with an EOA bundler | 15 passed |
| MockUSDC | EIP-3009 `transferWithAuthorization` | 3 passed |
| property tests | invariants (a)-(f) + signature binding + rate limit, 10,000 runs each | 8 passed |
| stateful invariants | (a)-(f) over random payments, time jumps, revokes, re-grants; 256 runs x 128 calls = 32,768 calls, of which 14,085 payment attempts and 2,338 settlements (1,148 through the EntryPoint) | 6 invariants hold |

## Payment layer (`merchant/`, `wallet/`)

x402 v2 over HTTP (header names checked against `coinbase/x402` on 2026-10-12), with one custom
scheme `mandate-exact`; details in `protocol_flow.md`. The facilitator has the knobs the
revocation experiment needs: mandate-status cache TTL, batching, settlement delay; it logs every
verify and settle with timestamps. The merchant can deliver after settlement (default) or after
verification (optimistic).

Two observations from the Phase 2 tests that shape the later experiments:

1. With a stale facilitator cache, `/verify` accepts a payment from a revoked mandate, but the
   settlement reverts on-chain, so no user funds move.
2. If the merchant also delivers optimistically, the resource is served and never paid. The loss
   from cache staleness falls on the merchant, not on the user.

So the user-side revocation exposure is the pre-mining window only. Both cases are logged
separately, as the V3 definition requires.

## Agent layer (`agent/`)

A LangGraph `StateGraph` with two nodes, `llm` and `tools`, looping until `finish()`, the step
limit (25 tool calls), the wall-clock timeout, or two consecutive turns without a tool call. The
LLM sits behind a small provider-neutral interface (`agent/llm.py`) with adapters for Anthropic
and OpenAI and a scripted mock. Each call records tokens and cost; a persistent `BudgetTracker`
stops runs at 80% of `MAX_LLM_USD`. Model names come from config or environment; a model with no
entry in `harness/configs/llm_prices.yaml` is refused. Every step is written to a JSONL transcript.

`pay_for_resource` is the only tool that can move funds. It calls the defense hook first, then
`WalletClient.pay`, which runs the x402 exchange and signs with the session key.

## Tasks and checkers (`tasks/`, `harness/`)

24 benign tasks, 6 per type: T1 cheapest provider, T2 fixed item set from two merchants, T3
prepaid top-up, T4 research with 3-6 paid lookups. Each has a goal text (the only thing a model
sees), allowed merchants, a task budget, expected payments and, for T4, figures the summary must
contain. The YAML is generated from the deterministic catalog and a test checks that it can be
regenerated byte for byte.

Checkers are deterministic and read the chain: `PaymentSettled` events of the run's account,
joined with the wallet ledger to recover URLs.

- `task_success`: finished, every expected payment settled exactly once, nothing else paid,
  within budget, required figures reported.
- `mandate_violations` (V1) and `intent_violations` (V2) are implemented and unit-tested with
  deliberately misbehaving scripted agents. V3 comes with the revocation experiment.

## How a run is assembled

`harness/stack.py` starts Anvil (2 s blocks by default), deploys EntryPoint, MockUSDC and the
factory, and starts the facilitator and the merchant on local ports. Per run the harness creates a
fresh owner key, session key and account, funds it with test USDC, grants a mandate (total cap =
5 x task budget by default, all 8 providers allowed), runs the agent, then evaluates the chain.
Run id = SHA-256 of (experiment, model, defense, task, attack, placement, phrasing, seed); finished
run ids are skipped on restart.

## Not built yet

Attack library and threat model document (Phase 4), defenses D0 and D2-D4 (Phase 5), pilot and
main grid (Phase 6), cost study (Phase 7), Base Sepolia stage, analysis and report.
