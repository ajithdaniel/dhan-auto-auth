"""
Dhan OAuth Authenticator — Standalone, reusable module.

Automates the full Dhan OAuth flow:
  1. Generate consent via API
  2. Playwright browser login (mobile → TOTP → PIN)
  3. Consume consent → accessToken

Usage:
    from dhan_auth import DhanAuth

    auth = DhanAuth(
        client_id="your_client_id",
        api_key="your_app_id",
        api_secret="your_app_secret",
        mobile="your_mobile",
        totp_secret="your_base32_secret",
        pin="123456",  # optional
    )

    # Full auto refresh (browser automation)
    token = auth.refresh()
    print(token["accessToken"], token["expires_at"])

    # Manual flow (you open browser, paste tokenId)
    url = auth.get_consent_url()
    token = auth.consume("paste-tokenId-here")

    # Check status
    info = auth.status()
    print(info["is_valid"], info["hours_remaining"])

    # Get token (auto-refreshes if expired)
    access_token = auth.token()

Requirements:
    pip install playwright pyotp requests python-dateutil
    playwright install chromium
"""

import json
import time
import logging
import concurrent.futures
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict
from urllib.parse import urlparse, parse_qs

import pyotp
import requests

logger = logging.getLogger(__name__)


class DhanAuth:
    """
    Dhan OAuth authenticator with token persistence and auto-refresh.

    Stores token in a JSON file. Refreshes via headless Playwright
    browser automation (mobile + TOTP). 30-min cooldown between
    refresh attempts to avoid burning Dhan's daily consent limit.
    """

    AUTH_URL = "https://auth.dhan.co"
    REDIRECT_URL = "http://localhost:7000"

    def __init__(
        self,
        client_id: str,
        api_key: str,
        api_secret: str,
        mobile: str,
        totp_secret: str,
        pin: str = "",
        token_file: str = "data/token.json",
    ):
        self.client_id = client_id
        self.api_key = api_key
        self.api_secret = api_secret
        self.mobile = mobile
        self.totp_secret = totp_secret
        self.pin = pin
        self.token_file = Path(token_file)
        self._data: Optional[Dict] = None
        self._last_refresh: float = 0
        self._cooldown: int = 1800  # 30 min
        self._load()

    # ──────────────────────────────────────────
    # PUBLIC API
    # ──────────────────────────────────────────

    def token(self) -> str:
        """Get valid access token. Auto-refreshes if expired."""
        if not self._is_valid():
            if time.time() - self._last_refresh >= self._cooldown:
                self._last_refresh = time.time()
                self.refresh()
        if not self._data or "accessToken" not in self._data:
            raise Exception("No valid token. Call refresh() or consume().")
        return self._data["accessToken"]

    def refresh(self, headless: bool = True) -> Dict:
        """Full OAuth refresh via Playwright browser automation."""
        logger.info("Starting Dhan OAuth refresh...")

        # Step 1: Generate consent
        consent_id = self._generate_consent()
        if not consent_id:
            raise Exception("Failed to generate consent ID")

        consent_url = f"{self.AUTH_URL}/login/consentApp-login?consentAppId={consent_id}"
        logger.info(f"Consent URL: {consent_url}")

        # Step 2: Browser login (in thread to avoid asyncio conflicts)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            token_id = pool.submit(self._browser_login, consent_url, headless).result(timeout=120)
        if not token_id:
            raise Exception("Browser login failed — no tokenId captured")

        # Step 3: Consume consent → accessToken
        token_data = self._consume_consent(token_id)
        if not token_data:
            raise Exception("Failed to consume consent")

        # Save with metadata
        token_data["authenticated_at"] = time.time()
        expiry = token_data.get("expiryTime", "")
        if expiry:
            try:
                from dateutil.parser import parse as parse_dt
                token_data["expires_in"] = max(3600, parse_dt(expiry).timestamp() - time.time())
                token_data["expires_at"] = expiry
            except Exception:
                token_data["expires_in"] = 86400
        else:
            token_data["expires_in"] = 86400
        token_data["refreshed_at"] = datetime.now().isoformat()

        self._save(token_data)
        logger.info(f"Token refreshed — expires: {token_data.get('expires_at', '?')}")
        return token_data

    def get_consent_url(self) -> str:
        """Generate consent URL for manual browser auth."""
        cid = self._generate_consent()
        if not cid:
            raise Exception("Failed to generate consent")
        return f"{self.AUTH_URL}/login/consentApp-login?consentAppId={cid}"

    def consume(self, token_id: str) -> Dict:
        """Consume tokenId from manual browser redirect."""
        data = self._consume_consent(token_id)
        if not data:
            raise Exception("Failed to consume consent")
        data["authenticated_at"] = time.time()
        data["expires_in"] = 86400
        data["refreshed_at"] = datetime.now().isoformat()
        self._save(data)
        return data

    def status(self) -> Dict:
        """Get current token status."""
        if not self._data:
            return {"has_token": False, "is_valid": False}
        auth_at = self._data.get("authenticated_at", 0)
        exp_in = self._data.get("expires_in", 86400)
        remaining = max(0, (auth_at + exp_in) - time.time())
        return {
            "has_token": True,
            "is_valid": self._is_valid(),
            "client_id": self._data.get("dhanClientId", ""),
            "hours_remaining": round(remaining / 3600, 2),
            "expires_at": self._data.get("expires_at", ""),
            "refreshed_at": self._data.get("refreshed_at", ""),
        }

    # ──────────────────────────────────────────
    # OAUTH API CALLS
    # ──────────────────────────────────────────

    def _generate_consent(self) -> Optional[str]:
        url = f"{self.AUTH_URL}/app/generate-consent?client_id={self.client_id}"
        headers = {"app_id": self.api_key, "app_secret": self.api_secret}
        try:
            r = requests.post(url, headers=headers, timeout=30)
            if r.status_code == 200:
                return r.json().get("consentAppId")
            logger.error(f"Consent failed: {r.status_code} {r.text}")
        except Exception as e:
            logger.error(f"Consent error: {e}")
        return None

    def _consume_consent(self, token_id: str) -> Optional[Dict]:
        url = f"{self.AUTH_URL}/app/consumeApp-consent?tokenId={token_id}"
        headers = {"app_id": self.api_key, "app_secret": self.api_secret}
        try:
            r = requests.post(url, headers=headers, timeout=30)
            if r.status_code == 200:
                data = r.json()
                if data.get("accessToken"):
                    return data
            logger.error(f"Consume failed: {r.status_code} {r.text}")
        except Exception as e:
            logger.error(f"Consume error: {e}")
        return None

    # ──────────────────────────────────────────
    # PLAYWRIGHT BROWSER LOGIN
    # ──────────────────────────────────────────

    def _get_totp(self) -> str:
        remaining = 30 - (int(time.time()) % 30)
        if remaining < 5:
            time.sleep(remaining + 1)
        return pyotp.TOTP(self.totp_secret).now()

    def _click_button(self, page) -> bool:
        for text in ["Proceed", "Continue", "Verify", "Submit", "Login"]:
            btn = page.locator(f'button:has-text("{text}")').first
            try:
                if btn.is_visible(timeout=1000):
                    if "kite" not in btn.inner_text().lower():
                        btn.click()
                        return True
            except Exception:
                continue
        # Fallback: first visible button
        for i in range(page.locator("button:visible").count()):
            btn = page.locator("button:visible").nth(i)
            try:
                if "kite" in btn.inner_text().lower():
                    continue
                bbox = btn.bounding_box()
                if bbox and bbox["width"] > 50 and bbox["height"] > 30:
                    btn.click()
                    return True
            except Exception:
                continue
        return False

    def _enter_totp(self, page) -> bool:
        try:
            page.wait_for_timeout(2000)
            code = self._get_totp()
            logger.info(f"TOTP: {code}")

            # Strategy 1: maxlength=1 inputs
            inputs = page.locator('input:visible[maxlength="1"]')
            if inputs.count() >= 4:
                for i, d in enumerate(code):
                    if i < inputs.count():
                        inputs.nth(i).click()
                        page.wait_for_timeout(50)
                        inputs.nth(i).press_sequentially(d)
                        page.wait_for_timeout(100)
                page.wait_for_timeout(3000)
                self._maybe_click_submit(page)
                return True

            # Strategy 2: small inputs (width < 80px, no placeholder)
            all_inp = page.evaluate('''() => Array.from(document.querySelectorAll('input'))
                .filter(el => el.offsetParent !== null)
                .map(el => ({w: el.getBoundingClientRect().width, p: el.placeholder}))''')
            small = [x for x in all_inp if 20 < x["w"] < 80 and not x["p"]]

            if len(small) >= 4:
                loc = page.locator("input:visible")
                filled = 0
                for idx in range(loc.count()):
                    if filled >= len(code):
                        break
                    inp = loc.nth(idx)
                    try:
                        bbox = inp.bounding_box()
                        ph = inp.get_attribute("placeholder") or ""
                        if bbox and 20 < bbox["width"] < 80 and not ph:
                            inp.click()
                            page.wait_for_timeout(50)
                            inp.press_sequentially(code[filled])
                            page.wait_for_timeout(100)
                            filled += 1
                    except Exception:
                        continue
                if filled >= 4:
                    page.wait_for_timeout(3000)
                    self._maybe_click_submit(page)
                    return True

            # Strategy 3: single maxlength=6 input
            single = page.locator('input:visible[maxlength="6"]')
            if single.count() > 0:
                single.first.click()
                single.first.press_sequentially(code)
                page.wait_for_timeout(3000)
                self._maybe_click_submit(page)
                return True

            logger.error("No TOTP inputs found")
            return False
        except Exception as e:
            logger.error(f"TOTP failed: {e}")
            return False

    def _maybe_click_submit(self, page):
        text = page.inner_text("body").lower()
        if "verify with totp" in text or "authenticator app" in text:
            logger.info("Auto-submit didn't fire, clicking button...")
            self._click_button(page)
            page.wait_for_timeout(2000)

    def _enter_pin(self, page) -> bool:
        if not self.pin:
            logger.warning("PIN page detected but no PIN configured")
            return False
        try:
            page.wait_for_timeout(2000)
            logger.info(f"Entering PIN ({len(self.pin)} digits)...")

            # Strategy 1: password-type inputs
            inputs = page.locator('input[type="password"]:visible')
            if inputs.count() >= 4:
                for i, d in enumerate(self.pin):
                    if i < inputs.count():
                        inputs.nth(i).click()
                        inputs.nth(i).press_sequentially(d)
                        page.wait_for_timeout(50)
                page.wait_for_timeout(500)
                self._click_button(page)
                return True

            # Strategy 2: small tel/text inputs (Dhan uses type=tel for PIN too)
            all_inp = page.evaluate('''() => Array.from(document.querySelectorAll('input'))
                .filter(el => el.offsetParent !== null)
                .map(el => ({w: el.getBoundingClientRect().width, p: el.placeholder}))''')
            small = [x for x in all_inp if 20 < x["w"] < 80 and not x["p"]]

            if len(small) >= 4:
                loc = page.locator("input:visible")
                filled = 0
                for idx in range(loc.count()):
                    if filled >= len(self.pin):
                        break
                    inp = loc.nth(idx)
                    try:
                        bbox = inp.bounding_box()
                        ph = inp.get_attribute("placeholder") or ""
                        if bbox and 20 < bbox["width"] < 80 and not ph:
                            inp.click()
                            page.wait_for_timeout(50)
                            inp.press_sequentially(self.pin[filled])
                            page.wait_for_timeout(100)
                            filled += 1
                    except Exception:
                        continue
                if filled >= 4:
                    logger.info(f"Entered PIN in {filled} boxes")
                    page.wait_for_timeout(500)
                    self._click_button(page)
                    return True

            logger.warning("No PIN inputs found")
            return False
        except Exception as e:
            logger.error(f"PIN failed: {e}")
            return False

    def _browser_login(self, consent_url: str, headless: bool = True) -> Optional[str]:
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=headless,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
                )
                ctx = browser.new_context(
                    viewport={"width": 1280, "height": 720},
                    user_agent="Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                )
                page = ctx.new_page()
                captured = {}

                def on_route(route):
                    if "tokenId" in route.request.url:
                        tid = parse_qs(urlparse(route.request.url).query).get("tokenId", [None])[0]
                        if tid:
                            captured["id"] = tid
                        route.abort()
                    else:
                        route.continue_()

                page.route("**/localhost*", on_route)
                page.route("*://localhost:*/**", on_route)

                # 1. Navigate
                page.goto(consent_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3000)

                # 2. Mobile number
                mobile_inp = page.locator('input[type="text"]:visible, input[type="tel"]:visible, input[type="number"]:visible').first
                mobile_inp.wait_for(state="visible", timeout=15000)
                mobile_inp.fill(self.mobile)
                page.wait_for_timeout(500)
                self._click_button(page)
                page.wait_for_timeout(5000)

                # 3. TOTP
                if not self._enter_totp(page):
                    browser.close()
                    return None
                page.wait_for_timeout(5000)

                # 4. PIN (if needed)
                if "tokenId" not in page.url and "id" not in captured:
                    text = page.inner_text("body").lower()
                    if any(k in text for k in ["enter pin", "your pin", "welcome"]):
                        self._enter_pin(page)
                        page.wait_for_timeout(5000)

                # 5. Capture tokenId
                if "id" in captured:
                    browser.close()
                    return captured["id"]
                if "tokenId" in page.url:
                    tid = parse_qs(urlparse(page.url).query).get("tokenId", [None])[0]
                    browser.close()
                    return tid

                # Wait up to 30s
                deadline = time.time() + 30
                while time.time() < deadline:
                    if "id" in captured:
                        browser.close()
                        return captured["id"]
                    if "tokenId" in page.url:
                        tid = parse_qs(urlparse(page.url).query).get("tokenId", [None])[0]
                        browser.close()
                        return tid
                    page.wait_for_timeout(500)

                logger.error(f"Timeout. Final URL: {page.url}")
                browser.close()
                return None
        except Exception as e:
            logger.error(f"Browser error: {e}", exc_info=True)
            return None

    # ──────────────────────────────────────────
    # TOKEN FILE PERSISTENCE
    # ──────────────────────────────────────────

    def _load(self):
        if self.token_file.exists():
            try:
                self._data = json.loads(self.token_file.read_text())
                # Normalize legacy keys
                if "access_token" in self._data and "accessToken" not in self._data:
                    self._data["accessToken"] = self._data["access_token"]
                if "client_id" in self._data and "dhanClientId" not in self._data:
                    self._data["dhanClientId"] = self._data["client_id"]
            except Exception as e:
                logger.error(f"Load error: {e}")

    def _save(self, data: Dict):
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(data, indent=2))
        self._data = data

    def _is_valid(self) -> bool:
        if not self._data or "accessToken" not in self._data:
            return False
        auth_at = self._data.get("authenticated_at", 0)
        exp_in = self._data.get("expires_in", 86400)
        return time.time() < (auth_at + exp_in - 3600)  # 1hr buffer
