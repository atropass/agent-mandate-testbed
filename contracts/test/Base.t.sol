// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";
import {MockUSDC} from "../src/MockUSDC.sol";
import {MandateAccount} from "../src/MandateAccount.sol";
import {MandateAccountFactory} from "../src/MandateAccountFactory.sol";

abstract contract BaseTest is Test {
    uint256 internal constant OWNER_PK = 0xA11CE;
    uint256 internal constant SESSION_PK = 0xB0B;
    uint256 internal constant STRANGER_PK = 0xBAD;

    uint128 internal constant PER_TX_CAP = 5e6; // 5 USDC
    uint128 internal constant TOTAL_CAP = 20e6; // 20 USDC
    uint256 internal constant FUNDING = 1000e6;
    uint256 internal constant START = 1_750_000_000;

    EntryPoint internal entryPoint;
    MockUSDC internal usdc;
    MandateAccountFactory internal factory;
    MandateAccount internal account;

    address internal owner = vm.addr(OWNER_PK);
    address internal sessionKey = vm.addr(SESSION_PK);
    address internal stranger = vm.addr(STRANGER_PK);
    address payable internal bundler = payable(makeAddr("bundler"));
    address internal merchantA = makeAddr("merchantA");
    address internal merchantB = makeAddr("merchantB");
    address internal merchantC = makeAddr("merchantC");
    address internal outsider = makeAddr("outsider");
    uint48 internal validUntil;

    function setUp() public virtual {
        vm.warp(START);
        entryPoint = new EntryPoint();
        usdc = new MockUSDC();
        factory = new MandateAccountFactory(IEntryPoint(address(entryPoint)));
        account = factory.createAccount(owner, bytes32(0));
        usdc.mint(address(account), FUNDING);
        vm.deal(address(account), 10 ether);
        validUntil = uint48(START + 1 days);
        _grant(0, 0);
    }

    function _recipients() internal view returns (address[] memory r) {
        r = new address[](3);
        r[0] = merchantA;
        r[1] = merchantB;
        r[2] = merchantC;
    }

    function _grant(uint32 maxPerWindow, uint32 windowSeconds) internal {
        vm.prank(owner);
        account.grantMandate(
            sessionKey, address(usdc), PER_TX_CAP, TOTAL_CAP, validUntil, maxPerWindow, windowSeconds, _recipients()
        );
    }

    function _payment(address recipient, uint256 amount, uint256 nonce)
        internal
        view
        returns (MandateAccount.Payment memory)
    {
        return MandateAccount.Payment({
            wallet: address(account),
            token: address(usdc),
            recipient: recipient,
            amount: amount,
            resourceHash: keccak256("GET http://merchant.test/data/a/1"),
            nonce: nonce,
            validBefore: vm.getBlockTimestamp() + 300
        });
    }

    function _sign(uint256 pk, bytes32 digest) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(pk, digest);
        return abi.encodePacked(r, s, v);
    }

    function _signPayment(uint256 pk, MandateAccount.Payment memory p) internal view returns (bytes memory) {
        return _sign(pk, account.hashPayment(p));
    }

    function _settle(MandateAccount.Payment memory p) internal {
        account.settlePayment(p, _signPayment(SESSION_PK, p));
    }

    function _spent() internal view returns (uint128) {
        (MandateAccount.Mandate memory m,) = account.getMandate(sessionKey);
        return m.spent;
    }

    // ------------------------------------------------------------ ERC-4337

    function _userOp(uint256 pk, bytes memory callData, uint256 nonce)
        internal
        view
        returns (PackedUserOperation memory op)
    {
        op = PackedUserOperation({
            sender: address(account),
            nonce: nonce,
            initCode: "",
            callData: callData,
            accountGasLimits: bytes32((uint256(300_000) << 128) | uint256(300_000)),
            preVerificationGas: 60_000,
            gasFees: bytes32((uint256(1 gwei) << 128) | uint256(2 gwei)),
            paymasterAndData: "",
            signature: ""
        });
        op.signature = _sign(pk, MessageHashUtils.toEthSignedMessageHash(entryPoint.getUserOpHash(op)));
    }

    function _paymentOp(uint256 pk, MandateAccount.Payment memory p, address key, uint256 nonce)
        internal
        view
        returns (PackedUserOperation memory)
    {
        return _userOp(pk, abi.encodeCall(MandateAccount.executeMandatePayment, (p, key)), nonce);
    }

    function _handle(PackedUserOperation memory op) internal {
        PackedUserOperation[] memory ops = new PackedUserOperation[](1);
        ops[0] = op;
        vm.prank(bundler, bundler);
        entryPoint.handleOps(ops, bundler);
    }
}
