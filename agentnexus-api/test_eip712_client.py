import httpx
from eth_account import Account

BASE_URL = "http://127.0.0.1:8000"


def main():
    # 1. External AI agent generates its own private key (server never sees this)
    client_wallet = Account.create()
    print(f"[Client] Generated Agent Wallet: {client_wallet.address}")

    with httpx.Client(base_url=BASE_URL) as http:
        # 2. Open a state channel funded with 10.000000 USDC
        ch = http.post(
            "/channels",
            json={"payer_address": client_wallet.address, "deposit_usdc": "10.000000"},
        ).json()
        channel_id = ch["channel_id"]
        print(f"[Channel] Opened {channel_id} | Balance: {ch['available_balance_usdc']} USDC")

        # 3. Discover an agent
        agent = http.get("/agents").json()[0]
        print(f"[Discover] Selected {agent['name']} ({agent['price_per_call_usdc']} USDC/call)")

        # 4. Call without voucher -> expect HTTP 402 with EIP-712 typed data
        r_quote = http.post(
            f"/agents/{agent['id']}/hire",
            json={"channel_id": channel_id, "payload": {"query": "EIP-712 state channels"}},
        )
        assert r_quote.status_code == 402, f"Expected 402, got {r_quote.status_code}"
        quote = r_quote.json()
        terms = quote["payment_terms"]
        typed_data = quote["eip712_typed_data"]
        print(f"[HTTP 402] Received EIP-712 quote (nonce={terms['required_nonce']})")

        # 5. Sign the EIP-712 typed data locally with the client's private key
        signed = Account.sign_typed_data(client_wallet.key, full_message=typed_data)
        sig_hex = signed.signature.hex()
        if not sig_hex.startswith("0x"):
            sig_hex = f"0x{sig_hex}"

        valid_voucher = {
            "channel_id": terms["channel_id"],
            "payer_address": terms["payer_address"],
            "payee_address": terms["payee_address"],
            "agent_id": terms["agent_id"],
            "amount_usdc": terms["amount_usdc"],
            "nonce": terms["required_nonce"],
            "deadline": terms["deadline"],
            "signature": sig_hex,
        }

        # 6. Tamper test: alter amount by +0.000001 USDC without re-signing -> must fail
        tampered_voucher = {**valid_voucher, "amount_usdc": "0.001201"}
        r_tamper = http.post(
            f"/agents/{agent['id']}/hire",
            json={"channel_id": channel_id, "payload": {}, "voucher": tampered_voucher},
        )
        print(f"[Tamper Test] HTTP {r_tamper.status_code} -> {r_tamper.json()['detail']}")
        assert r_tamper.status_code == 400

        # 7. Submit the valid signed voucher -> expect HTTP 200 & zero-gas settlement
        r_ok = http.post(
            f"/agents/{agent['id']}/hire",
            json={
                "channel_id": channel_id,
                "payload": {"query": "EIP-712 state channels"},
                "voucher": valid_voucher,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        receipt = r_ok.json()["nanopayment_receipt"]
        print(
            f"[Settled] HTTP 200 | Signer: {receipt['recovered_signer']} "
            f"| Digest: {receipt['eip712_digest'][:18]}... "
            f"| Remaining: {receipt['remaining_channel_usdc']} USDC"
        )


if __name__ == "__main__":
    main()