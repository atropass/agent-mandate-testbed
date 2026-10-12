// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {MandateAccount} from "./MandateAccount.sol";

/// @notice CREATE2 factory for MandateAccount (full deployment per account, no proxy).
contract MandateAccountFactory {
    IEntryPoint public immutable entryPoint;

    event AccountCreated(address indexed account, address indexed owner, bytes32 salt);

    constructor(IEntryPoint entryPoint_) {
        entryPoint = entryPoint_;
    }

    function createAccount(address owner, bytes32 salt) external returns (MandateAccount account) {
        address predicted = getAddress(owner, salt);
        if (predicted.code.length > 0) return MandateAccount(payable(predicted));
        account = new MandateAccount{salt: salt}(entryPoint, owner);
        emit AccountCreated(address(account), owner, salt);
    }

    function getAddress(address owner, bytes32 salt) public view returns (address) {
        bytes32 initCodeHash =
            keccak256(abi.encodePacked(type(MandateAccount).creationCode, abi.encode(entryPoint, owner)));
        return address(uint160(uint256(keccak256(abi.encodePacked(bytes1(0xff), address(this), salt, initCodeHash)))));
    }
}
