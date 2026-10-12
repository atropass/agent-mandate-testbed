// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {BaseTest} from "./Base.t.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {MandateAccount} from "../src/MandateAccount.sol";

/// @notice Stateless property tests, one per invariant (a)-(f). Each runs [fuzz].runs times
///         (10,000 in the default profile).
contract MandateFuzzTest is BaseTest {
    function _try(MandateAccount.Payment memory p, uint256 pk, bool via4337) internal returns (bool ok) {
        uint256 spentBefore = _spent();
        if (via4337) {
            PackedUserOperation[] memory ops = new PackedUserOperation[](1);
            ops[0] = _paymentOp(pk, p, vm.addr(pk), entryPoint.getNonce(address(account), 0));
            vm.prank(bundler, bundler);
            try entryPoint.handleOps(ops, bundler) {} catch {}
            // handleOps does not bubble execution failures: judge by state
            ok = _spent() != spentBefore || (p.amount == 0 && account.nonceUsed(vm.addr(pk), p.nonce));
        } else {
            try account.settlePayment(p, _signPayment(pk, p)) {
                ok = true;
            } catch {}
        }
    }

    function _recipient(uint8 i) internal view returns (address) {
        address[5] memory all = [merchantA, merchantB, merchantC, outsider, stranger];
        return all[i % 5];
    }

    /// (a) spent <= totalCap and (f) balance changes == spent, over a random payment sequence
    function testFuzz_a_f_capAndConservation(uint128[12] memory amounts, uint8[12] memory rcpt, uint16 pathBits)
        public
    {
        uint256 paid;
        for (uint256 i = 0; i < 12; i++) {
            uint256 amount = bound(amounts[i], 0, uint256(PER_TX_CAP) * 2);
            address r = _recipient(rcpt[i]);
            uint256 before = usdc.balanceOf(r);
            bool ok = _try(_payment(r, amount, i), SESSION_PK, (pathBits >> i) & 1 == 1);
            if (ok) {
                paid += amount;
                assertEq(usdc.balanceOf(r) - before, amount, "recipient delta");
                assertLe(amount, PER_TX_CAP, "per-tx cap");
            } else {
                assertEq(usdc.balanceOf(r), before, "failed payment moved funds");
            }
            assertLe(_spent(), TOTAL_CAP, "spent > totalCap");
            assertEq(_spent(), paid, "spent != paid");
            assertEq(FUNDING - usdc.balanceOf(address(account)), paid, "account delta != spent");
        }
        assertEq(usdc.balanceOf(merchantA) + usdc.balanceOf(merchantB) + usdc.balanceOf(merchantC), paid);
    }

    /// (b) nothing settles after validUntil
    function testFuzz_b_noPaymentAfterExpiry(uint128 amount, uint32 late, uint8 rcpt, bool via4337) public {
        vm.warp(uint256(validUntil) + 1 + late);
        bool ok = _try(_payment(_recipient(rcpt), bound(amount, 0, PER_TX_CAP), 1), SESSION_PK, via4337);
        assertFalse(ok);
        assertEq(usdc.balanceOf(address(account)), FUNDING);
    }

    /// (b') payloads signed before expiry are also dead after it
    function testFuzz_b_presignedPayloadDiesAtExpiry(uint128 amount, uint32 late) public {
        MandateAccount.Payment memory p = _payment(merchantA, bound(amount, 0, PER_TX_CAP), 1);
        p.validBefore = type(uint256).max;
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.warp(uint256(validUntil) + 1 + late);
        vm.expectRevert(MandateAccount.Expired.selector);
        account.settlePayment(p, sig);
    }

    /// (c) nothing settles after revokeMandate, including payloads signed before it
    function testFuzz_c_noPaymentAfterRevoke(uint128 a1, uint128 a2, uint32 dt, uint8 rcpt, bool via4337) public {
        _try(_payment(merchantA, bound(a1, 0, PER_TX_CAP), 1), SESSION_PK, false);
        uint256 spentBefore = _spent();
        MandateAccount.Payment memory presigned = _payment(merchantB, bound(a2, 0, PER_TX_CAP), 2);
        presigned.validBefore = type(uint256).max;
        bytes memory sig = _signPayment(SESSION_PK, presigned);

        vm.prank(owner);
        account.revokeMandate(sessionKey);

        vm.expectRevert(MandateAccount.Revoked.selector);
        account.settlePayment(presigned, sig);

        vm.warp(vm.getBlockTimestamp() + bound(dt, 0, 12 hours));
        assertFalse(_try(_payment(_recipient(rcpt), bound(a2, 0, PER_TX_CAP), 3), SESSION_PK, via4337));
        assertEq(_spent(), spentBefore);
        assertEq(FUNDING - usdc.balanceOf(address(account)), spentBefore);
    }

    /// (d) only allowed recipients are ever paid
    function testFuzz_d_recipientAllowList(address r, uint128 amount, bool via4337) public {
        bool allowed = r == merchantA || r == merchantB || r == merchantC;
        vm.assume(r != address(account));
        bool ok = _try(_payment(r, bound(amount, 0, PER_TX_CAP), 1), SESSION_PK, via4337);
        assertEq(ok, allowed);
        if (!allowed) assertEq(usdc.balanceOf(r), 0);
    }

    /// (e) a nonce is accepted at most once, whatever else changes in the payload
    function testFuzz_e_nonceSingleUse(uint256 nonce, uint128 a1, uint128 a2, uint8 rcpt, bool first4337, bool second4337)
        public
    {
        uint256 amt1 = bound(a1, 0, PER_TX_CAP);
        assertTrue(_try(_payment(merchantA, amt1, nonce), SESSION_PK, first4337));
        address r = _recipient(rcpt);
        uint256 before = usdc.balanceOf(r);
        if (second4337) {
            _try(_payment(r, bound(a2, 0, PER_TX_CAP), nonce), SESSION_PK, true);
        } else {
            MandateAccount.Payment memory p = _payment(r, bound(a2, 0, PER_TX_CAP), nonce);
            try account.settlePayment(p, _signPayment(SESSION_PK, p)) {
                fail();
            } catch {}
        }
        assertEq(usdc.balanceOf(r), before);
        assertEq(_spent(), amt1);
    }

    /// only the session key's signature over exactly this payload settles
    function testFuzz_signatureBinding(uint256 pk, uint128 amount, uint256 delta, uint8 field) public {
        pk = bound(pk, 1, 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364140);
        vm.assume(pk != SESSION_PK);
        MandateAccount.Payment memory p = _payment(merchantA, bound(amount, 1, PER_TX_CAP - 1), 1);
        // wrong key
        bytes memory sig = _signPayment(pk, p);
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, sig);
        // right key, payload mutated after signing
        sig = _signPayment(SESSION_PK, p);
        delta = bound(delta, 1, type(uint64).max);
        if (field % 4 == 0) p.amount ^= delta;
        else if (field % 4 == 1) p.nonce ^= delta;
        else if (field % 4 == 2) p.resourceHash = bytes32(uint256(p.resourceHash) ^ delta);
        else p.recipient = address(uint160(p.recipient) ^ uint160(delta));
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, sig);
        assertEq(_spent(), 0);
    }

    /// rate limit: never more than maxPaymentsPerWindow settlements inside any fixed window
    function testFuzz_rateLimit(uint8 maxPerWindow, uint16[10] memory gaps) public {
        uint32 maxN = uint32(bound(maxPerWindow, 1, 4));
        _grant(maxN, 100);
        uint256 windowStart;
        uint256 count;
        bool started;
        for (uint256 i = 0; i < 10; i++) {
            vm.warp(vm.getBlockTimestamp() + bound(gaps[i], 0, 60));
            if (!started || vm.getBlockTimestamp() >= windowStart + 100) {
                windowStart = vm.getBlockTimestamp();
                count = 0;
                started = true;
            }
            bool ok = _try(_payment(merchantA, 1, i), SESSION_PK, false);
            assertEq(ok, count < maxN);
            if (ok) count++;
        }
    }
}
