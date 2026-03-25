"""
Example: Use DhanAuth in any Python project.
"""
from dhan_auth import DhanAuth

# Initialize (reads from token.json if exists)
auth = DhanAuth(
    client_id="1105137599",
    api_key="your_app_id",
    api_secret="your_app_secret",
    mobile="9003xxxxxx",
    totp_secret="YOUR_BASE32_TOTP_SECRET",
    pin="123456",
    token_file="data/token.json",
)

# ── Option 1: Auto-refresh (headless browser) ──
token_data = auth.refresh()
print(f"Token: {token_data['accessToken'][:30]}...")
print(f"Expires: {token_data.get('expires_at')}")

# ── Option 2: Use with dhanhq library ──
from dhanhq import dhanhq

access_token = auth.token()  # auto-refreshes if expired
dhan = dhanhq("1105137599", access_token)
data = dhan.intraday_minute_data(
    security_id="13", exchange_segment="IDX_I",
    instrument_type="INDEX", from_date="2026-03-26",
    to_date="2026-03-26", interval=5
)
print(f"Candles: {len(data.get('data', {}).get('close', []))}")

# ── Option 3: Manual flow (no browser needed) ──
url = auth.get_consent_url()
print(f"Open in browser: {url}")
# After login, paste the tokenId from redirect URL:
# token_data = auth.consume("paste-tokenId-here")

# ── Check status ──
info = auth.status()
print(f"Valid: {info['is_valid']} | Hours left: {info['hours_remaining']}")
