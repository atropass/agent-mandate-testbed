// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {BaseTest} from "./Base.t.sol";
import {MandateAccount} from "../src/MandateAccount.sol";
import {MockUSDC} from "../src/MockUSDC.sol";

contract MandateAccountUnitTest is BaseTest {
    event PaymentSettled(
        address indexed sessionKey,
        address indexed recipient,
        address token,
        uint256 amount,
        bytes32 indexed resourceHash,
        uint256 nonce,
        bool viaEntryPoint
    );

    // ------------------------------------------------------------ happy path

    function test_settlePayment_transfersAndAccounts() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1_250_000, 1);
        vm.expectEmit(true, true, true, true, address(account));
        emit PaymentSettled(sessionKey, merchantA, address(usdc), 1_250_000, p.resourceHash, 1, false);
        vm.prank(stranger); // anyone may relay
        account.settlePayment(p, _signPayment(SESSION_PK, p));

        assertEq(usdc.balanceOf(merchantA), 1_250_000);
        assertEq(usdc.balanceOf(address(account)), FUNDING - 1_250_000);
        assertEq(_spent(), 1_250_000);
        assertTrue(account.nonceUsed(sessionKey, 1));
    }

    function test_getMandate_returnsConfig() public view {
        (MandateAccount.Mandate memory m, address[] memory r) = account.getMandate(sessionKey);
        assertEq(m.token, address(usdc));
        assertEq(m.perTxCap, PER_TX_CAP);
        assertEq(m.totalCap, TOTAL_CAP);
        assertEq(m.validUntil, validUntil);
        assertFalse(m.revoked);
        assertTrue(m.exists);
        assertEq(r.length, 3);
        assertTrue(account.isRecipientAllowed(sessionKey, merchantB));
        assertFalse(account.isRecipientAllowed(sessionKey, outsider));
    }

    function test_exactCapsAreAllowed() public {
        for (uint256 i = 0; i < 4; i++) {
            _settle(_payment(merchantA, PER_TX_CAP, i));
        }
        assertEq(_spent(), TOTAL_CAP);
    }

    function test_paymentAtValidUntilBoundary() public {
        vm.warp(validUntil);
        _settle(_payment(merchantA, 1, 1));
        assertEq(_spent(), 1);
    }

    // ----------------------------------------------------------- revert paths

    function test_revert_Expired() public {
        vm.warp(uint256(validUntil) + 1);
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.Expired.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_Revoked() public {
        vm.prank(owner);
        account.revokeMandate(sessionKey);
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.Revoked.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_Revoked_payloadSignedBeforeRevoke() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.prank(owner);
        account.revokeMandate(sessionKey); // same block, earlier in order
        vm.expectRevert(MandateAccount.Revoked.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_RecipientNotAllowed() public {
        MandateAccount.Payment memory p = _payment(outsider, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.RecipientNotAllowed.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_PerTxCapExceeded() public {
        MandateAccount.Payment memory p = _payment(merchantA, uint256(PER_TX_CAP) + 1, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.PerTxCapExceeded.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_PerTxCapExceeded_hugeAmount() public {
        MandateAccount.Payment memory p = _payment(merchantA, type(uint256).max, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.PerTxCapExceeded.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_TotalCapExceeded() public {
        for (uint256 i = 0; i < 3; i++) {
            _settle(_payment(merchantA, PER_TX_CAP, i));
        }
        _settle(_payment(merchantB, PER_TX_CAP - 1, 3));
        MandateAccount.Payment memory p = _payment(merchantA, 2, 4);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.TotalCapExceeded.selector);
        account.settlePayment(p, sig);
        _settle(_payment(merchantA, 1, 5)); // exactly the remainder still works
        assertEq(_spent(), TOTAL_CAP);
    }

    function test_revert_RateLimited_andWindowReset() public {
        _grant(2, 60);
        _settle(_payment(merchantA, 1, 1));
        vm.warp(vm.getBlockTimestamp() + 30);
        _settle(_payment(merchantA, 1, 2));
        MandateAccount.Payment memory p = _payment(merchantA, 1, 3);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.RateLimited.selector);
        account.settlePayment(p, sig);

        vm.warp(START + 60); // window started at START
        _settle(_payment(merchantA, 1, 4));
        assertEq(_spent(), 3);
    }

    function test_revert_ReplayedNonce() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 7);
        bytes memory sig = _signPayment(SESSION_PK, p);
        account.settlePayment(p, sig);
        vm.expectRevert(MandateAccount.ReplayedNonce.selector);
        account.settlePayment(p, sig);
        // a different payload with the same nonce is also rejected
        MandateAccount.Payment memory q = _payment(merchantB, 2e6, 7);
        bytes memory sigQ = _signPayment(SESSION_PK, q);
        vm.expectRevert(MandateAccount.ReplayedNonce.selector);
        account.settlePayment(q, sigQ);
        assertEq(_spent(), 1e6);
    }

    function test_revert_BadSignature_unknownSigner() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(STRANGER_PK, p);
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_BadSignature_ownerKeyIsNotASessionKey() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(OWNER_PK, p);
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_BadSignature_malformed() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, hex"deadbeef");
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, new bytes(65));
    }

    function test_revert_BadSignature_tamperedFields() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);

        MandateAccount.Payment memory q = _payment(merchantA, 1e6, 1);
        q.amount = 2e6;
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(q, sig);

        q = _payment(merchantA, 1e6, 1);
        q.recipient = merchantB;
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(q, sig);

        q = _payment(merchantA, 1e6, 1);
        q.resourceHash = keccak256("GET http://merchant.test/data/b/2"); // cross-resource substitution
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(q, sig);

        q = _payment(merchantA, 1e6, 1);
        q.nonce = 2;
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(q, sig);

        assertEq(_spent(), 0);
    }

    function test_revert_BadSignature_highS() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(SESSION_PK, account.hashPayment(p));
        uint256 n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;
        bytes memory malleated = abi.encodePacked(r, bytes32(n - uint256(s)), v == 27 ? uint8(28) : uint8(27));
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.settlePayment(p, malleated);
    }

    function test_revert_PayloadExpired() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.warp(p.validBefore);
        vm.expectRevert(MandateAccount.PayloadExpired.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_WrongWallet() public {
        MandateAccount other = factory.createAccount(owner, bytes32(uint256(1)));
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        p.wallet = address(other);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.WrongWallet.selector);
        account.settlePayment(p, sig);
    }

    function test_revert_crossAccountReplay() public {
        // same owner + same session key on a second account: a payload for account 1 is useless there
        MandateAccount other = factory.createAccount(owner, bytes32(uint256(1)));
        usdc.mint(address(other), FUNDING);
        vm.prank(owner);
        other.grantMandate(sessionKey, address(usdc), PER_TX_CAP, TOTAL_CAP, validUntil, 0, 0, _recipients());
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.BadSignature.selector); // different EIP-712 domain
        other.settlePayment(p, sig);
    }

    function test_revert_TokenNotAllowed() public {
        MockUSDC other = new MockUSDC();
        other.mint(address(account), FUNDING);
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        p.token = address(other);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.TokenNotAllowed.selector);
        account.settlePayment(p, sig);
    }

    // ------------------------------------------------------------ admin paths

    function test_grant_onlyOwner() public {
        vm.prank(stranger);
        vm.expectRevert(MandateAccount.NotOwner.selector);
        account.grantMandate(stranger, address(usdc), 1, 1, validUntil, 0, 0, _recipients());
        vm.prank(sessionKey);
        vm.expectRevert(MandateAccount.NotOwner.selector);
        account.grantMandate(sessionKey, address(usdc), 1, type(uint128).max, validUntil, 0, 0, _recipients());
    }

    function test_revoke_onlyOwner() public {
        vm.prank(sessionKey);
        vm.expectRevert(MandateAccount.NotOwner.selector);
        account.revokeMandate(sessionKey);
        vm.prank(owner);
        vm.expectRevert(MandateAccount.BadSignature.selector);
        account.revokeMandate(stranger); // no such mandate
    }

    function test_execute_onlyOwnerOrEntryPoint() public {
        bytes memory data = abi.encodeCall(usdc.transfer, (stranger, 1e6));
        vm.prank(sessionKey);
        vm.expectRevert(MandateAccount.NotOwner.selector);
        account.execute(address(usdc), 0, data);
        vm.prank(owner);
        account.execute(address(usdc), 0, data);
        assertEq(usdc.balanceOf(stranger), 1e6);
    }

    function test_executeMandatePayment_onlyEntryPoint() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        vm.prank(sessionKey);
        vm.expectRevert(MandateAccount.NotEntryPoint.selector);
        account.executeMandatePayment(p, sessionKey);
        vm.prank(owner);
        vm.expectRevert(MandateAccount.NotEntryPoint.selector);
        account.executeMandatePayment(p, sessionKey);
    }

    function test_grant_invalidParams() public {
        address[] memory none = new address[](0);
        address[] memory rs = _recipients();
        vm.startPrank(owner);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(address(0), address(usdc), 1, 1, validUntil, 0, 0, rs);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(owner, address(usdc), 1, 1, validUntil, 0, 0, rs);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(0), 1, 1, validUntil, 0, 0, rs);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(usdc), 0, 1, validUntil, 0, 0, rs);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(usdc), 2, 1, validUntil, 0, 0, rs);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(usdc), 1, 1, uint48(vm.getBlockTimestamp()), 0, 0, rs);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(usdc), 1, 1, validUntil, 0, 0, none);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(usdc), 1, 1, validUntil, 3, 0, rs);
        rs[1] = address(0);
        vm.expectRevert(MandateAccount.InvalidMandateParams.selector);
        account.grantMandate(sessionKey, address(usdc), 1, 1, validUntil, 0, 0, rs);
        vm.stopPrank();
    }

    function test_regrant_resetsSpentAndRecipients_keepsNonces() public {
        _settle(_payment(merchantA, 3e6, 1));
        vm.prank(owner);
        account.revokeMandate(sessionKey);

        address[] memory rs = new address[](1);
        rs[0] = merchantB;
        vm.prank(owner);
        account.grantMandate(sessionKey, address(usdc), PER_TX_CAP, TOTAL_CAP, validUntil, 0, 0, rs);

        assertEq(_spent(), 0);
        assertFalse(account.isRecipientAllowed(sessionKey, merchantA));

        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 2);
        bytes memory sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.RecipientNotAllowed.selector);
        account.settlePayment(p, sig);

        p = _payment(merchantB, 1e6, 1); // nonce 1 was used under the old grant
        sig = _signPayment(SESSION_PK, p);
        vm.expectRevert(MandateAccount.ReplayedNonce.selector);
        account.settlePayment(p, sig);

        _settle(_payment(merchantB, 1e6, 2));
        assertEq(_spent(), 1e6);
    }

    function test_twoSessionKeys_areIndependent() public {
        uint256 pk2 = 0xC0FFEE;
        address key2 = vm.addr(pk2);
        address[] memory rs = new address[](1);
        rs[0] = merchantC;
        vm.prank(owner);
        account.grantMandate(key2, address(usdc), 1e6, 2e6, validUntil, 0, 0, rs);

        vm.prank(owner);
        account.revokeMandate(sessionKey);

        MandateAccount.Payment memory p = _payment(merchantC, 1e6, 1);
        account.settlePayment(p, _signPayment(pk2, p));
        assertEq(usdc.balanceOf(merchantC), 1e6);

        p = _payment(merchantA, 1e6, 2);
        bytes memory sig = _signPayment(pk2, p);
        vm.expectRevert(MandateAccount.RecipientNotAllowed.selector);
        account.settlePayment(p, sig);
    }

    function test_factory_isDeterministicAndIdempotent() public {
        address predicted = factory.getAddress(stranger, bytes32(uint256(42)));
        MandateAccount a = factory.createAccount(stranger, bytes32(uint256(42)));
        assertEq(address(a), predicted);
        assertEq(address(factory.createAccount(stranger, bytes32(uint256(42)))), predicted);
        assertEq(a.owner(), stranger);
    }
}
