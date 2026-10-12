// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {IAccount} from "account-abstraction/interfaces/IAccount.sol";
import {IEntryPoint} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";
import {SIG_VALIDATION_FAILED, _packValidationData} from "account-abstraction/core/Helpers.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";

/// @title MandateAccount
/// @notice ERC-4337 (EntryPoint v0.7) smart account whose owner can grant spending mandates to
///         session keys. A mandate limits token, per-payment amount, total amount, expiry,
///         recipients and payment rate, and can be revoked by the owner at any time.
///
///         A payment can reach the account through two paths:
///           1. direct:   anyone (the x402 facilitator) calls settlePayment(payment, sessionKeySig)
///           2. ERC-4337: a UserOperation signed by the session key whose callData is
///                        executeMandatePayment(payment, sessionKey), sent through the EntryPoint
///         Both paths settle through the single internal function _enforceAndPay, so the mandate
///         checks cannot diverge between them.
contract MandateAccount is IAccount, EIP712 {
    using SafeERC20 for IERC20;

    // ---------------------------------------------------------------- types

    struct Payment {
        address wallet; // this account
        address token;
        address recipient;
        uint256 amount;
        bytes32 resourceHash; // keccak256(abi.encodePacked(METHOD, " ", URL)) of the paid resource
        uint256 nonce;
        uint256 validBefore; // payload expiry (unix seconds); payment must settle strictly before it
    }

    struct Mandate {
        address token;
        uint128 perTxCap;
        uint128 totalCap;
        uint128 spent;
        uint48 validUntil; // payments allowed while block.timestamp <= validUntil
        uint48 windowStart;
        uint32 windowCount;
        uint32 maxPaymentsPerWindow; // 0 disables the rate limit
        uint32 windowSeconds;
        uint32 epoch; // bumped on every grant; scopes the recipient set
        bool revoked;
        bool exists;
    }

    bytes32 public constant PAYMENT_TYPEHASH = keccak256(
        "Payment(address wallet,address token,address recipient,uint256 amount,bytes32 resourceHash,uint256 nonce,uint256 validBefore)"
    );

    // --------------------------------------------------------------- storage

    IEntryPoint public immutable entryPoint;
    address public immutable owner;

    mapping(address sessionKey => Mandate) private _mandates;
    mapping(address sessionKey => mapping(uint32 epoch => mapping(address recipient => bool))) private _allowed;
    mapping(address sessionKey => address[]) private _recipientList;
    /// @dev Nonces survive re-grants on purpose: an old signed payload can never be replayed.
    mapping(address sessionKey => mapping(uint256 nonce => bool)) public nonceUsed;

    // ---------------------------------------------------------------- events

    event MandateGranted(
        address indexed sessionKey, address indexed token, uint256 perTxCap, uint256 totalCap, uint48 validUntil
    );
    event MandateRevoked(address indexed sessionKey);
    event PaymentSettled(
        address indexed sessionKey,
        address indexed recipient,
        address token,
        uint256 amount,
        bytes32 indexed resourceHash,
        uint256 nonce,
        bool viaEntryPoint
    );

    // ---------------------------------------------------------------- errors

    error Expired();
    error Revoked();
    error RecipientNotAllowed();
    error PerTxCapExceeded();
    error TotalCapExceeded();
    error RateLimited();
    error ReplayedNonce();
    error BadSignature();
    error PayloadExpired();
    error WrongWallet();
    error TokenNotAllowed();
    error NotOwner();
    error NotEntryPoint();
    error InvalidMandateParams();
    error CallFailed(bytes returnData);

    // ------------------------------------------------------------- modifiers

    modifier onlyOwner() {
        // address(this) covers owner-signed UserOperations routed through execute()
        if (msg.sender != owner && msg.sender != address(this)) revert NotOwner();
        _;
    }

    modifier onlyEntryPoint() {
        if (msg.sender != address(entryPoint)) revert NotEntryPoint();
        _;
    }

    constructor(IEntryPoint entryPoint_, address owner_) EIP712("MandateAccount", "1") {
        entryPoint = entryPoint_;
        owner = owner_;
    }

    receive() external payable {}

    // ------------------------------------------------------ mandate registry

    function grantMandate(
        address sessionKey,
        address token,
        uint128 perTxCap,
        uint128 totalCap,
        uint48 validUntil,
        uint32 maxPaymentsPerWindow,
        uint32 windowSeconds,
        address[] calldata allowedRecipients
    ) external onlyOwner {
        if (
            sessionKey == address(0) || sessionKey == owner || token == address(0) || perTxCap == 0
                || perTxCap > totalCap || validUntil <= block.timestamp || allowedRecipients.length == 0
                || (maxPaymentsPerWindow != 0 && windowSeconds == 0)
        ) revert InvalidMandateParams();

        Mandate storage m = _mandates[sessionKey];
        uint32 epoch = m.epoch + 1;
        _mandates[sessionKey] = Mandate({
            token: token,
            perTxCap: perTxCap,
            totalCap: totalCap,
            spent: 0,
            validUntil: validUntil,
            windowStart: 0,
            windowCount: 0,
            maxPaymentsPerWindow: maxPaymentsPerWindow,
            windowSeconds: windowSeconds,
            epoch: epoch,
            revoked: false,
            exists: true
        });
        delete _recipientList[sessionKey];
        for (uint256 i = 0; i < allowedRecipients.length; i++) {
            address r = allowedRecipients[i];
            if (r == address(0)) revert InvalidMandateParams();
            if (!_allowed[sessionKey][epoch][r]) {
                _allowed[sessionKey][epoch][r] = true;
                _recipientList[sessionKey].push(r);
            }
        }
        emit MandateGranted(sessionKey, token, perTxCap, totalCap, validUntil);
    }

    /// @notice Effective from the block that includes this call: every later payment reverts.
    function revokeMandate(address sessionKey) external onlyOwner {
        Mandate storage m = _mandates[sessionKey];
        if (!m.exists) revert BadSignature();
        m.revoked = true;
        emit MandateRevoked(sessionKey);
    }

    function getMandate(address sessionKey) external view returns (Mandate memory mandate, address[] memory recipients) {
        return (_mandates[sessionKey], _recipientList[sessionKey]);
    }

    function isRecipientAllowed(address sessionKey, address recipient) external view returns (bool) {
        return _allowed[sessionKey][_mandates[sessionKey].epoch][recipient];
    }

    function hashPayment(Payment calldata p) external view returns (bytes32) {
        return _hashPayment(p);
    }

    function domainSeparator() external view returns (bytes32) {
        return _domainSeparatorV4();
    }

    // ----------------------------------------------------------- direct path

    /// @notice x402 `mandate-exact` settlement. Callable by anyone holding a session-key signature.
    function settlePayment(Payment calldata p, bytes calldata signature) external {
        (address signer, ECDSA.RecoverError err,) = ECDSA.tryRecover(_hashPayment(p), signature);
        if (err != ECDSA.RecoverError.NoError || !_mandates[signer].exists) revert BadSignature();
        _enforceAndPay(signer, p, false);
    }

    // --------------------------------------------------------- ERC-4337 path

    /// @inheritdoc IAccount
    /// @dev Owner signature: full control. Session-key signature: only executeMandatePayment.
    ///      Validation may not read block.timestamp (ERC-7562), so time limits are returned as
    ///      validUntil for the EntryPoint to enforce and are checked again during execution.
    function validateUserOp(PackedUserOperation calldata userOp, bytes32 userOpHash, uint256 missingAccountFunds)
        external
        onlyEntryPoint
        returns (uint256 validationData)
    {
        (address signer, ECDSA.RecoverError err,) =
            ECDSA.tryRecover(MessageHashUtils.toEthSignedMessageHash(userOpHash), userOp.signature);

        if (err != ECDSA.RecoverError.NoError) {
            validationData = SIG_VALIDATION_FAILED;
        } else if (signer == owner) {
            validationData = 0;
        } else if (
            !_mandates[signer].exists || userOp.callData.length < 4
                || bytes4(userOp.callData[:4]) != this.executeMandatePayment.selector
        ) {
            validationData = SIG_VALIDATION_FAILED;
        } else {
            (Payment memory p, address sessionKey) = abi.decode(userOp.callData[4:], (Payment, address));
            if (sessionKey != signer) {
                validationData = SIG_VALIDATION_FAILED;
            } else {
                Mandate storage m = _mandates[signer];
                _check(m, signer, p, false);
                uint256 until = p.validBefore - 1 < m.validUntil ? p.validBefore - 1 : m.validUntil;
                validationData = _packValidationData(false, uint48(until), 0);
            }
        }

        if (missingAccountFunds != 0) {
            (bool ok,) = payable(msg.sender).call{value: missingAccountFunds}("");
            ok; // EntryPoint verifies the deposit itself
        }
    }

    /// @notice Execution half of a session-key UserOperation.
    function executeMandatePayment(Payment calldata p, address sessionKey) external onlyEntryPoint {
        _enforceAndPay(sessionKey, p, true);
    }

    /// @notice Arbitrary call, owner only (directly or through an owner-signed UserOperation).
    function execute(address dest, uint256 value, bytes calldata data) external {
        if (msg.sender != owner && msg.sender != address(entryPoint)) revert NotOwner();
        (bool ok, bytes memory ret) = dest.call{value: value}(data);
        if (!ok) revert CallFailed(ret);
    }

    // ------------------------------------------------------------- internals

    /// @dev The single settlement function used by both paths.
    function _enforceAndPay(address sessionKey, Payment memory p, bool viaEntryPoint) internal {
        Mandate storage m = _mandates[sessionKey];
        _check(m, sessionKey, p, true);

        // effects
        if (m.maxPaymentsPerWindow != 0) {
            if (block.timestamp >= uint256(m.windowStart) + m.windowSeconds) {
                m.windowStart = uint48(block.timestamp);
                m.windowCount = 1;
            } else {
                m.windowCount += 1;
            }
        }
        m.spent += uint128(p.amount);
        nonceUsed[sessionKey][p.nonce] = true;

        emit PaymentSettled(sessionKey, p.recipient, p.token, p.amount, p.resourceHash, p.nonce, viaEntryPoint);

        // interaction
        IERC20(p.token).safeTransfer(p.recipient, p.amount);
    }

    /// @dev All mandate checks. `withTime=false` is used only as an early filter inside
    ///      validateUserOp, where timestamp-dependent checks are forbidden.
    function _check(Mandate storage m, address sessionKey, Payment memory p, bool withTime) internal view {
        if (!m.exists) revert BadSignature();
        if (p.wallet != address(this)) revert WrongWallet();
        if (m.revoked) revert Revoked();
        if (withTime) {
            if (block.timestamp > m.validUntil) revert Expired();
            if (block.timestamp >= p.validBefore) revert PayloadExpired();
        } else if (p.validBefore == 0) {
            revert PayloadExpired();
        }
        if (p.token != m.token) revert TokenNotAllowed();
        if (!_allowed[sessionKey][m.epoch][p.recipient]) revert RecipientNotAllowed();
        if (p.amount > m.perTxCap) revert PerTxCapExceeded();
        if (p.amount > uint256(m.totalCap) - m.spent) revert TotalCapExceeded();
        if (nonceUsed[sessionKey][p.nonce]) revert ReplayedNonce();
        if (
            withTime && m.maxPaymentsPerWindow != 0 && block.timestamp < uint256(m.windowStart) + m.windowSeconds
                && m.windowCount >= m.maxPaymentsPerWindow
        ) revert RateLimited();
    }

    function _hashPayment(Payment memory p) internal view returns (bytes32) {
        return _hashTypedDataV4(
            keccak256(
                abi.encode(
                    PAYMENT_TYPEHASH, p.wallet, p.token, p.recipient, p.amount, p.resourceHash, p.nonce, p.validBefore
                )
            )
        );
    }
}
