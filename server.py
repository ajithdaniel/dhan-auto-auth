"""
Minimal FastAPI server for Dhan auth.
Drop into any project — provides /auth/status, /auth/refresh, /auth/token endpoints.

Usage:
    # Set env vars
    export DHAN_CLIENT_ID=your_client_id
    export DHAN_API_KEY=xxx
    export DHAN_API_SECRET=xxx
    export DHAN_MOBILE=your_mobile_number
    export DHAN_TOTP_SECRET=BASE32SECRET
    export DHAN_PIN=123456  # optional

    # Run
    uvicorn server:app --port 8000
"""
import os
import logging
from fastapi import FastAPI, HTTPException

from dhan_auth import DhanAuth

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

app = FastAPI(title="Dhan Auth Service")

auth = DhanAuth(
    client_id=os.environ["DHAN_CLIENT_ID"],
    api_key=os.environ["DHAN_API_KEY"],
    api_secret=os.environ["DHAN_API_SECRET"],
    mobile=os.environ["DHAN_MOBILE"],
    totp_secret=os.environ["DHAN_TOTP_SECRET"],
    pin=os.environ.get("DHAN_PIN", ""),
    token_file=os.environ.get("TOKEN_FILE", "data/token.json"),
)


@app.get("/api/auth/status")
def status():
    return {"success": True, **auth.status()}


@app.post("/api/auth/refresh")
def refresh():
    try:
        data = auth.refresh()
        return {
            "success": True,
            "message": "Token refreshed",
            "client_id": data.get("dhanClientId"),
            "expires_at": data.get("expires_at"),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/auth/token")
def get_token():
    """Get current valid token (auto-refreshes if expired)."""
    try:
        return {"success": True, "access_token": auth.token()}
    except Exception as e:
        raise HTTPException(status_code=401, detail=str(e))


@app.post("/api/auth/consent/generate")
def generate_consent():
    try:
        url = auth.get_consent_url()
        return {"success": True, "consent_url": url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/auth/consent/consume")
def consume_consent(token_id: str):
    try:
        data = auth.consume(token_id)
        return {"success": True, "client_id": data.get("dhanClientId")}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/health")
def health():
    info = auth.status()
    return {"status": "healthy", "token_valid": info.get("is_valid", False)}
