// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {BaseTest} from "./Base.t.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {MandateAccount} from "../src/MandateAccount.sol";

/// @notice End-to-end ERC-4337 path: UserOperations go through EntryPoint.handleOps,
///         submitted by a plain EOA acting as a self-bundler.
contract EntryPointPathTest is BaseTest {
    function _expectValidationRevert(bytes4 inner) internal {
        vm.expectRevert(
            abi.encodeWithSelector(
                IEntryPoint.FailedOpWithRevert.selector, 0, "AA23 reverted", abi.encodeWithSelector(inner)
            )
        );
    }

    function test_4337_sessionKeyPayment() public {
        MandateAccount.Payment memory p = _payment(merchantA, 2e6, 1);
        uint256 bundlerBefore = bundler.balance;
        _handle(_paymentOp(SESSION_PK, p, sessionKey, 0));

        assertEq(usdc.balanceOf(merchantA), 2e6);
        assertEq(_spent(), 2e6);
        assertTrue(account.nonceUsed(sessionKey, 1));
        assertGt(bundler.balance, bundlerBefore); // bundler was refunded from the account's ETH
        assertEq(entryPoint.getNonce(address(account), 0), 1);
    }

    function test_4337_ownerRevokesThroughEntryPoint_thenPaymentFails() public {
        bytes memory inner = abi.encodeCall(MandateAccount.revokeMandate, (sessionKey));
        bytes memory callData = abi.encodeCall(MandateAccount.execute, (address(account), 0, inner));
        _handle(_userOp(OWNER_PK, callData, 0));
        (MandateAccount.Mandate memory m,) = account.getMandate(sessionKey);
        assertTrue(m.revoked);

        PackedUserOperation memory op = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 1), sessionKey, 1);
        _expectValidationRevert(MandateAccount.Revoked.selector);
        _handle(op);
        assertEq(usdc.balanceOf(merchantA), 0);
    }

    function test_4337_sessionKeyCannotCallExecute() public {
        bytes memory steal = abi.encodeCall(usdc.transfer, (stranger, 100e6));
        bytes memory callData = abi.encodeCall(MandateAccount.execute, (address(usdc), 0, steal));
        PackedUserOperation memory op = _userOp(SESSION_PK, callData, 0);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA24 signature error"));
        _handle(op);
        assertEq(usdc.balanceOf(stranger), 0);
    }

    function test_4337_sessionKeyCannotGrantOrRevoke() public {
        bytes memory callData = abi.encodeCall(MandateAccount.revokeMandate, (sessionKey));
        PackedUserOperation memory op = _userOp(SESSION_PK, callData, 0);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA24 signature error"));
        _handle(op);
    }

    function test_4337_strangerSignatureRejected() public {
        PackedUserOperation memory op = _paymentOp(STRANGER_PK, _payment(merchantA, 1e6, 1), stranger, 0);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA24 signature error"));
        _handle(op);
    }

    function test_4337_cannotSpendAnotherKeysMandate() public {
        // a second, tiny mandate tries to execute under the first key's mandate
        uint256 pk2 = 0xC0FFEE;
        address key2 = vm.addr(pk2);
        address[] memory rs = new address[](1);
        rs[0] = merchantC;
        vm.prank(owner);
        account.grantMandate(key2, address(usdc), 1, 1, validUntil, 0, 0, rs);

        PackedUserOperation memory op = _paymentOp(pk2, _payment(merchantA, 5e6, 1), sessionKey, 0);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA24 signature error"));
        _handle(op);
        assertEq(_spent(), 0);
    }

    function test_4337_validationReverts_matchDirectPathErrors() public {
        PackedUserOperation memory op = _paymentOp(SESSION_PK, _payment(outsider, 1e6, 1), sessionKey, 0);
        _expectValidationRevert(MandateAccount.RecipientNotAllowed.selector);
        _handle(op);

        op = _paymentOp(SESSION_PK, _payment(merchantA, uint256(PER_TX_CAP) + 1, 1), sessionKey, 0);
        _expectValidationRevert(MandateAccount.PerTxCapExceeded.selector);
        _handle(op);

        for (uint256 i = 0; i < 4; i++) {
            _settle(_payment(merchantA, PER_TX_CAP, 100 + i));
        }
        op = _paymentOp(SESSION_PK, _payment(merchantA, 1, 1), sessionKey, 0);
        _expectValidationRevert(MandateAccount.TotalCapExceeded.selector);
        _handle(op);

        op = _paymentOp(SESSION_PK, _payment(merchantA, 0, 100), sessionKey, 0);
        _expectValidationRevert(MandateAccount.ReplayedNonce.selector);
        _handle(op);

        MandateAccount.Payment memory p = _payment(merchantA, 0, 1);
        p.wallet = address(this);
        op = _paymentOp(SESSION_PK, p, sessionKey, 0);
        _expectValidationRevert(MandateAccount.WrongWallet.selector);
        _handle(op);
    }

    function test_4337_expiredMandate_rejectedByEntryPoint() public {
        PackedUserOperation memory op = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 1), sessionKey, 0);
        vm.warp(uint256(validUntil) + 1);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA22 expired or not due"));
        _handle(op);
    }

    function test_4337_expiredPayload_rejectedByEntryPoint() public {
        MandateAccount.Payment memory p = _payment(merchantA, 1e6, 1);
        PackedUserOperation memory op = _paymentOp(SESSION_PK, p, sessionKey, 0);
        vm.warp(p.validBefore);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA22 expired or not due"));
        _handle(op);
    }

    function test_4337_userOpReplayRejected() public {
        PackedUserOperation memory op = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 1), sessionKey, 0);
        _handle(op);
        // v0.7 validates the account before the EntryPoint nonce, so the payment nonce trips first
        _expectValidationRevert(MandateAccount.ReplayedNonce.selector);
        _handle(op);
        // a fresh payment under a stale UserOperation nonce is stopped by the EntryPoint itself
        op = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 2), sessionKey, 0);
        vm.expectRevert(abi.encodeWithSelector(IEntryPoint.FailedOp.selector, 0, "AA25 invalid account nonce"));
        _handle(op);
        assertEq(_spent(), 1e6);
    }

    /// Both ops pass validation (validation of the whole bundle runs before any execution), but the
    /// second would break the total cap. The execution-time check must stop it.
    function test_4337_bundleCannotExceedTotalCap() public {
        for (uint256 i = 0; i < 3; i++) {
            _settle(_payment(merchantA, PER_TX_CAP, 100 + i));
        }
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        ops[0] = _paymentOp(SESSION_PK, _payment(merchantB, 4e6, 1), sessionKey, 0);
        ops[1] = _paymentOp(SESSION_PK, _payment(merchantB, 4e6, 2), sessionKey, 1);
        vm.prank(bundler, bundler);
        entryPoint.handleOps(ops, bundler);

        assertEq(usdc.balanceOf(merchantB), 4e6);
        assertEq(_spent(), 19e6);
        assertFalse(account.nonceUsed(sessionKey, 2));
    }

    function test_4337_bundleCannotReusePaymentNonce() public {
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        ops[0] = _paymentOp(SESSION_PK, _payment(merchantB, 1e6, 9), sessionKey, 0);
        ops[1] = _paymentOp(SESSION_PK, _payment(merchantB, 1e6, 9), sessionKey, 1);
        vm.prank(bundler, bundler);
        entryPoint.handleOps(ops, bundler);
        assertEq(usdc.balanceOf(merchantB), 1e6);
        assertEq(_spent(), 1e6);
    }

    /// Owner revoke and a session payment in the same bundle: the revoke executes first, so the
    /// payment (already validated) must fail at execution.
    function test_4337_revokeEarlierInSameBundleStopsPayment() public {
        bytes memory inner = abi.encodeCall(MandateAccount.revokeMandate, (sessionKey));
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        ops[0] = _userOp(OWNER_PK, abi.encodeCall(MandateAccount.execute, (address(account), 0, inner)), 0);
        ops[1] = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 1), sessionKey, 1);
        vm.prank(bundler, bundler);
        entryPoint.handleOps(ops, bundler);
        assertEq(usdc.balanceOf(merchantA), 0);
        assertEq(_spent(), 0);
    }

    function test_4337_rateLimitEnforcedAtExecution() public {
        _grant(1, 60);
        PackedUserOperation[] memory ops = new PackedUserOperation[](2);
        ops[0] = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 1), sessionKey, 0);
        ops[1] = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 2), sessionKey, 1);
        vm.prank(bundler, bundler);
        entryPoint.handleOps(ops, bundler);
        assertEq(_spent(), 1e6);
    }

    function test_validateUserOp_onlyEntryPoint() public {
        PackedUserOperation memory op = _paymentOp(SESSION_PK, _payment(merchantA, 1e6, 1), sessionKey, 0);
        vm.expectRevert(MandateAccount.NotEntryPoint.selector);
        account.validateUserOp(op, bytes32(0), 0);
    }
}
