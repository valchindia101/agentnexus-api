from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import create_engine, Column, String, Integer, Numeric, Float, DateTime, JSON, ForeignKey
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = "sqlite:///./agentnexus.db"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class AgentRow(Base):
    __tablename__ = "agents"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    payout_address = Column(String, nullable=False)
    category = Column(String, nullable=False)
    description = Column(String, nullable=False)
    price_per_call_usdc = Column(Numeric(18, 6), nullable=False)
    tags = Column(JSON, default=list)
    input_schema = Column(JSON, default=dict)
    output_schema = Column(JSON, default=dict)
    reputation_score = Column(Float, default=4.95)
    total_calls = Column(Integer, default=0)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class StateChannelRow(Base):
    __tablename__ = "state_channels"

    channel_id = Column(String, primary_key=True, index=True)
    payer_address = Column(String, nullable=False, index=True)
    locked_deposit_usdc = Column(Numeric(18, 6), nullable=False)
    spent_usdc = Column(Numeric(18, 6), default=Decimal("0.000000"), nullable=False)
    nonce = Column(Integer, default=0, nullable=False)
    status = Column(String, default="OPEN", nullable=False)

    @property
    def available_balance(self) -> Decimal:
        return Decimal(self.locked_deposit_usdc) - Decimal(self.spent_usdc)


class VoucherLedgerRow(Base):
    __tablename__ = "voucher_ledger"

    voucher_id = Column(String, primary_key=True, index=True)
    channel_id = Column(String, ForeignKey("state_channels.channel_id"), index=True, nullable=False)
    payer_address = Column(String, nullable=False)
    recovered_signer = Column(String, nullable=False)
    payee_address = Column(String, nullable=False)
    agent_id = Column(String, nullable=False)
    amount_usdc = Column(Numeric(18, 6), nullable=False)
    amount_micro_usdc = Column(Integer, nullable=False)
    nonce = Column(Integer, nullable=False)
    deadline = Column(Integer, nullable=False)
    eip712_digest = Column(String, nullable=False)
    signature = Column(String, nullable=False)
    settled_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


def init_db():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()