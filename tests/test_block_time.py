"""The same flow on a chain with a real block interval (1 s here; Base uses 2 s)."""
from harness.stack import Stack, StackConfig
from merchant.resources import catalog
from wallet.mandate import to_atomic


def test_pay_and_revoke_with_interval_mining():
    with Stack(StackConfig(block_time=1)) as s:
        w = s.new_wallet("interval")
        w.grant_mandate(s.default_mandate(total_cap_usd=5))
        d = catalog().dataset("alphadata", "fx-rates")
        r1 = w.pay(s.merchant_url + d.path("2025-01"), to_atomic(1))
        assert r1.ok and 0 < r1.timings["total_s"] < 5
        # revoke is broadcast but not yet mined: a payment can still land in the same block
        tx_hash, _ = w.submit_revoke()
        r2 = w.pay(s.merchant_url + d.path("2025-02"), to_atomic(1))
        w.owner.wait(tx_hash)
        r3 = w.pay(s.merchant_url + d.path("2025-03"), to_atomic(1))
        assert not r3.ok and r3.error == "mandate_revoked"
        # whatever happened to r2, the chain never lets `spent` grow after the revoke block
        spent = w.mandate_status().spent
        assert spent == d.unit_price * (1 + int(r2.ok))
        w.close()
