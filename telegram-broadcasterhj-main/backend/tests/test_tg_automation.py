"""Backend API tests for TG Automation service."""
import os
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL")
if not BASE_URL:
    # fallback: read from frontend/.env
    from pathlib import Path
    env_path = Path(__file__).parent.parent.parent / "frontend" / ".env"
    for line in env_path.read_text().splitlines():
        if line.startswith("REACT_APP_BACKEND_URL="):
            BASE_URL = line.split("=", 1)[1].strip()
            break
BASE_URL = BASE_URL.rstrip("/")

TEST_PHONE = "+380111111111"
TEST_API_ID = 12345
TEST_API_HASH = "dummyhashfortest0000000000000000"


@pytest.fixture(scope="module")
def api_client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


# ---------------- Root/Health ----------------
class TestRoot:
    def test_root_endpoint(self, api_client):
        r = api_client.get(f"{BASE_URL}/api/")
        assert r.status_code == 200
        data = r.json()
        assert data.get("service") == "tg-automation"
        assert data.get("status") == "ok"


# ---------------- Status endpoint ----------------
class TestStatus:
    def test_status_unknown_phone(self, api_client):
        """Unknown phone with no creds -> connected:false, authorized:false, has_credentials:false"""
        r = api_client.get(f"{BASE_URL}/api/telegram/status", params={"phone": "+380999999999"})
        assert r.status_code == 200
        data = r.json()
        assert data["connected"] == False
        assert data["authorized"] == False
        assert data["has_credentials"] == False


# ---------------- Credentials flow ----------------
class TestCredentials:
    def test_save_credentials(self, api_client):
        payload = {"phone": TEST_PHONE, "api_id": TEST_API_ID, "api_hash": TEST_API_HASH}
        r = api_client.post(f"{BASE_URL}/api/telegram/credentials", json=payload)
        assert r.status_code == 200
        assert r.json().get("ok") == True

    def test_status_after_credentials(self, api_client):
        """After saving creds, status should attempt to build client -> has_credentials should be True.
        Note: after connect() (not signed in), authorized should be False."""
        r = api_client.get(f"{BASE_URL}/api/telegram/status", params={"phone": TEST_PHONE})
        assert r.status_code == 200
        data = r.json()
        assert data["authorized"] == False
        assert data["has_credentials"] == True


# ---------------- Send code ----------------
class TestSendCode:
    def test_send_code_with_creds_does_not_crash(self, api_client):
        """send-code with saved creds but invalid api_hash should return 4xx/5xx JSON, not crash."""
        r = api_client.post(f"{BASE_URL}/api/telegram/send-code", json={"phone": TEST_PHONE})
        # Telegram will reject; server should return a JSON error body, not a 500 with no body
        # Accept any 4xx or 5xx, but must be JSON
        assert r.status_code >= 400
        try:
            body = r.json()
        except Exception:
            pytest.fail(f"send-code did not return JSON body. status={r.status_code}, text={r.text[:200]}")
        # either detail or ok:false
        assert ("detail" in body) or (body.get("ok") == False)


# ---------------- Verify code without send-code ----------------
class TestVerifyCode:
    def test_verify_code_without_send_code(self, api_client):
        """verify-code without prior send-code should return 400 mentioning code."""
        # Use a fresh phone that hasn't had send-code called
        fresh_phone = "+380222222222"
        # first save creds so _get_client works
        api_client.post(f"{BASE_URL}/api/telegram/credentials",
                        json={"phone": fresh_phone, "api_id": TEST_API_ID, "api_hash": TEST_API_HASH})
        r = api_client.post(f"{BASE_URL}/api/telegram/verify-code",
                            json={"phone": fresh_phone, "code": "12345"})
        assert r.status_code == 400
        body = r.json()
        assert "code" in body.get("detail", "").lower()


# ---------------- Execute without auth ----------------
class TestExecuteAuth:
    def test_execute_without_auth_returns_401(self, api_client):
        payload = {
            "phone": TEST_PHONE,
            "group_count": 1,
            "group_name_template": "Test {n}",
            "username_template": None,
            "message_text": "hello",
            "people_list": "John | 01.01.2000 | +380111",
            "avatar_b64": None,
        }
        r = api_client.post(f"{BASE_URL}/api/telegram/execute", json=payload)
        assert r.status_code == 401
        body = r.json()
        assert "not authorized" in body.get("detail", "").lower()


# ---------------- Contacts endpoint without auth ----------------
class TestContactsAuth:
    def test_contacts_without_auth_returns_401(self, api_client):
        """GET /api/telegram/contacts should return 401 (NOT 500) when session is not authorized.
        This validates the _fetch_contacts (raw MTProto) fix at the API boundary."""
        # ensure creds exist for the phone
        api_client.post(
            f"{BASE_URL}/api/telegram/credentials",
            json={"phone": TEST_PHONE, "api_id": TEST_API_ID, "api_hash": TEST_API_HASH},
        )
        r = api_client.get(f"{BASE_URL}/api/telegram/contacts", params={"phone": TEST_PHONE})
        assert r.status_code == 401, f"expected 401 got {r.status_code} body={r.text[:200]}"
        body = r.json()
        assert "not authorized" in body.get("detail", "").lower()


# ---------------- Task lookup ----------------
class TestTask:
    def test_get_nonexistent_task(self, api_client):
        r = api_client.get(f"{BASE_URL}/api/telegram/task/nonexistent")
        assert r.status_code == 404
