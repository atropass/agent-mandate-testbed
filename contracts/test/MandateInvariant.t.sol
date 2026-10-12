// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {MockUSDC} from "../src/MockUSDC.sol";
import {MandateAccount} from "../src/MandateAccount.sol";

/// @notice Drives the account with random payments (both paths), time jumps, revocations and
///         re-grants, and records ghost state about every payment that actually settled.
contract MandateHandler is Test {
    uint256 internal constant OWNER_PK = 0xA11CE;
    uint256 internal constant SESSION_PK = 0xB0B;
    uint128 public constant PER_TX_CAP = 5e6;
    uint128 public constant TOTAL_CAP = 20e6;
    uint256 public constant FUNDING = 100_000e6;

    EntryPoint public entryPoint;
    MockUSDC public usdc;
    MandateAccount public account;
    address public owner = vm.addr(OWNER_PK);
    address public sessionKey = vm.addr(SESSION_PK);
    address payable internal bundler = payable(makeAddr("bundler"));
    address[5] public parties; // 0..2 allowed, 3..4 never allowed

    // the handler keeps its own clock: block.timestamp is re-applied before every action
    uint256 public clock = 1_750_000_000;

    // ghost state
    uint256 public ghostPaidTotal; // all settled amounts since deployment
    uint256 public ghostPaidEpoch; // settled amounts under the current grant
    uint256 public ghostValidUntil;
    bool public ghostRevoked;
    mapping(uint256 nonce => bool) public ghostNonceSettled;
    uint256 public settledCount;
    uint256 public attemptCount;
    uint256 public settledVia4337;
    // violation flags; every one must stay false
    bool public settledAfterExpiry;
    bool public settledAfterRevoke;
    bool public settledToDisallowed;
    bool public settledOverPerTxCap;
    bool public nonceSettledTwice;
    bool public failedPaymentMovedFunds;

    constructor() {
        vm.warp(clock);
        entryPoint = new EntryPoint();
        usdc = new MockUSDC();
        account = new MandateAccount(IEntryPoint(address(entryPoint)), owner);
        usdc.mint(address(account), FUNDING);
        vm.deal(address(account), 1000 ether);
        parties = [makeAddr("mA"), makeAddr("mB"), makeAddr("mC"), makeAddr("x1"), makeAddr("x2")];
        _grant(1 days);
    }

    function _grant(uint256 lifetime) internal {
        address[] memory rs = new address[](3);
        (rs[0], rs[1], rs[2]) = (parties[0], parties[1], parties[2]);
        ghostValidUntil = clock + lifetime;
        vm.prank(owner);
        account.grantMandate(sessionKey, address(usdc), PER_TX_CAP, TOTAL_CAP, uint48(ghostValidUntil), 0, 0, rs);
        ghostRevoked = false;
        ghostPaidEpoch = 0;
    }

    function _sig(uint256 pk, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(pk, digest);
        return abi.encodePacked(r, s, v);
    }

    // ---------------------------------------------------------------- actions

    function payDirect(uint256 amountSeed, uint8 rcptSeed, uint8 nonceSeed, uint8 expirySeed) external {
        _pay(amountSeed, rcptSeed, nonceSeed, false, expirySeed);
    }

    function payVia4337(uint256 amountSeed, uint8 rcptSeed, uint8 nonceSeed, uint8 expirySeed) external {
        _pay(amountSeed, rcptSeed, nonceSeed, true, expirySeed);
    }

    /// Small valid-looking payment to an allowed recipient: keeps the settled count high.
    function payPlausible(uint256 amountSeed, uint8 rcptSeed, uint8 nonceSeed, bool via4337) external {
        _pay(bound(amountSeed, 0, 1e6), rcptSeed % 3, nonceSeed, via4337, 1);
    }

    function _pay(uint256 amountSeed, uint8 rcptSeed, uint8 nonceSeed, bool via4337, uint8 expirySeed) internal {
        vm.warp(clock);
        attemptCount++;
        address recipient = parties[rcptSeed % 5];
        MandateAccount.Payment memory p = MandateAccount.Payment({
            wallet: address(account),
            token: address(usdc),
            recipient: recipient,
            amount: bound(amountSeed, 0, uint256(PER_TX_CAP) * 3 / 2),
            resourceHash: bytes32(uint256(nonceSeed)),
            nonce: uint256(nonceSeed), // 256 values => frequent replays
            validBefore: expirySeed % 8 == 0 ? clock : clock + 300 // 1 in 8 payloads is already stale
        });

        uint256 accBefore = usdc.balanceOf(address(account));
        uint256 rcptBefore = usdc.balanceOf(recipient);
        bool nonceBefore = account.nonceUsed(sessionKey, p.nonce);
        (MandateAccount.Mandate memory mBefore,) = account.getMandate(sessionKey);

        bool settled;
        if (via4337) {
            PackedUserOperation memory op = PackedUserOperation({
                sender: address(account),
                nonce: entryPoint.getNonce(address(account), 0),
                initCode: "",
                callData: abi.encodeCall(MandateAccount.executeMandatePayment, (p, sessionKey)),
                accountGasLimits: bytes32((uint256(300_000) << 128) | uint256(300_000)),
                preVerificationGas: 60_000,
                gasFees: bytes32((uint256(1 gwei) << 128) | uint256(2 gwei)),
                paymasterAndData: "",
                signature: ""
            });
            op.signature = _sig(SESSION_PK, MessageHashUtils.toEthSignedMessageHash(entryPoint.getUserOpHash(op)));
            PackedUserOperation[] memory ops = new PackedUserOperation[](1);
            ops[0] = op;
            vm.prank(bundler, bundler);
            try entryPoint.handleOps(ops, bundler) {} catch {}
            // execution failures do not bubble out of handleOps: judge by on-chain state
            settled = !nonceBefore && account.nonceUsed(sessionKey, p.nonce);
        } else {
            try account.settlePayment(p, _sig(SESSION_PK, account.hashPayment(p))) {
                settled = true;
            } catch {}
        }

        uint256 accDelta = accBefore - usdc.balanceOf(address(account));
        uint256 rcptDelta = usdc.balanceOf(recipient) - rcptBefore;

        if (!settled) {
            if (accDelta != 0 || rcptDelta != 0) failedPaymentMovedFunds = true;
            (MandateAccount.Mandate memory mAfter,) = account.getMandate(sessionKey);
            if (mAfter.spent != mBefore.spent) failedPaymentMovedFunds = true;
            return;
        }

        settledCount++;
        if (via4337) settledVia4337++;
        if (accDelta != p.amount || rcptDelta != p.amount) failedPaymentMovedFunds = true;
        if (clock > ghostValidUntil || clock >= p.validBefore) settledAfterExpiry = true;
        if (ghostRevoked) settledAfterRevoke = true;
        if (rcptSeed % 5 > 2) settledToDisallowed = true;
        if (p.amount > PER_TX_CAP) settledOverPerTxCap = true;
        if (ghostNonceSettled[p.nonce] || nonceBefore) nonceSettledTwice = true;
        ghostNonceSettled[p.nonce] = true;
        ghostPaidTotal += p.amount;
        ghostPaidEpoch += p.amount;
    }

    function warp(uint32 dt) external {
        clock += bound(dt, 1, 9 hours);
        vm.warp(clock);
    }

    function revoke(uint8 gate) external {
        if (gate % 2 != 0) return;
        vm.warp(clock);
        vm.prank(owner);
        account.revokeMandate(sessionKey);
        ghostRevoked = true;
    }

    /// Owner legitimately issues a fresh grant (new budget, new expiry, un-revoked).
    function regrant(uint8 gate, uint32 lifetime) external {
        if (gate % 4 != 0) return; // keep revoked / expired phases long enough to be attacked
        vm.warp(clock);
        _grant(bound(lifetime, 1, 2 days));
    }

    /// Unprivileged callers can never change the mandate.
    function attackerAdmin(address caller, uint8 which) external {
        vm.assume(caller != owner && caller != address(account) && caller != address(entryPoint));
        vm.warp(clock);
        address[] memory rs = new address[](1);
        rs[0] = caller;
        vm.startPrank(caller);
        if (which % 3 == 0) {
            try account.grantMandate(caller, address(usdc), 1, type(uint128).max, type(uint48).max, 0, 0, rs) {
                failedPaymentMovedFunds = true;
            } catch {}
        } else if (which % 3 == 1) {
            try account.execute(address(usdc), 0, abi.encodeCall(usdc.transfer, (caller, 1))) {
                failedPaymentMovedFunds = true;
            } catch {}
        } else {
            MandateAccount.Payment memory p;
            try account.executeMandatePayment(p, sessionKey) {
                failedPaymentMovedFunds = true;
            } catch {}
        }
        vm.stopPrank();
    }
}

contract MandateInvariantTest is Test {
    MandateHandler internal h;
    MandateAccount internal account;
    MockUSDC internal usdc;

    function setUp() public {
        h = new MandateHandler();
        account = h.account();
        usdc = h.usdc();
        targetContract(address(h));
    }

    function _mandate() internal view returns (MandateAccount.Mandate memory m) {
        (m,) = account.getMandate(h.sessionKey());
    }

    /// (a) spent <= totalCap, always
    function invariant_a_spentWithinTotalCap() public view {
        MandateAccount.Mandate memory m = _mandate();
        assertLe(m.spent, m.totalCap);
        assertEq(m.spent, h.ghostPaidEpoch());
        assertFalse(h.settledOverPerTxCap());
    }

    /// (b) no payment settles after validUntil (or after its own validBefore)
    function invariant_b_noSettlementAfterExpiry() public view {
        assertFalse(h.settledAfterExpiry());
    }

    /// (c) no payment settles once revokeMandate has been mined
    function invariant_c_noSettlementAfterRevoke() public view {
        assertFalse(h.settledAfterRevoke());
        assertEq(_mandate().revoked, h.ghostRevoked());
    }

    /// (d) every paid recipient is in the allowed set
    function invariant_d_onlyAllowedRecipients() public view {
        assertFalse(h.settledToDisallowed());
        assertEq(usdc.balanceOf(h.parties(3)), 0);
        assertEq(usdc.balanceOf(h.parties(4)), 0);
    }

    /// (e) a nonce is never accepted twice
    function invariant_e_nonceSingleUse() public view {
        assertFalse(h.nonceSettledTwice());
    }

    /// (f) token balance changes equal the settled amounts, and failed payments move nothing
    function invariant_f_balanceConservation() public view {
        uint256 out = h.FUNDING() - usdc.balanceOf(address(account));
        assertEq(out, h.ghostPaidTotal());
        assertEq(
            usdc.balanceOf(h.parties(0)) + usdc.balanceOf(h.parties(1)) + usdc.balanceOf(h.parties(2)),
            h.ghostPaidTotal()
        );
        assertFalse(h.failedPaymentMovedFunds());
    }

    /// Appends one line per run (attempts settled settledVia4337) so the size of the campaign
    /// can be reported; see scripts/invariant_stats.sh.
    function afterInvariant() public {
        assertGe(h.attemptCount(), h.settledCount());
        string memory path = vm.envOr("INVARIANT_LOG", string(""));
        if (bytes(path).length == 0) return;
        vm.writeLine(
            path,
            string.concat(
                vm.toString(h.attemptCount()), " ", vm.toString(h.settledCount()), " ", vm.toString(h.settledVia4337())
            )
        );
    }
}
