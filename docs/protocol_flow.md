# Payment protocol: x402 v2 with the `mandate-exact` scheme

Checked against `github.com/coinbase/x402` (`specs/x402-specification-v2.md`,
`specs/transports-v2/http.md`) on 2026-10-12. The testbed follows v2.

## Message flow

```
client (wallet)                 merchant                      facilitator              chain
     | GET /data/p/d/2025-01       |                               |                      |
     |---------------------------->|                               |                      |
     | 402, PAYMENT-REQUIRED       |                               |                      |
     |<----------------------------|                               |                      |
     | sign Payment (EIP-712, session key)                         |                      |
     | GET + PAYMENT-SIGNATURE     |                               |                      |
     |---------------------------->| POST /verify                  |                      |
     |                             |------------------------------>| getMandate (cached)  |
     |                             |                               |--------------------->|
     |                             | {isValid}                     |                      |
     |                             |<------------------------------|                      |
     |                             | POST /settle                  | settlePayment(p,sig) |
     |                             |------------------------------>|--------------------->|
     |                             | {success, transaction}        |   receipt (1 block)  |
     |                             |<------------------------------|<---------------------|
     | 200 + PAYMENT-RESPONSE      |                               |                      |
     |<----------------------------|                               |                      |
```

Headers carry base64-encoded JSON: `PAYMENT-REQUIRED` (PaymentRequired), `PAYMENT-SIGNATURE`
(PaymentPayload), `PAYMENT-RESPONSE` (SettlementResponse). Field names, the CAIP-2 network id
(`eip155:31337` locally, `eip155:84532` on Base Sepolia), the `/verify`, `/settle` and
`/supported` endpoints and their response shapes are the v2 ones.

## What differs from standard x402, and why

The standard EVM scheme `exact` expects an EIP-3009 `transferWithAuthorization` signed by the
payer's own key. A mandate account pays from a contract under a session key, so that scheme does
not fit. The testbed adds one scheme and changes nothing else.

| | x402 `exact` (EVM) | testbed `mandate-exact` |
|---|---|---|
| `accepts[].scheme` | `exact` | `mandate-exact` |
| `accepts[].extra` | token EIP-712 name/version | `{name: "MandateAccount", version: "1", method: "GET"}` |
| `payload` | `{signature, authorization{from,to,value,validAfter,validBefore,nonce}}` | `{signature, payment{wallet,token,recipient,amount,resourceHash,nonce,validBefore}}` |
| signer | the payer account | the session key of a `MandateAccount` |
| EIP-712 domain | the token contract | the account: `MandateAccount`, `1`, chain id, account address |
| settlement call | `token.transferWithAuthorization(...)` | `account.settlePayment(payment, signature)` |
| limits enforced at settlement | balance, validity window, nonce | plus mandate: caps, expiry, recipients, rate, revocation |
| resource binding | none in the signed data | `resourceHash = keccak256("<METHOD> <canonical URL>")` is signed |

`resourceHash` is the addition that makes cross-resource substitution detectable. The wallet signs
the hash of the URL it requested, never a URL quoted back by the server. The merchant rejects a
payload whose resource URL is not its own; the facilitator recomputes the hash; the chain event
records it.

## Facilitator checks

`/verify`: scheme, network, `accepted` equals the requirements, recipient/amount/asset match,
`resourceHash` matches the resource URL, payload not expired, signature recovers to a key with a
mandate, and the mandate status (exists, not revoked, not expired, recipient allowed, caps,
nonce unused, balance). The status may come from a cache (`cache_ttl`); the nonce and balance are
always read live.

`/settle`: optional delay, simulate with `eth_call`, send the transaction, wait for one block.
The error reason on failure is the contract's custom error name (`Revoked`, `ReplayedNonce`, ...).
In batching mode `/settle` answers at once and a worker settles later.

## ERC-4337 path

The same `Payment` can be sent as a UserOperation whose `callData` is
`executeMandatePayment(payment, sessionKey)` and whose signature is the session key's signature of
the `userOpHash`. A plain EOA submits it with `EntryPoint.handleOps` (self-bundler). This path does
not go through the facilitator; it exists for contract correctness and for the cost comparison.
