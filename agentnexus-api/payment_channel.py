import hashlib
import time
import uuid
from decimal import Decimal
from typing import Dict, List

from eth_utils import to_checksum_address
from sqlalchemy.orm import Session

from database import StateChannelRow, VoucherLedgerRow
from eip712 import build_voucher_typed_data, recover_voucher_signer, usdc_to_micro
from models import NanopaymentVoucher


class PersistentPaymentChannelManager:
    def open_channel(self, db: Session, payer_address: str, deposit_usdc: Decimal) -> StateChannelRow:
        channel = StateChannelRow(
            channel_id=f"ch_{uuid.uuid4().hex[:12]}",
            payer_address=to_checksum_address(payer_address),
            locked_deposit_usdc=deposit_usdc,
            spent_usdc=Decimal("0.000000"),
            nonce=0,
            status="OPEN",
        )
        db.add(channel)
        db.commit()
        db.refresh(channel)
        return channel

    def get_channel(self, db: Session, channel_id: str) -> StateChannelRow:
        channel = db.query(StateChannelRow).filter(StateChannelRow.channel_id == channel_id).first()
        if not channel:
            raise KeyError(f"State channel '{channel_id}' not found")
        return channel

    def verify_and_settle_voucher(self, db: Session, voucher: NanopaymentVoucher) -> Dict:
        channel = self.get_channel(db, voucher.channel_id)

        if channel.status != "OPEN":
            raise ValueError("State channel is closed")
        if voucher.deadline < int(time.time()):
            raise ValueError("Voucher expired")
        if voucher.nonce != channel.nonce + 1:
            raise ValueError(f"Invalid nonce: expected {channel.nonce + 1}, got {voucher.nonce}")
        if channel.available_balance < voucher.amount_usdc:
            raise ValueError("Insufficient state-channel liquidity")
        if voucher.payer_address.lower() != channel.payer_address.lower():
            raise ValueError("Voucher payer_address does not match channel owner")

        typed_data = build_voucher_typed_data(
            channel_id=voucher.channel_id,
            payer_address=voucher.payer_address,
            payee_address=voucher.payee_address,
            agent_id=voucher.agent_id,
            amount_usdc=voucher.amount_usdc,
            nonce=voucher.nonce,
            deadline=voucher.deadline,
        )
        recovered_signer, eip712_digest = recover_voucher_signer(typed_data, voucher.signature)

        if recovered_signer.lower() != channel.payer_address.lower():
            raise ValueError(f"EIP-712 signature mismatch: recovered {recovered_signer}")

        # Atomic DB update of channel balance + voucher receipt
        channel.spent_usdc = Decimal(channel.spent_usdc) + voucher.amount_usdc
        channel.nonce += 1

        row = VoucherLedgerRow(
            voucher_id=f"vch_{uuid.uuid4().hex[:10]}",
            channel_id=channel.channel_id,
            payer_address=channel.payer_address,
            recovered_signer=recovered_signer,
            payee_address=voucher.payee_address,
            agent_id=voucher.agent_id,
            amount_usdc=voucher.amount_usdc,
            amount_micro_usdc=usdc_to_micro(voucher.amount_usdc),
            nonce=channel.nonce,
            deadline=voucher.deadline,
            eip712_digest=eip712_digest,
            signature=voucher.signature,
        )
        db.add(row)
        db.commit()
        db.refresh(channel)

        return {
            "voucher_id": row.voucher_id,
            "channel_id": row.channel_id,
            "payer_address": row.payer_address,
            "recovered_signer": row.recovered_signer,
            "payee_address": row.payee_address,
            "agent_id": row.agent_id,
            "amount_usdc": f"{Decimal(row.amount_usdc):.6f}",
            "amount_micro_usdc": row.amount_micro_usdc,
            "nonce": row.nonce,
            "deadline": row.deadline,
            "gas_paid_gwei": 0,
            "remaining_channel_usdc": f"{channel.available_balance:.6f}",
            "eip712_digest": row.eip712_digest,
            "signature": row.signature,
        }

    def checkpoint_to_l2(self, db: Session, channel_id: str) -> Dict:
        channel = self.get_channel(db, channel_id)
        vouchers: List[VoucherLedgerRow] = (
            db.query(VoucherLedgerRow)
            .filter(VoucherLedgerRow.channel_id == channel_id)
            .order_by(VoucherLedgerRow.nonce.asc())
            .all()
        )
        digests_concat = "".join(v.eip712_digest for v in vouchers)
        state_root = hashlib.sha256(
            f"{channel.channel_id}:{channel.nonce}:{channel.spent_usdc}:{digests_concat}".encode()
        ).hexdigest()
        return {
            "channel_id": channel.channel_id,
            "payer_address": channel.payer_address,
            "settled_vouchers_count": channel.nonce,
            "total_volume_usdc": f"{Decimal(channel.spent_usdc):.6f}",
            "l2_state_root": f"0x{state_root}",
        }