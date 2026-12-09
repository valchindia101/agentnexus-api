from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
import uuid

from eth_utils import is_address, to_checksum_address
from pydantic import BaseModel, Field, field_validator


def _validate_eth_address(value: str) -> str:
    if not is_address(value):
        raise ValueError(f"Invalid Ethereum address: {value}")
    return to_checksum_address(value)


class AgentServiceCreate(BaseModel):
    name: str = Field(..., examples=["OraclePulse-7B"])
    payout_address: str = Field(..., examples=["0x70997970C51812dc3A010C7d01b50e0d17dc79C8"])
    category: str = Field(..., examples=["Live Data & Oracles"])
    description: str
    price_per_call_usdc: Decimal = Field(..., gt=0, decimal_places=6, examples=["0.000450"])
    tags: List[str] = Field(default_factory=list)
    input_schema: Dict[str, Any] = Field(default_factory=dict)
    output_schema: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("payout_address")
    @classmethod
    def check_payout_address(cls, v: str) -> str:
        return _validate_eth_address(v)


class AgentService(AgentServiceCreate):
    id: str = Field(default_factory=lambda: f"agt_{uuid.uuid4().hex[:8]}")
    reputation_score: float = 4.95
    total_calls: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class StateChannelOpen(BaseModel):
    payer_address: str = Field(..., examples=["0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"])
    deposit_usdc: Decimal = Field(..., gt=0, decimal_places=6, examples=["25.000000"])

    @field_validator("payer_address")
    @classmethod
    def check_payer_address(cls, v: str) -> str:
        return _validate_eth_address(v)


class StateChannel(BaseModel):
    channel_id: str
    payer_address: str
    locked_deposit_usdc: Decimal
    spent_usdc: Decimal = Decimal("0.000000")
    nonce: int = 0
    status: str = "OPEN"

    @property
    def available_balance(self) -> Decimal:
        return self.locked_deposit_usdc - self.spent_usdc


class NanopaymentVoucher(BaseModel):
    channel_id: str
    payer_address: str
    payee_address: str
    agent_id: str
    amount_usdc: Decimal = Field(..., gt=0, decimal_places=6)
    nonce: int = Field(..., ge=1)
    deadline: int = Field(..., description="Unix timestamp when this voucher expires")
    signature: str = Field(..., description="65-byte hex EIP-712 signature (0x...)")

    @field_validator("payer_address", "payee_address")
    @classmethod
    def check_addresses(cls, v: str) -> str:
        return _validate_eth_address(v)


class HireRequest(BaseModel):
    channel_id: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    voucher: Optional[NanopaymentVoucher] = None


class OrchestrateRequest(BaseModel):
    channel_id: str
    mission_prompt: str
    max_budget_usdc: Decimal = Field(default=Decimal("0.050000"), decimal_places=6)