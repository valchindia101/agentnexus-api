from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
import time
import uuid
from typing import List, Optional

from eth_account import Account
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from database import AgentRow, VoucherLedgerRow, get_db, init_db
from eip712 import EIP712_DOMAIN, build_voucher_typed_data, sign_voucher_eip712
from models import (
    AgentService,
    AgentServiceCreate,
    HireRequest,
    NanopaymentVoucher,
    OrchestrateRequest,
    StateChannelOpen,
)
from payment_channel import PersistentPaymentChannelManager


def _resolve_frontend_index() -> Path:
    here = Path(__file__).resolve().parent
    for candidate in (here / "agentnexus-ui" / "index.html", here.parent / "agentnexus-ui" / "index.html"):
        if candidate.exists():
            return candidate
    return here.parent / "agentnexus-ui" / "index.html"


FRONTEND_INDEX = _resolve_frontend_index()

channel_mgr = PersistentPaymentChannelManager()

# Ephemeral wallet for the built-in /orchestrate demo (external agents sign with their own keys)
DEMO_ORCHESTRATOR_ACCOUNT = Account.create()
DEMO_CHANNEL_ID: str = ""


def _row_to_agent(row: AgentRow) -> AgentService:
    return AgentService(
        id=row.id,
        name=row.name,
        payout_address=row.payout_address,
        category=row.category,
        description=row.description,
        price_per_call_usdc=Decimal(row.price_per_call_usdc),
        tags=row.tags or [],
        input_schema=row.input_schema or {},
        output_schema=row.output_schema or {},
        reputation_score=row.reputation_score,
        total_calls=row.total_calls,
        created_at=row.created_at,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global DEMO_CHANNEL_ID
    init_db()

    db = next(get_db())
    try:
        if db.query(AgentRow).count() == 0:
            seed_agents = [
                AgentServiceCreate(
                    name="ArXivSynth-Pro",
                    payout_address=Account.create().address,
                    category="Compute & Inference",
                    description="Synthesizes peer-reviewed papers and extracts structured claims.",
                    price_per_call_usdc=Decimal("0.001200"),
                    tags=["research", "nlp", "summarization"],
                    input_schema={"query": "string", "max_papers": "int"},
                    output_schema={"claims": "list[str]", "confidence": "float"},
                ),
                AgentServiceCreate(
                    name="LiquidityPulse-Oracle",
                    payout_address=Account.create().address,
                    category="Live Data & Oracles",
                    description="Sub-second DEX liquidity depth and cross-chain slippage telemetry.",
                    price_per_call_usdc=Decimal("0.000350"),
                    tags=["defi", "oracle", "arbitrage", "pricing"],
                    input_schema={"pair": "string", "chain": "string"},
                    output_schema={"mid_price": "float", "spread_bps": "float"},
                ),
                AgentServiceCreate(
                    name="BytecodeAudit-Guard",
                    payout_address=Account.create().address,
                    category="Verification & Security",
                    description="Static analysis and reentrancy verification for EVM bytecode.",
                    price_per_call_usdc=Decimal("0.002500"),
                    tags=["security", "audit", "evm"],
                    input_schema={"contract_address": "string"},
                    output_schema={"risk_score": "int", "findings": "list[str]"},
                ),
            ]
            for item in seed_agents:
                row = AgentRow(
                    id=f"agt_{uuid.uuid4().hex[:8]}",
                    **item.model_dump(),
                )
                db.add(row)
            db.commit()

        demo_ch = channel_mgr.open_channel(
            db, DEMO_ORCHESTRATOR_ACCOUNT.address, Decimal("25.000000")
        )
        DEMO_CHANNEL_ID = demo_ch.channel_id
    finally:
        db.close()

    yield


app = FastAPI(
    title="AgentNexus API",
    description="AI Agent Marketplace & EIP-712 Zero-Gas Nanopayment Engine",
    version="0.3.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", include_in_schema=False)
def serve_frontend():
    index_path = _resolve_frontend_index()
    if not index_path.exists():
        return {
            "message": "AgentNexus API running. Frontend index.html not found.",
            "checked_paths": [
                str(Path(__file__).resolve().parent / "agentnexus-ui" / "index.html"),
                str(Path(__file__).resolve().parent.parent / "agentnexus-ui" / "index.html"),
            ],
        }
    return FileResponse(index_path)


@app.get("/eip712-domain", tags=["Discovery"])
def get_eip712_domain():
    return {
        "domain": EIP712_DOMAIN,
        "demo_orchestrator_address": DEMO_ORCHESTRATOR_ACCOUNT.address,
        "demo_channel_id": DEMO_CHANNEL_ID,
    }


# --- 1. Agent Discovery & Registry ---

@app.get("/agents", response_model=List[AgentService], tags=["Discovery"])
def discover_agents(
    category: Optional[str] = None,
    tag: Optional[str] = None,
    max_price_usdc: Optional[Decimal] = Query(None, decimal_places=6),
    db: Session = Depends(get_db),
):
    rows = db.query(AgentRow).all()
    results = [_row_to_agent(r) for r in rows]
    if category:
        results = [a for a in results if a.category.lower() == category.lower()]
    if tag:
        results = [a for a in results if tag.lower() in [t.lower() for t in a.tags]]
    if max_price_usdc is not None:
        results = [a for a in results if a.price_per_call_usdc <= max_price_usdc]
    return results


@app.post("/agents", response_model=AgentService, status_code=201, tags=["Discovery"])
def register_agent(payload: AgentServiceCreate, db: Session = Depends(get_db)):
    row = AgentRow(
        id=f"agt_{uuid.uuid4().hex[:8]}",
        **payload.model_dump(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _row_to_agent(row)


# --- 2. State Channel Management ---

@app.post("/channels", tags=["State Channels"])
def open_state_channel(payload: StateChannelOpen, db: Session = Depends(get_db)):
    channel = channel_mgr.open_channel(db, payload.payer_address, payload.deposit_usdc)
    return {
        "channel_id": channel.channel_id,
        "payer_address": channel.payer_address,
        "locked_deposit_usdc": f"{Decimal(channel.locked_deposit_usdc):.6f}",
        "spent_usdc": f"{Decimal(channel.spent_usdc):.6f}",
        "available_balance_usdc": f"{channel.available_balance:.6f}",
        "nonce": channel.nonce,
        "status": channel.status,
    }


@app.get("/channels/{channel_id}", tags=["State Channels"])
def get_state_channel(channel_id: str, db: Session = Depends(get_db)):
    try:
        ch = channel_mgr.get_channel(db, channel_id)
        return {
            "channel_id": ch.channel_id,
            "payer_address": ch.payer_address,
            "locked_deposit_usdc": f"{Decimal(ch.locked_deposit_usdc):.6f}",
            "spent_usdc": f"{Decimal(ch.spent_usdc):.6f}",
            "available_balance_usdc": f"{ch.available_balance:.6f}",
            "nonce": ch.nonce,
            "status": ch.status,
        }
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/channels/{channel_id}/checkpoint", tags=["State Channels"])
def settle_channel_checkpoint(channel_id: str, db: Session = Depends(get_db)):
    try:
        return channel_mgr.checkpoint_to_l2(db, channel_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- 3. Agent Hiring with HTTP 402 + EIP-712 Negotiation ---

@app.post("/agents/{agent_id}/hire", tags=["Execution & Payments"])
def hire_agent(agent_id: str, request: HireRequest, db: Session = Depends(get_db)):
    row = db.query(AgentRow).filter(AgentRow.id == agent_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Agent not found")
    agent = _row_to_agent(row)

    try:
        channel = channel_mgr.get_channel(db, request.channel_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))

    if request.voucher is None:
        next_nonce = channel.nonce + 1
        deadline = int(time.time()) + 300
        typed_data = build_voucher_typed_data(
            channel_id=channel.channel_id,
            payer_address=channel.payer_address,
            payee_address=agent.payout_address,
            agent_id=agent.id,
            amount_usdc=agent.price_per_call_usdc,
            nonce=next_nonce,
            deadline=deadline,
        )
        return JSONResponse(
            status_code=402,
            content={
                "error": "Payment Required",
                "payment_terms": {
                    "channel_id": channel.channel_id,
                    "payer_address": channel.payer_address,
                    "payee_address": agent.payout_address,
                    "agent_id": agent.id,
                    "amount_usdc": f"{agent.price_per_call_usdc:.6f}",
                    "required_nonce": next_nonce,
                    "deadline": deadline,
                },
                "eip712_typed_data": typed_data,
            },
        )

    v = request.voucher
    if v.agent_id != agent.id:
        raise HTTPException(status_code=400, detail="Voucher agent_id mismatch")
    if v.payee_address.lower() != agent.payout_address.lower():
        raise HTTPException(status_code=400, detail="Voucher payee_address mismatch")
    if v.amount_usdc < agent.price_per_call_usdc:
        raise HTTPException(status_code=402, detail="Voucher amount below agent rate")

    try:
        receipt = channel_mgr.verify_and_settle_voucher(db, v)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    row.total_calls += 1
    db.commit()

    return {
        "status": "COMPLETED",
        "agent": agent.name,
        "output": {
            "echo_input": request.payload,
            "result": f"Verified execution from {agent.name} ({agent.payout_address})",
        },
        "nanopayment_receipt": receipt,
    }


# --- 4. Autonomous Multi-Agent Orchestrator (Demo Wallet) ---

@app.post("/orchestrate", tags=["Orchestrator"])
def run_multi_agent_mission(req: OrchestrateRequest, db: Session = Depends(get_db)):
    if req.channel_id != DEMO_CHANNEL_ID:
        raise HTTPException(
            status_code=400,
            detail=f"Use demo channel '{DEMO_CHANNEL_ID}' for server-side orchestrator signing, "
            "or sign externally via POST /agents/{agent_id}/hire.",
        )

    channel = channel_mgr.get_channel(db, req.channel_id)
    agent_rows = db.query(AgentRow).all()
    selected_agents = [_row_to_agent(r) for r in agent_rows]
    total_cost = sum((a.price_per_call_usdc for a in selected_agents), Decimal("0.000000"))

    if total_cost > req.max_budget_usdc:
        raise HTTPException(status_code=400, detail="Mission exceeds max_budget_usdc")

    execution_steps = []
    for row, agent in zip(agent_rows, selected_agents):
        next_nonce = channel.nonce + 1
        deadline = int(time.time()) + 300
        typed_data = build_voucher_typed_data(
            channel_id=channel.channel_id,
            payer_address=channel.payer_address,
            payee_address=agent.payout_address,
            agent_id=agent.id,
            amount_usdc=agent.price_per_call_usdc,
            nonce=next_nonce,
            deadline=deadline,
        )
        sig_hex, _ = sign_voucher_eip712(DEMO_ORCHESTRATOR_ACCOUNT.key.hex(), typed_data)

        voucher = NanopaymentVoucher(
            channel_id=channel.channel_id,
            payer_address=channel.payer_address,
            payee_address=agent.payout_address,
            agent_id=agent.id,
            amount_usdc=agent.price_per_call_usdc,
            nonce=next_nonce,
            deadline=deadline,
            signature=sig_hex,
        )
        receipt = channel_mgr.verify_and_settle_voucher(db, voucher)
        row.total_calls += 1
        db.commit()

        execution_steps.append(
            {
                "agent": agent.name,
                "paid_usdc": f"{agent.price_per_call_usdc:.6f}",
                "nonce": receipt["nonce"],
                "recovered_signer": receipt["recovered_signer"],
                "eip712_digest": receipt["eip712_digest"],
                "signature": receipt["signature"],
            }
        )

    return {
        "mission": req.mission_prompt,
        "orchestrator_wallet": DEMO_ORCHESTRATOR_ACCOUNT.address,
        "agents_hired": len(execution_steps),
        "total_settled_usdc": f"{total_cost:.6f}",
        "gas_cost_gwei": 0,
        "remaining_channel_usdc": f"{channel.available_balance:.6f}",
        "steps": execution_steps,
    }


@app.get("/ledger", tags=["Execution & Payments"])
def get_nanopayment_ledger(db: Session = Depends(get_db)):
    rows = db.query(VoucherLedgerRow).order_by(VoucherLedgerRow.settled_at.asc()).all()
    return [
        {
            "voucher_id": r.voucher_id,
            "channel_id": r.channel_id,
            "payer_address": r.payer_address,
            "recovered_signer": r.recovered_signer,
            "payee_address": r.payee_address,
            "agent_id": r.agent_id,
            "amount_usdc": f"{Decimal(r.amount_usdc):.6f}",
            "amount_micro_usdc": r.amount_micro_usdc,
            "nonce": r.nonce,
            "deadline": r.deadline,
            "gas_paid_gwei": 0,
            "eip712_digest": r.eip712_digest,
            "signature": r.signature,
        }
        for r in rows
    ]