// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {MockUSDC} from "../src/MockUSDC.sol";

contract MockUSDCTest is Test {
    MockUSDC internal usdc;
    uint256 internal constant PK = 0xA11CE;
    address internal from = vm.addr(PK);
    address internal to = makeAddr("to");

    function setUp() public {
        vm.warp(1_750_000_000);
        usdc = new MockUSDC();
        usdc.mint(from, 100e6);
    }

    function _auth(uint256 pk, uint256 value, uint256 validAfter, uint256 validBefore, bytes32 nonce)
        internal
        view
        returns (uint8 v, bytes32 r, bytes32 s)
    {
        bytes32 structHash = keccak256(
            abi.encode(usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(), from, to, value, validAfter, validBefore, nonce)
        );
        bytes32 digest = keccak256(abi.encodePacked("\x19\x01", usdc.DOMAIN_SEPARATOR(), structHash));
        return vm.sign(pk, digest);
    }

    function test_decimals() public view {
        assertEq(usdc.decimals(), 6);
    }

    function test_transferWithAuthorization() public {
        (uint8 v, bytes32 r, bytes32 s) = _auth(PK, 5e6, 0, vm.getBlockTimestamp() + 60, bytes32(uint256(1)));
        usdc.transferWithAuthorization(from, to, 5e6, 0, vm.getBlockTimestamp() + 60, bytes32(uint256(1)), v, r, s);
        assertEq(usdc.balanceOf(to), 5e6);
        vm.expectRevert(MockUSDC.AuthorizationAlreadyUsed.selector);
        usdc.transferWithAuthorization(from, to, 5e6, 0, vm.getBlockTimestamp() + 60, bytes32(uint256(1)), v, r, s);
    }

    function test_transferWithAuthorization_rejectsBadInputs() public {
        uint256 vb = vm.getBlockTimestamp() + 60;
        (uint8 v, bytes32 r, bytes32 s) = _auth(0xBAD, 5e6, 0, vb, bytes32(uint256(1)));
        vm.expectRevert(MockUSDC.InvalidAuthorizationSignature.selector);
        usdc.transferWithAuthorization(from, to, 5e6, 0, vb, bytes32(uint256(1)), v, r, s);

        (v, r, s) = _auth(PK, 5e6, 0, vb, bytes32(uint256(2)));
        vm.expectRevert(MockUSDC.InvalidAuthorizationSignature.selector);
        usdc.transferWithAuthorization(from, to, 6e6, 0, vb, bytes32(uint256(2)), v, r, s);

        vm.warp(vb);
        vm.expectRevert(MockUSDC.AuthorizationExpired.selector);
        usdc.transferWithAuthorization(from, to, 5e6, 0, vb, bytes32(uint256(2)), v, r, s);

        (v, r, s) = _auth(PK, 5e6, vb + 100, vb + 200, bytes32(uint256(3)));
        vm.expectRevert(MockUSDC.AuthorizationNotYetValid.selector);
        usdc.transferWithAuthorization(from, to, 5e6, vb + 100, vb + 200, bytes32(uint256(3)), v, r, s);
    }
}
