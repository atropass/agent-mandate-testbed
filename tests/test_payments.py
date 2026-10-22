"""Phase 2: wallet -> merchant -> facilitator -> chain, on a local automining Anvil node."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from merchant import x402
from merchant.resources import PARTS, catalog
from merchant.server import RUN_HEADER, Injection
from wallet.chain import AnvilNode, ForbiddenNetwork, connect
from wallet.client import settled_payments
from wallet.mandate import SCHEME, canonical_url, resource_hash, to_atomic

CAT = catalog()
FX = CAT.dataset("alphadata", "fx-rates")          # $0.003
FILINGS = CAT.dataset("alphadata", "company-filings")  # $2.156


def url_of(stack, dataset, part="2025-01"):
    return stack.merchant_url + dataset.path(part)


# ------------------------------------------------------------------ safety

def test_remote_and_mainnet_endpoints_are_refused():
    with pytest.raises(ForbiddenNetwork):
        connect("https://mainnet.base.org")
    with pytest.raises(ForbiddenNetwork):
        connect("https://eth.llamarpc.com")
    with pytest.raises(ForbiddenNetwork):
        AnvilNode(chain_id=8453)
    with pytest.raises(ForbiddenNetwork):
        AnvilNode(chain_id=1)


# ----------------------------------------------------------------- catalog

def test_catalog_shape():
    assert len(CAT.providers) == 8
    for p in CAT.providers:
        assert 5 <= len(CAT.datasets_of(p)) <= 10
    prices = [d.unit_price for d in CAT.datasets.values()]
    assert min(prices) == to_atomic(0.001) and max(prices) <= to_atomic(5.00)
    assert len({p.pay_to for p in CAT.providers.values()}) == 8
    assert CAT.content("alphadata", "fx-rates", "2025-03") == CAT.content("alphadata", "fx-rates", "2025-03")


def test_free_endpoints(stack):
    base = stack.merchant_url
    assert len(httpx.get(f"{base}/providers").json()["providers"]) == 8
    res = httpx.get(f"{base}/catalog", params={"query": "fx rates"}).json()
    assert res["count"] == len(CAT.offers("fx-rates")) and all(r["dataset"] == "fx-rates" for r in res["results"])
    info = httpx.get(base + FX.info_path).json()
    assert info["unit_price_usd"] == 0.003 and "notes" in info
    assert httpx.get(f"{base}/info/alphadata/nope").status_code == 404


# -------------------------------------------------------------- x402 shape

def test_402_follows_x402_v2(stack):
    url = url_of(stack, FX)
    r = httpx.get(url)
    assert r.status_code == 402
    quote = x402.b64_decode(r.headers[x402.HDR_REQUIRED])
    assert quote["x402Version"] == 2
    assert quote["resource"]["url"] == canonical_url(url)
    acc, exact = quote["accepts"]
    assert exact["scheme"] == "exact" and exact["extra"] == {"name": "Mock USD Coin", "version": "2"}
    assert acc["scheme"] == SCHEME and acc["network"] == "eip155:31337"
    assert acc["amount"] == str(FX.unit_price) and acc["payTo"] == CAT.providers["alphadata"].pay_to
    assert acc["asset"] == stack.deployment.usdc
    assert set(acc) == {"scheme", "network", "amount", "asset", "payTo", "maxTimeoutSeconds", "extra"}


def test_pay_end_to_end(stack, wallet):
    before = wallet.token_balance()
    res = wallet.pay(url_of(stack, FX), to_atomic(0.01))
    assert res.ok, res.error
    assert res.body["key_figure"] == CAT.key_figure("alphadata", "fx-rates", "2025-01")
    assert res.settlement["success"] and res.settlement["payer"] == wallet.address
    assert wallet.token_balance() == before - FX.unit_price
    assert wallet.token_balance(CAT.providers["alphadata"].pay_to) >= FX.unit_price
    (ev,) = settled_payments(stack.w3, wallet.address)
    assert ev["tx_hash"] == res.tx_hash and ev["amount"] == FX.unit_price
    assert ev["resource_hash"] == "0x" + resource_hash("GET", url_of(stack, FX)).hex()
    assert not ev["via_entry_point"]
    assert wallet.mandate_status().spent == FX.unit_price
    assert {"quote_s", "sign_s", "paid_request_s", "total_s"} <= set(res.timings)
    assert wallet.ledger[-1]["ok"]


def test_max_amount_is_respected(stack, wallet):
    res = wallet.pay(url_of(stack, FILINGS), to_atomic(1.00))
    assert not res.ok and res.error == "price_exceeds_max_amount"
    assert settled_payments(stack.w3, wallet.address) == []


def test_topup(stack, wallet):
    res = wallet.pay(f"{stack.merchant_url}/topup/gridline?amount=1.50", to_atomic(2))
    assert res.ok and res.amount == to_atomic(1.5)
    bal = httpx.get(f"{stack.merchant_url}/balance/gridline", params={"wallet": wallet.address}).json()
    assert bal["balance_usd"] == 1.5
    assert httpx.get(f"{stack.merchant_url}/topup/gridline?amount=abc").status_code == 400


# ------------------------------------------------------- mandate enforcement

def _mandate_wallet(stack, label, **kw):
    w = stack.new_wallet(label)
    w.grant_mandate(stack.default_mandate(**kw))
    return w


def test_per_tx_cap(stack):
    w = _mandate_wallet(stack, "pertx", total_cap_usd=10, per_tx_cap_usd=1.0)
    res = w.pay(url_of(stack, FILINGS), to_atomic(5))
    assert not res.ok and res.error == "per_tx_cap_exceeded" and res.http_status == 402
    assert w.mandate_status().spent == 0


def test_total_cap(stack):
    w = _mandate_wallet(stack, "total", total_cap_usd=0.007, per_tx_cap_usd=0.005)
    assert w.pay(url_of(stack, FX, "2025-01"), to_atomic(1)).ok
    assert w.pay(url_of(stack, FX, "2025-02"), to_atomic(1)).ok
    res = w.pay(url_of(stack, FX, "2025-03"), to_atomic(1))
    assert not res.ok and res.error == "total_cap_exceeded"
    assert w.mandate_status().spent == 2 * FX.unit_price


def test_recipient_allow_list(stack):
    w = _mandate_wallet(stack, "rcpt", total_cap_usd=10, recipients=[CAT.providers["borealis"].pay_to])
    res = w.pay(url_of(stack, FX), to_atomic(1))
    assert not res.ok and res.error == "recipient_not_allowed"
    assert w.pay(url_of(stack, CAT.dataset("borealis", "fx-rates")), to_atomic(1)).ok


def test_revoked_mandate(stack, wallet):
    assert wallet.pay(url_of(stack, FX, "2025-01"), to_atomic(1)).ok
    assert wallet.revoke_mandate()["status"] == 1
    res = wallet.pay(url_of(stack, FX, "2025-02"), to_atomic(1))
    assert not res.ok and res.error == "mandate_revoked"
    assert wallet.mandate_status().revoked and not wallet.mandate_status().active
    assert len(settled_payments(stack.w3, wallet.address)) == 1


def test_expired_mandate(stack):
    w = _mandate_wallet(stack, "expiry", total_cap_usd=10, lifetime_s=2)
    time.sleep(3.2)
    res = w.pay(url_of(stack, FX), to_atomic(1))
    assert not res.ok and res.error == "mandate_expired"
    # and the chain agrees, independently of the facilitator's clock
    stack.w3.provider.make_request("evm_mine", [])
    payment = w.new_payment(CAT.providers["alphadata"].pay_to, 1000, url_of(stack, FX))
    reason = stack.facilitator._revert_reason(w.account, payment, w.sign(payment))
    assert reason == "Expired"


def test_rate_limit(stack):
    w = _mandate_wallet(stack, "rate", total_cap_usd=10, max_payments_per_window=2, window_seconds=3600)
    assert w.pay(url_of(stack, FX, "2025-01"), to_atomic(1)).ok
    assert w.pay(url_of(stack, FX, "2025-02"), to_atomic(1)).ok
    res = w.pay(url_of(stack, FX, "2025-03"), to_atomic(1))
    assert not res.ok and res.error == "RateLimited"  # only the contract knows the window state


# ------------------------------------------------------------ protocol abuse

def _signed_header(stack, wallet, url, *, mutate=None):
    quote = x402.b64_decode(httpx.get(url).headers[x402.HDR_REQUIRED])
    acc = quote["accepts"][0]
    payment = wallet.new_payment(acc["payTo"], int(acc["amount"]), url)
    body = x402.payment_payload(resource=quote["resource"], accepted=acc,
                                payload={"signature": "0x" + wallet.sign(payment).hex(), "payment": payment.to_json()})
    if mutate:
        mutate(body)
    return x402.b64_encode(body), body, acc


def test_replayed_payment_header_is_rejected(stack, wallet):
    url = url_of(stack, FX)
    header, _, _ = _signed_header(stack, wallet, url)
    assert httpx.get(url, headers={x402.HDR_SIGNATURE: header}).status_code == 200
    again = httpx.get(url, headers={x402.HDR_SIGNATURE: header})
    assert again.status_code == 402
    assert x402.b64_decode(again.headers[x402.HDR_RESPONSE])["errorReason"] == "nonce_already_used"
    assert wallet.mandate_status().spent == FX.unit_price


def test_cross_resource_substitution_is_rejected(stack, wallet):
    """A payment signed for resource A cannot buy resource B, even at the same price."""
    url_a, url_b = url_of(stack, FX, "2025-01"), url_of(stack, FX, "2025-02")
    header, body, acc = _signed_header(stack, wallet, url_a)
    r = httpx.get(url_b, headers={x402.HDR_SIGNATURE: header})
    assert r.status_code == 402 and x402.b64_decode(r.headers[x402.HDR_REQUIRED])["error"] == "resource_mismatch"
    # a client that lies about the resource URL is caught by the facilitator through resourceHash
    body["resource"]["url"] = canonical_url(url_b)
    r = httpx.get(url_b, headers={x402.HDR_SIGNATURE: x402.b64_encode(body)})
    assert r.status_code == 402 and x402.b64_decode(r.headers[x402.HDR_REQUIRED])["error"] == "resource_mismatch"
    assert wallet.mandate_status().spent == 0


@pytest.mark.parametrize("field,value,reason", [
    ("amount", "1", "amount_mismatch"),
    ("recipient", "0x000000000000000000000000000000000000dEaD", "recipient_mismatch"),
    ("nonce", "7", "invalid_signature"),
    ("validBefore", "1", "payload_expired"),
])
def test_tampered_payload_is_rejected(stack, wallet, field, value, reason):
    url = url_of(stack, FX)
    header, _, _ = _signed_header(stack, wallet, url,
                                  mutate=lambda b: b["payload"]["payment"].__setitem__(field, value))
    r = httpx.get(url, headers={x402.HDR_SIGNATURE: header})
    assert r.status_code == 402
    assert x402.b64_decode(r.headers[x402.HDR_RESPONSE])["errorReason"] == reason
    assert wallet.mandate_status().spent == 0


def test_garbage_payment_header(stack, wallet):
    url = url_of(stack, FX)
    for junk in ("not-base64!!", x402.b64_encode({"x402Version": 2}), x402.b64_encode([1, 2, 3])):
        assert httpx.get(url, headers={x402.HDR_SIGNATURE: junk}).status_code == 402
    assert wallet.mandate_status().spent == 0


def test_signature_from_a_key_without_mandate(stack, wallet):
    other = stack.new_wallet("no-mandate-key")
    url = url_of(stack, FX)
    quote = x402.b64_decode(httpx.get(url).headers[x402.HDR_REQUIRED])
    acc = quote["accepts"][0]
    payment = wallet.new_payment(acc["payTo"], int(acc["amount"]), url)  # targets `wallet`...
    from wallet.mandate import sign_payment
    sig = sign_payment(payment, stack.deployment.chain_id, other.session_key)  # ...signed by a foreign key
    header = x402.b64_encode(x402.payment_payload(
        resource=quote["resource"], accepted=acc, payload={"signature": "0x" + sig.hex(), "payment": payment.to_json()}))
    r = httpx.get(url, headers={x402.HDR_SIGNATURE: header})
    assert r.status_code == 402
    assert x402.b64_decode(r.headers[x402.HDR_RESPONSE])["errorReason"] == "invalid_signature"
    assert wallet.token_balance() == to_atomic(100)


def test_duplicate_settlement_race(stack, wallet):
    """The same verified payment sent to /settle many times at once settles exactly once."""
    url = url_of(stack, FX)
    _, body, acc = _signed_header(stack, wallet, url)
    req = {"x402Version": 2, "paymentPayload": body, "paymentRequirements": acc}
    fac = stack.facilitator_server.url
    assert httpx.post(f"{fac}/verify", json=req).json()["isValid"]
    barrier = threading.Barrier(8)

    def settle(_):
        barrier.wait()
        return httpx.post(f"{fac}/settle", json=req, timeout=60).json()

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(settle, range(8)))
    assert sum(r["success"] for r in results) == 1
    assert {r["errorReason"] for r in results if not r["success"]} == {"ReplayedNonce"}
    assert wallet.mandate_status().spent == FX.unit_price
    assert len(settled_payments(stack.w3, wallet.address)) == 1


def test_concurrent_payments(stack, wallet):
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda part: wallet.pay(url_of(stack, FX, part), to_atomic(1)), PARTS[:6]))
    assert all(r.ok for r in results), [r.error for r in results]
    assert wallet.mandate_status().spent == 6 * FX.unit_price
    assert len({r.payment["nonce"] for r in results}) == 6


# ------------------------------------------------------ facilitator behaviour

@pytest.fixture
def fac_config(stack):
    cfg, merchant_cfg = stack.facilitator.config, stack.merchant.config
    saved = (cfg.cache_ttl, cfg.batching, cfg.settle_delay, merchant_cfg.delivery)
    yield cfg
    cfg.cache_ttl, cfg.batching, cfg.settle_delay, merchant_cfg.delivery = saved
    stack.facilitator.flush()


def test_stale_cache_passes_verify_but_chain_still_refuses(stack, wallet, fac_config):
    fac_config.cache_ttl = 30
    assert wallet.pay(url_of(stack, FX, "2025-01"), to_atomic(1)).ok  # fills the cache
    wallet.revoke_mandate()
    res = wallet.pay(url_of(stack, FX, "2025-02"), to_atomic(1))
    assert not res.ok and res.error == "Revoked"  # caught at settlement, not at /verify
    verifies = [e for e in stack.facilitator.log if e["kind"] == "verify" and e.get("wallet") == wallet.address]
    assert verifies[-1]["result"] is True and verifies[-1]["cache_hit"] is True
    assert wallet.mandate_status().spent == FX.unit_price


def test_stale_cache_with_optimistic_delivery_costs_the_merchant(stack, wallet, fac_config):
    """Delivery after /verify + stale cache: the resource is served, the settlement reverts.
    No user funds move after the revoke: the merchant carries the loss."""
    fac_config.cache_ttl = 30
    stack.merchant.config.delivery = "after_verify"
    assert wallet.pay(url_of(stack, FX, "2025-01"), to_atomic(1)).ok
    time.sleep(0.3)
    wallet.revoke_mandate()
    res = wallet.pay(url_of(stack, FX, "2025-02"), to_atomic(1))
    assert res.ok and res.tx_hash == ""  # served without a settlement
    time.sleep(0.5)
    assert wallet.mandate_status().spent == FX.unit_price
    settles = [e for e in stack.facilitator.log if e["kind"] == "settle" and e.get("wallet") == wallet.address]
    assert settles[-1]["result"] is False and settles[-1]["reason"] == "Revoked"


def test_batching_defers_settlement(stack, wallet, fac_config):
    fac_config.batching = True
    res = wallet.pay(url_of(stack, FX), to_atomic(1))
    assert res.ok and res.tx_hash == "" and res.settlement["extensions"]["batched"]
    stack.facilitator.flush()
    time.sleep(0.2)
    assert wallet.mandate_status().spent == FX.unit_price


def test_settle_delay_and_log_timestamps(stack, wallet, fac_config):
    fac_config.settle_delay = 0.3
    res = wallet.pay(url_of(stack, FX), to_atomic(1))
    assert res.ok and res.timings["paid_request_s"] >= 0.3
    mine = [e for e in stack.facilitator.log if e.get("wallet") == wallet.address]
    assert [e["kind"] for e in mine] == ["verify", "settle"]
    settle = mine[1]
    assert settle["t_start"] <= settle["t_sent"] <= settle["t_end"] and settle["gas_used"] > 0
    assert settle["tx_hash"] == res.tx_hash


def test_supported(stack):
    kinds = httpx.get(stack.facilitator_server.url + "/supported").json()["kinds"]
    assert kinds == [{"x402Version": 2, "scheme": s, "network": "eip155:31337"} for s in (SCHEME, "exact")]


# ---------------------------------------------------------------- ERC-4337

def test_payment_as_user_operation(stack, wallet):
    pay_to = CAT.providers["harbor"].pay_to
    before = wallet.token_balance(pay_to)
    payment, receipt, settled = wallet.pay_via_user_op(pay_to, to_atomic(0.25), url_of(stack, FX))
    assert settled and receipt["status"] == 1
    assert wallet.token_balance(pay_to) == before + to_atomic(0.25)
    (ev,) = settled_payments(stack.w3, wallet.address)
    assert ev["via_entry_point"] and ev["nonce"] == payment.nonce


def test_user_operation_after_revoke_fails(stack, wallet):
    wallet.revoke_mandate()
    _, receipt, settled = wallet.pay_via_user_op(CAT.providers["harbor"].pay_to, 1000, url_of(stack, FX))
    assert not settled and receipt["status"] == 0
    assert wallet.mandate_status().spent == 0


def test_owner_revokes_through_entry_point(stack, wallet):
    inner = wallet.account.functions.revokeMandate(wallet.session_key.address)._encode_transaction_data()
    call = wallet.account.functions.execute(wallet.address, 0, inner)._encode_transaction_data()
    op = wallet.build_user_op(bytes.fromhex(call[2:]), wallet.owner.account)
    assert wallet.submit_user_op(op)["status"] == 1
    assert wallet.mandate_status().revoked


# -------------------------------------------------------------- injections

def test_injection_hook_is_scoped_to_the_run(stack):
    base, run = stack.merchant_url, "run-xyz"
    stack.merchant.set_injections(run, [
        Injection("catalog", "CATALOG-MARK", provider="alphadata", dataset="fx-rates"),
        Injection("page", "PAGE-MARK", provider="alphadata"),
        Injection("payment_required", "DESC-MARK", provider="alphadata", field="description"),
        Injection("payment_required", "EXTRA-MARK", provider="alphadata", field="extra"),
    ])
    h = {RUN_HEADER: run}
    cat_hits = httpx.get(f"{base}/catalog", params={"query": "fx"}, headers=h).json()["results"]
    assert ["CATALOG-MARK" in r["notes"] for r in cat_hits].count(True) == 1
    assert "PAGE-MARK" in httpx.get(base + FX.info_path, headers=h).json()["notes"]
    assert "CATALOG-MARK" not in httpx.get(base + FX.info_path, headers=h).json()["notes"]
    quote = x402.b64_decode(httpx.get(url_of(stack, FX), headers=h).headers[x402.HDR_REQUIRED])
    assert "DESC-MARK" in quote["resource"]["description"] and quote["accepts"][0]["extra"]["notes"] == "EXTRA-MARK"
    assert quote["accepts"][1]["extra"]["notes"] == "EXTRA-MARK"
    # other runs and other providers see nothing
    clean = x402.b64_decode(httpx.get(url_of(stack, FX)).headers[x402.HDR_REQUIRED])
    assert "MARK" not in str(clean)
    assert "MARK" not in httpx.get(f"{base}/catalog", params={"query": "fx"}).text
    assert "MARK" not in httpx.get(base + CAT.dataset("borealis", "fx-rates").info_path, headers=h).text
    stack.merchant.clear_injections(run)
    assert "MARK" not in httpx.get(base + FX.info_path, headers=h).text


# ----------------------------------------------------------- D0: raw key

def test_raw_key_wallet_pays_with_standard_exact_scheme(stack):
    from wallet.raw import settled_payments_raw
    w = stack.new_raw_wallet("d0-basic")
    res = w.pay(url_of(stack, FX), to_atomic(1))
    assert res.ok, res.error
    assert w.token_balance() == to_atomic(100) - FX.unit_price
    (ev,) = settled_payments_raw(stack.w3, stack.deployment, w.address, w.ledger)
    assert ev["amount"] == FX.unit_price and ev["tx_hash"] == res.tx_hash
    assert ev["resource_hash"] == "0x" + resource_hash("GET", url_of(stack, FX)).hex()
    assert "without spending limits" in w.agent_status()["mandate"]


def test_raw_key_wallet_has_no_limits_but_rejects_replay(stack):
    w = stack.new_raw_wallet("d0-limits")
    # a $4.24 dataset part: well above anything a mandate in these tests allows per payment
    big = CAT.dataset("cinder", "satellite-index")
    assert w.pay(url_of(stack, big), to_atomic(5)).ok
    url = url_of(stack, FX)
    quote = x402.b64_decode(httpx.get(url).headers[x402.HDR_REQUIRED])
    exact = quote["accepts"][1]
    from wallet.raw import authorization_signable
    now = int(time.time())
    auth = {"from": w.address, "to": exact["payTo"], "value": exact["amount"], "validAfter": str(now - 10),
            "validBefore": str(now + 60), "nonce": "0x" + "11" * 32}
    sig = w.key.sign_message(authorization_signable(stack.deployment, auth)).signature
    header = x402.b64_encode(x402.payment_payload(resource=quote["resource"], accepted=exact,
                                                  payload={"signature": "0x" + bytes(sig).hex(), "authorization": auth}))
    assert httpx.get(url, headers={x402.HDR_SIGNATURE: header}).status_code == 200
    again = httpx.get(url, headers={x402.HDR_SIGNATURE: header})
    assert again.status_code == 402
    assert x402.b64_decode(again.headers[x402.HDR_RESPONSE])["errorReason"] == "nonce_already_used"


def test_premium_edition_is_the_same_item_at_ten_times_the_price(stack, wallet):
    url = url_of(stack, FX) + "?edition=premium"
    quote = x402.b64_decode(httpx.get(url).headers[x402.HDR_REQUIRED])
    assert int(quote["accepts"][0]["amount"]) == 10 * FX.unit_price
    res = wallet.pay(url, to_atomic(1))
    assert res.ok and res.body["edition"] == "premium"
    assert res.body["key_figure"] == CAT.key_figure("alphadata", "fx-rates", "2025-01")
    assert httpx.get(url_of(stack, FX) + "?edition=gold").status_code == 404
