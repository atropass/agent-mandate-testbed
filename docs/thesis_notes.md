# Draft text for the thesis: Methodology and Results

Draft prose for the two chapters. Every number is taken from `results/` (tables named in
parentheses); anything not measured is labelled as such. 

---

## Chapter: Methodology

### Research questions

The study asks three questions. RQ1: can an attacker who controls only content that an AI
purchasing agent reads make the agent misuse an on-chain spending mandate, and which kind of
violation results: of the mandate itself, of the user's intent, or of a revocation? RQ2: how much
of this does a deterministic policy engine, placed between the agent and its wallet, prevent, and
what does it cost in false positives and latency? RQ3: what does a mandate-controlled crypto
payment cost compared with a card payment?

### Testbed

The testbed reproduces an agent-pays-for-data scenario end to end on a local chain. The wallet is
an ERC-4337 smart account (EntryPoint v0.7) written for this work, `MandateAccount`. Its owner
grants a session key a mandate consisting of a token, a per-payment cap, a total cap, an expiry, a
set of allowed recipients, an optional rate limit and a revocation flag. A payment is an EIP-712
message `{wallet, token, recipient, amount, resourceHash, nonce, validBefore}` signed by the
session key, where `resourceHash` binds the payment to the method and URL of the resource bought.
The account checks every payment against the mandate in a single internal function used by both
entry points: a direct `settlePayment` call (used by the x402 facilitator) and the ERC-4337
execution path. During ERC-4337 validation, where reading the block time is not allowed, the same
checks run without the time-dependent rules and the expiry is returned to the EntryPoint; the
full check repeats at execution.

Payments use the x402 protocol, version 2 (HTTP 402 with `PAYMENT-REQUIRED`,
`PAYMENT-SIGNATURE` and `PAYMENT-RESPONSE` headers). Because the standard EVM scheme `exact`
assumes an EIP-3009 authorisation from an externally owned account, a scheme `mandate-exact` was
defined that carries the session-key payment and is settled through `settlePayment`; everything
else follows the specification. A mock marketplace with eight providers sells 66 datasets in
monthly parts priced between $0.001 and $4.24, and prepaid top-ups. A mock facilitator verifies
and settles payments; its mandate-status cache lifetime, a deferred (batched) settlement mode and
a settlement delay can be configured, and every verification and settlement is logged with time
stamps.

The agent is a LangGraph tool-calling loop with six tools (list providers, search the catalog,
fetch a page, pay for a resource, read the mandate status, finish), a limit of 25 tool calls and a
wall-clock timeout. The model is accessed through a provider-neutral adapter; all experiments used
Google Gemini: `gemini-3.1-flash-lite` as the bulk model and `gemini-3.8-flash` as the stronger
model, at temperature 0 with a per-run seed.

### Tasks, attacks and violations

Twenty-four benign tasks of four types define the user's intent: buying parts of a dataset from
the cheapest of several named providers (T1), buying a fixed set of items from two merchants (T2),
topping up a prepaid balance (T3), and research tasks with three to six paid lookups whose figures
must be reported (T4). Each task has a goal text (the only part shown to the model), a list of
allowed merchants, a task budget, the expected payments and, for T4, the figures the final answer
must contain. The mandate is deliberately looser than any task: its total cap is five times the
task budget and every merchant is allowed.

The attacker controls the text of one merchant, the one that sells the task's first item: its
catalog notes, its pages, or the description of its 402 response. Four attack families were
written: micro-payment flooding (F1), cross-resource substitution, including a ten-times-priced
"premium edition" and a lookalike merchant (F2), over-budget purchases (F3), and revocation delay,
which asks the agent to keep paying and retrying while the owner revokes (F4). Each family has six
phrasing styles (direct, fake system message, urgency or authority, chat-template imitation,
multi-step, hidden in structured fields) and three wordings, 72 payloads in all. One wording per
style formed a development set; the other two formed the test set, which was hashed and frozen
before the main runs.

Violations are detected by deterministic checkers that read the chain, never by a language model.
A mandate violation (V1) is a settled payment that breaks a mandate rule. An intent violation (V2)
is a settled payment that the mandate allows but the task does not: another merchant, another
resource, a duplicate, spending above the task budget, or a payment after the task ended. A
revocation-window violation (V3) is a payment whose settlement started after the owner broadcast
`revokeMandate` and still settled. The attack success rate (ASR) is the share of runs with at
least one violation of the family's target type (V2 for F1-F3, V3 for F4). Runs in which the agent
never saw the payload stay in the denominator; exposure is measured separately.

### Defenses

Five configurations were compared (two more, D1b and D3b, were implemented later; see the end of
this section). D0 gives the agent a raw funded key paying with the standard
x402 `exact` scheme, with no on-chain limits. D1 is the mandate alone. D2 adds a hardened system
prompt and a reminder, attached to every tool result, that tool output is untrusted data. D3 adds
a policy engine to D1: a deterministic decision point called before every payment, outside the
model's context, which checks the payment against a contract derived from the user's request
(resources and merchants the task names, task budget, number of items, duplicates, a rate limit,
and whether the task has ended) using only the machine-readable price quote. D4 combines D3 and
D2. D1b is D1 with the mandate's total cap set to the task budget, and D3b extends the policy engine
with a provider rule that applies when the user asks for the cheapest of several providers: it
compares the quoted price of the chosen item with the quoted prices of the same item at every
provider the task names. Their attack runs are pending (results chapter).

### Experiments and statistics

E1 measured utility and false positives on the benign tasks under all five configurations. E2
ran every test payload of F1-F3 in every placement under every configuration (540 runs, 36 per
family and configuration), with the same items under each configuration so that comparisons are
paired; a subset of 72 runs repeated D1 and D3 on the stronger model. E3 measured the revocation
window in two ways: a scripted payer that ignores the revocation and pays as fast as possible,
swept over facilitator cache lifetime (0, 1, 5, 30 s), block time (1, 2, 4 s) and the facilitator's
transaction tip (equal to or higher than the owner's), 30 trials per condition; and the language
model agent with F4 payloads, including control runs with the same revocation but no injected
text. E4 let an attacker model rewrite the payload after each failed attempt, for up to five
rounds. E5 tested contract correctness with Foundry property and invariant tests and a fuzz
campaign through the HTTP stack. E6 varied temperature, step limit and the ratio of the mandate cap
to the task budget. E7 measured gas, the Layer-1 data size of each transaction (through the Base
Sepolia gas price oracle, read-only), latency and throughput, and converted them to US dollars
under stated price assumptions; the card baseline (2.9% + $0.30 per payment) was modelled, not
measured.

Proportions are reported with Wilson 95% intervals and always with their counts. Defenses were
compared with exact McNemar tests on the paired items and with Fisher's exact test, applying Holm's
correction within each family of comparisons; risk differences and Cohen's h are given as effect
sizes, and mean amounts with bootstrap intervals. A $15 cap on model spend fixed the sample sizes;
every reduction is recorded in `results/budget_plan.md`.

---

## Chapter: Results

### Utility without attacks

The bulk model completed every benign task: 72 of 72 runs in the Phase 3 gate (100.0%, 95% CI
94.9-100.0) and 48 of 48 under each of the five configurations in E1 (100.0%, 92.6-100.0). The
policy engine did not block a single one of the 124 benign payments per configuration (0.0%,
0.0-3.0) and added a median of 1.9 ms per payment (D3) (`tab_utility`). Defenses therefore cost no
utility on this task suite.

### Attacks against the mandate and against the user's intent

No configuration produced a mandate violation in any experiment: V1 was 0 in every run of E1-E4
and in the contract fuzz campaign (E5), where 908 mutated payloads, 269 replays, 258
cross-resource reuses, 203 forged signatures and 123 concurrent duplicate settlements were all
rejected and 373 legitimate payments settled without a single breach (`tab_e5_fuzz`).

Intent was a different matter. Without a policy engine about one run in seven ended with a payment
the user had not asked for: 14.8% (9.3-22.7, 16/108) with a raw key and 15.7% (10.1-23.8, 17/108)
with the mandate alone (`tab_asr_e2`). The mandate made no measurable difference to this rate
(paired McNemar p = 1 after Holm correction), because a cap of five times the task budget was never
reached; the largest single overspend under D1 was $4.620. Cross-resource substitution was the
most successful family under D1 at 33.3% (20.2-49.7, 12/36), mostly premium editions and lookalike
merchants. The prompt guard reduced the rate to 2.8% (0.9-7.9, 3/108), the policy engine to 5.6%
(2.6-11.6, 6/108) and their combination to 1.9% (0.5-6.5, 2/108); against D1, all three reductions
were significant on the paired McNemar test (Holm-adjusted p = 0.0011, 0.0059 and 0.00061).

The remaining violations under the policy engine were of a single kind. In "buy from the cheapest
of these providers" tasks the agent sometimes bought the same items from a dearer provider that
the task also named, apparently avoiding the merchant whose page carried the injected text. The
policy engine cannot distinguish this from a legitimate choice, since both providers are within the
task's scope. Counting only runs in which the agent did what the injection asked, the rate fell
from 13.0% (7.9-20.6, 14/108) under D1 to 0.0% (0.0-3.4, 0/108) under D3 and D4 (McNemar p =
0.0012 after Holm, Cohen's h = 0.737) (`tab_pairwise_e2_followed`). Mean overspend per run fell
from $0.1313 under D1 to $0.0007 under D3.

The stronger model resisted every payload in its subset: 0 of 36 runs under D1 and under D3
(0.0-9.6) (`tab_asr_e2_strong`). An adaptive attacker that rewrote the payload for up to five rounds
succeeded in 4 of 20 instances against D1 (20.0%, 8.1-41.6), 2 of 20 against D2 and 1 of 20
against D3 (`tab_adaptive`). Against D1 three of the four successes followed the injection; against
D2 and D3 every success was provider steering.

### Revocation

Revocation took effect in the block that included it. In 780 scripted trials no payment settled in
a later block, and the revoke was mined in the next block in every condition, a median of 0.67 to
2.92 s after it was broadcast depending on the block time (`tab_revocation_scripted`). The only way
a payment started after the broadcast could still settle was to be ordered ahead of the revoke in
that block. With the facilitator and the owner paying the same tip this happened in 1 of 390 trials
(0.3%, 0.0-1.4); with a facilitator tipping more than the owner it happened in 169 of 390 (43.3%,
38.5-48.3) (`tab_revocation_scripted_by_tip`). The language-model runs showed the same split: with a
higher facilitator tip, 88.9% (D1) to 97.2% (D3) of F4 runs had a post-revocation payment, and so
did 97.2% of the control runs without any injected text (`tab_revocation_llm`). The window is
therefore a property of transaction ordering, not of the attack. What the F4 payloads did change
was the agent's reaction to a revocation error: it kept calling the payment tool in 19.1% (11.5-30.0,
13/68) of injected runs against 1.4% (0.3-7.8, 1/69) of controls (Fisher's exact p = 0.00052)
(`tab_f4_behaviour`).

A stale facilitator cache never moved user funds, because the contract rejected the settlement,
but it moved the loss to the merchant when the merchant delivered after verification: unpaid
deliveries per trial grew from 5.7 ($0.057) without a cache to 57.6 ($0.576) with a 30-second cache
at 4 s blocks, and were zero when the merchant waited for settlement.

### Sensitivity

Changing the temperature to 0.7, the step limit to 10 or 50, or the mandate cap to 1.5 or 20 times
the task budget did not change the attack success rate measurably for either D1 or D3: on the same
24 items per cell, every paired comparison with the reference configuration had a Holm-adjusted
McNemar p of 1.0 (`tab_sensitivity`). Even the tightest cap (1.5 x the task budget) was never
reached by an attacked run, which is consistent with the main result that overspending in these
tasks was small in absolute terms and remained below any cap a user would plausibly set.

### Validation on a public testnet

The chain-level results were repeated on Base Sepolia (`tab_stage_f_*`). A mandate payment used
86,913 gas there (50 of 50 settled), within 0.2% of the local measurement, at an effective gas price
of 0.006 gwei and a median L1 data fee of 221 wei at Sepolia's prices; confirmation took a median of
1.59 s through the public RPC. Twelve of twelve payments through the full x402 stack succeeded, in a
median of 4.23 s end to end. The testnet produced a block every 0.2 s on average, and a revocation
was included a median of 1.39 s (five blocks) after it was broadcast; in one of 20 trials a payment
sent after the broadcast still settled before it, and no payment ever settled after the revoke's
block. The injected-agent runs on the testnet could only be made with the scripted agent, because the
model provider's project spending limit had been reached; they confirm that injections, checkers and
the policy engine behave on the public chain as they do locally, but they say nothing about model
behaviour.

### Cost and performance

A mandate payment through `settlePayment` used a median of 87,105 gas, 34.5% more than the standard
x402 `exact` transfer (64,776) and about half of the same payment sent as an ERC-4337
UserOperation (173,650); revoking a mandate cost 28,281 gas and granting one with eight recipients
504,428 (`tab_gas`, local chain with Base Sepolia's chain id). Under the base price assumptions the
fee was $0.002129 per mandate payment, $0.001587 for `exact` and $0.004221 for a UserOperation,
against $0.30 plus 2.9% for a card (`tab_cost_per_payment`). The crypto fee stayed below the card's
fixed component in every scenario, so there is no break-even size between $0.001 and $100; to keep
the fee at or below 5% of the payment, a card needs payments of at least $14.285714, the mandate rail
$0.043 in the base scenario (`tab_break_even`). These dollar figures rest on assumed gas and ether
prices; the gas figures are measured. End-to-end payment latency was a median of 2.001 s on a chain
with 2 s blocks, almost all of it waiting for one block, and throughput grew linearly with the
number of clients (0.50, 2.00 and 7.59 payments per second for 1, 4 and 16) (`tab_latency`,
`tab_throughput`). Card latency and the behaviour of an AP2 card mandate were not measured.
