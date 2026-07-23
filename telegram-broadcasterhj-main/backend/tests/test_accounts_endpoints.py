"""Tests for the new multi-account endpoints:
- GET  /api/telegram/accounts
- DELETE /api/telegram/accounts?phone=...
Also covers the seed accounts +380111111111 / +380222222222 from previous iteration.
"""
import os
import re
import time
from pathlib import Path

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL")
if not BASE_URL:
    env_path = Path(__file__).parent.parent.parent / "frontend" / ".env"
    for line in env_path.read_text().splitlines():
        if line.startswith("REACT_APP_BACKEND_URL="):
            BASE_URL = line.split("=", 1)[1].strip()
            break
BASE_URL = BASE_URL.rstrip("/")

SESSIONS_DIR = Path("/app/backend/sessions")

SEED_PHONES = ["+380111111111", "+380222222222"]
NEW_PHONE = "+380333333333"
API_ID = 12345
API_HASH = "dummyhashfortest0000000000000000"


@pytest.fixture(scope="module")
def api_client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


# ---------------- GET /api/telegram/accounts ----------------
class TestListAccounts:
    def test_list_shape(self, api_client):
        r = api_client.get(f"{BASE_URL}/api/telegram/accounts")
        assert r.status_code == 200, r.text
        data = r.json()
        assert "accounts" in data and isinstance(data["accounts"], list)
        # each entry has required keys
        for a in data["accounts"]:
            assert set(["phone", "authorized", "me"]).issubset(a.keys())
            assert isinstance(a["phone"], str)
            assert isinstance(a["authorized"], bool)
            # me is either None or a dict with a few keys
            assert (a["me"] is None) or isinstance(a["me"], dict)

    def test_seed_phones_listed_with_authorized_false(self, api_client):
        # ensure seed creds exist (idempotent upsert)
        for p in SEED_PHONES:
            api_client.post(
                f"{BASE_URL}/api/telegram/credentials",
                json={"phone": p, "api_id": API_ID, "api_hash": API_HASH},
            )
        r = api_client.get(f"{BASE_URL}/api/telegram/accounts")
        assert r.status_code == 200
        data = r.json()
        phones = {a["phone"]: a for a in data["accounts"]}
        for p in SEED_PHONES:
            assert p in phones, f"Seed phone {p} missing from accounts list"
            assert phones[p]["authorized"] == False, (
                f"Seed phone {p} should be authorized:false (no real session) — got {phones[p]}"
            )
            # no session -> me should be None
            assert phones[p]["me"] is None


# ---------------- DELETE /api/telegram/accounts ----------------
class TestRemoveAccount:
    def test_delete_flow_full(self, api_client):
        # 1) create the credential
        r = api_client.post(
            f"{BASE_URL}/api/telegram/credentials",
            json={"phone": NEW_PHONE, "api_id": API_ID, "api_hash": API_HASH},
        )
        assert r.status_code == 200 and r.json().get("ok") == True

        # 2) sanity: it now appears in the list
        r = api_client.get(f"{BASE_URL}/api/telegram/accounts")
        assert r.status_code == 200
        phones_before = {a["phone"] for a in r.json()["accounts"]}
        assert NEW_PHONE in phones_before

        # 3) delete
        r = api_client.delete(
            f"{BASE_URL}/api/telegram/accounts", params={"phone": NEW_PHONE}
        )
        assert r.status_code == 200, r.text
        assert r.json().get("ok") == True

        # 4) subsequent GET no longer lists it
        r = api_client.get(f"{BASE_URL}/api/telegram/accounts")
        assert r.status_code == 200
        phones_after = {a["phone"] for a in r.json()["accounts"]}
        assert NEW_PHONE not in phones_after, (
            f"{NEW_PHONE} still present after DELETE: {phones_after}"
        )

        # 5) session file is gone
        sf = SESSIONS_DIR / f"{NEW_PHONE.replace('+', '')}.session"
        assert not sf.exists(), f"Session file {sf} still present after DELETE"

    def test_delete_missing_phone_does_not_500(self, api_client):
        # deleting a phone that was never registered should still return ok:true (idempotent)
        r = api_client.delete(
            f"{BASE_URL}/api/telegram/accounts",
            params={"phone": "+380000000000"},
        )
        assert r.status_code == 200, r.text
        assert r.json().get("ok") == True


# ---------------- Mongo persistence check (via HTTP) ----------------
class TestMongoPersistence:
    def test_credentials_are_persisted(self, api_client):
        """POST /credentials should upsert; GET /accounts should reflect it. Then delete."""
        phone = "+380444444444"
        api_client.post(
            f"{BASE_URL}/api/telegram/credentials",
            json={"phone": phone, "api_id": API_ID, "api_hash": API_HASH},
        )
        r = api_client.get(f"{BASE_URL}/api/telegram/accounts")
        assert phone in {a["phone"] for a in r.json()["accounts"]}
        # cleanup
        api_client.delete(
            f"{BASE_URL}/api/telegram/accounts", params={"phone": phone}
        )
        r2 = api_client.get(f"{BASE_URL}/api/telegram/accounts")
        assert phone not in {a["phone"] for a in r2.json()["accounts"]}
