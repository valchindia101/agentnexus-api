from decimal import Decimal
from typing import Any, Dict, Tuple

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak, to_checksum_address

# EIP-712 Domain Separator (binds signatures to this app, L2 chain, and escrow contract)
EIP712_DOMAIN: Dict[str, Any] = {
    "name": "AgentNexus StateChannel",
    "version": "1",
    "chainId": 84532,  # Base Sepolia L2 (change to 8453 for Base Mainnet)
    "verifyingContract": "0x0000000000000000000000000000000000004020",
}

EIP712_TYPES: Dict[str, Any] = {
    "EIP712Domain": [
        {"name": "name", "type": "string"},
        {"name": "version", "type": "string"},
        {"name": "chainId", "type": "uint256"},
        {"name": "verifyingContract", "type": "address"},
    ],
    "NanopaymentVoucher": [
        {"name": "channelId", "type": "string"},
        {"name": "payer", "type": "address"},
        {"name": "payee", "type": "address"},
        {"name": "agentId", "type": "string"},
        {"name": "amountMicroUsdc", "type": "uint256"},
        {"name": "nonce", "type": "uint256"},
        {"name": "deadline", "type": "uint256"},
    ],
}


def usdc_to_micro(amount_usdc: Decimal) -> int:
    """Converts USDC Decimal to 6-decimal integer units (1.000000 USDC = 1_000_000)."""
    return int((amount_usdc * Decimal("1000000")).quantize(Decimal("1")))


def _ensure_0x(hex_str: str) -> str:
    return hex_str if hex_str.startswith("0x") else f"0x{hex_str}"


def build_voucher_typed_data(
    channel_id: str,
    payer_address: str,
    payee_address: str,
    agent_id: str,
    amount_usdc: Decimal,
    nonce: int,
    deadline: int,
) -> Dict[str, Any]:
    """Builds the canonical EIP-712 full_message payload (MetaMask & eth-account compatible)."""
    return {
        "types": EIP712_TYPES,
        "primaryType": "NanopaymentVoucher",
        "domain": EIP712_DOMAIN,
        "message": {
            "channelId": channel_id,
            "payer": to_checksum_address(payer_address),
            "payee": to_checksum_address(payee_address),
            "agentId": agent_id,
            "amountMicroUsdc": usdc_to_micro(amount_usdc),
            "nonce": nonce,
            "deadline": deadline,
        },
    }


def sign_voucher_eip712(private_key: str, typed_data: Dict[str, Any]) -> Tuple[str, str]:
    """Client-side helper: signs an EIP-712 voucher using a raw private key."""
    signed = Account.sign_typed_data(private_key, full_message=typed_data)
    sig_hex = _ensure_0x(signed.signature.hex())
    digest_hex = _ensure_0x(signed.message_hash.hex())
    return sig_hex, digest_hex


def recover_voucher_signer(typed_data: Dict[str, Any], signature: str) -> Tuple[str, str]:
    """
    Server-side verifier: encodes typed data per EIP-712 and runs secp256k1 ecrecover.
    Returns (checksum_signer_address, eip712_digest_hex).
    """
    try:
        signable = encode_typed_data(full_message=typed_data)
        recovered = Account.recover_message(signable, signature=signature)
        digest = keccak(b"\x19" + signable.version + signable.header + signable.body)
        return to_checksum_address(recovered), _ensure_0x(digest.hex())
    except Exception as exc:
        raise ValueError(f"Invalid EIP-712 signature encoding: {exc}") from exc