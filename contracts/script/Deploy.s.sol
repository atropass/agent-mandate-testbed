// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console2} from "forge-std/Script.sol";
import {EntryPoint} from "account-abstraction/core/EntryPoint.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {MockUSDC} from "../src/MockUSDC.sol";
import {MandateAccount} from "../src/MandateAccount.sol";
import {MandateAccountFactory} from "../src/MandateAccountFactory.sol";

/// @notice Deploys EntryPoint v0.7 (unless ENTRYPOINT is set), MockUSDC, the factory and one
///         MandateAccount owned by the broadcaster. Refuses to run on anything but a local
///         Anvil chain or Base Sepolia.
///
///   forge script script/Deploy.s.sol --rpc-url $RPC --broadcast --private-key $KEY
contract Deploy is Script {
    uint256 internal constant ANVIL = 31337;
    uint256 internal constant BASE_SEPOLIA = 84532;

    error ForbiddenChain(uint256 chainId);

    function run() external {
        if (block.chainid != ANVIL && block.chainid != BASE_SEPOLIA) revert ForbiddenChain(block.chainid);

        address existingEntryPoint = vm.envOr("ENTRYPOINT", address(0));
        vm.startBroadcast();
        (, address deployer,) = vm.readCallers();
        IEntryPoint entryPoint =
            existingEntryPoint == address(0) ? IEntryPoint(address(new EntryPoint())) : IEntryPoint(existingEntryPoint);
        MockUSDC usdc = new MockUSDC();
        MandateAccountFactory factory = new MandateAccountFactory(entryPoint);
        MandateAccount account = factory.createAccount(deployer, bytes32(0));
        usdc.mint(address(account), 1_000e6);
        vm.stopBroadcast();

        console2.log("chainId     ", block.chainid);
        console2.log("EntryPoint  ", address(entryPoint));
        console2.log("MockUSDC    ", address(usdc));
        console2.log("Factory     ", address(factory));
        console2.log("Account     ", address(account));
        console2.log("Owner       ", deployer);
    }
}
