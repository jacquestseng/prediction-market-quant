"""
Verify Kalshi PROD API key works for read-only access.
This script does NOT place any orders. It only:
  - signs an authenticated request
  - calls GET /exchange/status (no auth needed, sanity check)
  - calls GET /portfolio/balance (auth required, read-only)
  - calls GET /markets (read-only)

If this prints your balance and a sample of live markets, your key is working.
"""
from __future__ import annotations
import base64
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from dotenv import load_dotenv

load_dotenv()

ENV = os.environ["KALSHI_ENV"].lower()
if ENV == "prod":
    BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
    KEY_ID = os.environ["KALSHI_API_KEY_ID"]
    KEY_PATH = os.environ["KALSHI_PRIVATE_KEY_PATH"]
elif ENV == "demo":
    BASE_URL = "https://demo-api.kalshi.co/trade-api/v2"
    KEY_ID = os.environ["KALSHI_DEMO_API_KEY_ID"]
    KEY_PATH = os.environ["KALSHI_DEMO_PRIVATE_KEY_PATH"]
else:
    raise SystemExit(f"Unknown KALSHI_ENV={ENV!r}; expected 'prod' or 'demo'")

print(f"Environment: {ENV}")
print(f"Base URL:    {BASE_URL}")
print(f"Key ID:      {KEY_ID}")
print(f"Key path:    {KEY_PATH}")
print()

# Load private key
with open(KEY_PATH, "rb") as f:
    private_key = serialization.load_pem_private_key(f.read(), password=None)

def sign_request(method: str, path: str) -> dict[str, str]:
    """Sign a request per Kalshi's RSA-PSS scheme.
    Signed string = timestamp_ms + method + path
    """
    ts_ms = str(int(time.time() * 1000))
    msg = f"{ts_ms}{method.upper()}{path}".encode()
    sig = private_key.sign(
        msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256(),
    )
    return {
        "KALSHI-ACCESS-KEY":       KEY_ID,
        "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(),
        "KALSHI-ACCESS-TIMESTAMP": ts_ms,
        "Content-Type":            "application/json",
    }

with httpx.Client(timeout=10.0) as client:
    # 1. Public endpoint — no auth, just confirms connectivity to prod
    r = client.get(f"{BASE_URL}/exchange/status")
    print("GET /exchange/status:", r.status_code)
    print(" ", r.json())
    print()

    # 2. Authenticated read — confirms your key works
    path = "/trade-api/v2/portfolio/balance"
    headers = sign_request("GET", path)
    r = client.get(f"https://api.elections.kalshi.com{path}" if ENV=="prod"
                   else f"https://demo-api.kalshi.co{path}", headers=headers)
    print("GET /portfolio/balance:", r.status_code)
    if r.status_code == 200:
        bal = r.json()
        cents = bal.get("balance", 0)
        print(f"  Real balance: ${cents/100:,.2f}  (raw: {bal})")
    else:
        print("  ERROR:", r.text)
    print()

    # 3. Sample live markets
    r = client.get(f"{BASE_URL}/markets", params={"limit": 5, "status": "open"})
    print("GET /markets (5 open):", r.status_code)
    if r.status_code == 200:
        for m in r.json().get("markets", []):
            print(f"  {m['ticker']:30s}  yes_bid={m.get('yes_bid')}  yes_ask={m.get('yes_ask')}  vol={m.get('volume')}")
    else:
        print("  ERROR:", r.text)
