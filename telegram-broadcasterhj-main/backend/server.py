"""
Telegram Automation Service — MTProto (Telethon)
FastAPI backend orchestrating user-account automation:
  - phone/code login (+ optional 2FA)
  - bulk supergroup creation with public username
  - avatar upload for each group
  - contact filtering (first_name/username == "!" or "?")
  - personalized message send per group
"""
import os
import re
import asyncio
import logging
import secrets as _secrets
import string
import uuid
import base64
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional, Dict, List

from fastapi import FastAPI, APIRouter, HTTPException, UploadFile, File, Form
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from telethon import TelegramClient, functions, types, errors

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

SESSIONS_DIR = ROOT_DIR / "sessions"
AVATARS_DIR = ROOT_DIR / "avatars"
SESSIONS_DIR.mkdir(exist_ok=True)
AVATARS_DIR.mkdir(exist_ok=True)

# --- Tunables --------------------------------------------------------------
GROUP_INTERVAL_SEC = 0.3      # legacy sequential path (kept for tests)
FLOOD_WAIT_CAP_SEC = 60       # max seconds we'll block on a FloodWait retry
RETRY_ATTEMPTS = 3            # default RPC retry count
USERNAME_MAX_TRIES = 15       # how many candidates to try before giving up
USERNAME_SUFFIX_LEN = 4       # random suffix length for username collisions
BATCH_CONCURRENCY = int(os.environ.get("BATCH_CONCURRENCY", "5"))  # how many groups to process in parallel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
log = logging.getLogger("tg-service")

# ---------------- Mongo ----------------
mongo_url = os.environ["MONGO_URL"]
mongo_client = AsyncIOMotorClient(mongo_url)
db = mongo_client[os.environ["DB_NAME"]]

# ---------------- In-memory Telegram state ----------------
# key: phone -> TelegramClient
clients: Dict[str, TelegramClient] = {}
# key: phone -> {phone_code_hash, api_id, api_hash}
login_state: Dict[str, Dict] = {}
# key: phone -> asyncio.Lock (serialize per-account operations)
locks: Dict[str, asyncio.Lock] = {}
# key: task_id -> task info (in-memory log stream)
tasks: Dict[str, Dict] = {}


def _lock(phone: str) -> asyncio.Lock:
    if phone not in locks:
        locks[phone] = asyncio.Lock()
    return locks[phone]


def _slugify_username(base: str, idx: int) -> str:
    """Telegram username rules: 5-32 chars, [a-z0-9_], must start with letter, cannot end with _."""
    s = re.sub(r"[^a-zA-Z0-9_]", "_", base.lower()).strip("_")
    if not s or not s[0].isalpha():
        s = "grp_" + s
    s = f"{s}_{idx}"
    if len(s) > 28:
        s = s[:28].rstrip("_")
    if len(s) < 5:
        s = s + "_grp"
    return s


def _random_suffix(n: int = 5) -> str:
    """Cryptographically secure random suffix for username collision retries."""
    alphabet = string.ascii_lowercase + string.digits
    return "".join(_secrets.choice(alphabet) for _ in range(n))


async def _get_existing_client(phone: str) -> Optional[TelegramClient]:
    """Return the in-memory client for phone, reconnecting if needed."""
    c = clients.get(phone)
    if not c:
        return None
    if not c.is_connected():
        await c.connect()
    return c


async def _load_credentials(phone: str) -> Optional[Dict]:
    """Look up api_id / api_hash from in-memory state, falling back to Mongo."""
    state = login_state.get(phone) or {}
    api_id = state.get("api_id")
    api_hash = state.get("api_hash")
    if api_id and api_hash:
        return {"api_id": api_id, "api_hash": api_hash}
    doc = await db.credentials.find_one({"phone": phone})
    if doc:
        return {"api_id": int(doc["api_id"]), "api_hash": doc["api_hash"]}
    return None


async def _get_client(phone: str, api_id: Optional[int] = None,
                      api_hash: Optional[str] = None) -> TelegramClient:
    """Return the singleton TelegramClient for this phone (creating one if needed)."""
    existing = await _get_existing_client(phone)
    if existing:
        return existing

    if not (api_id and api_hash):
        creds = await _load_credentials(phone)
        if not creds:
            raise HTTPException(400, "Missing api_id/api_hash for this phone")
        api_id, api_hash = creds["api_id"], creds["api_hash"]

    session_path = str(SESSIONS_DIR / phone.replace("+", ""))
    c = TelegramClient(session_path, int(api_id), api_hash, flood_sleep_threshold=FLOOD_WAIT_CAP_SEC)
    await c.connect()
    clients[phone] = c
    login_state.setdefault(phone, {})["api_id"] = int(api_id)
    login_state[phone]["api_hash"] = api_hash
    return c


async def _retry(coro_fn, retries: int = RETRY_ATTEMPTS):
    for attempt in range(retries):
        try:
            return await coro_fn()
        except errors.FloodWaitError as e:
            log.warning("FloodWait %ss, sleeping", e.seconds)
            await asyncio.sleep(min(e.seconds + 1, FLOOD_WAIT_CAP_SEC))
        except errors.RPCError:
            if attempt == retries - 1:
                raise
            await asyncio.sleep(1.5 * (attempt + 1))


async def _fetch_contacts(c: TelegramClient):
    """Fetch the authorized user's Telegram contacts via raw MTProto call
    (Telethon 1.44 removed the convenience `get_contacts()` shortcut)."""
    result = await c(functions.contacts.GetContactsRequest(hash=0))
    return [u for u in result.users if not getattr(u, "bot", False)]


# ---------------- App ----------------
app = FastAPI(title="TG Automation")
api = APIRouter(prefix="/api")


# ---------------- Schemas ----------------
class CredentialsIn(BaseModel):
    phone: str
    api_id: int
    api_hash: str


class SendCodeIn(BaseModel):
    phone: str


class VerifyCodeIn(BaseModel):
    phone: str
    code: str


class VerifyPasswordIn(BaseModel):
    phone: str
    password: str


class ExecuteIn(BaseModel):
    phone: str
    group_count: int = Field(ge=1, le=50)
    group_name_template: str  # e.g. "Study Group {n}" or plain "My Group"
    username_template: Optional[str] = None  # e.g. "study_group_{n}"; if None, derive from group name
    message_text: str
    people_list: str  # raw multiline "Name | DOB | Phone"
    avatar_b64: Optional[str] = None  # base64 data URL or raw base64


# ---------------- Routes ----------------
@api.get("/")
async def root():
    return {"service": "tg-automation", "status": "ok"}


@api.post("/telegram/credentials")
async def save_credentials(body: CredentialsIn):
    """Persist api_id/api_hash for a given phone so login flow can use them."""
    await db.credentials.update_one(
        {"phone": body.phone},
        {"$set": {"phone": body.phone, "api_id": body.api_id, "api_hash": body.api_hash,
                  "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )
    login_state.setdefault(body.phone, {})["api_id"] = body.api_id
    login_state[body.phone]["api_hash"] = body.api_hash
    return {"ok": True}


@api.get("/telegram/status")
async def status(phone: str):
    """Return connection status for a phone."""
    try:
        c = await _get_client(phone)
    except HTTPException:
        return {"connected": False, "authorized": False, "has_credentials": False}
    authorized = await c.is_user_authorized()
    me = await _describe_me(c) if authorized else None
    return {
        "connected": c.is_connected(),
        "authorized": authorized,
        "me": me,
        "has_credentials": True,
    }


async def _describe_me(c: TelegramClient) -> Optional[Dict]:
    """Return a JSON-safe snapshot of the currently authorized user."""
    try:
        u = await c.get_me()
    except Exception as e:  # pragma: no cover - telethon errors bubble
        log.warning("get_me failed: %s", e)
        return None
    return {
        "id": u.id,
        "first_name": u.first_name,
        "last_name": u.last_name,
        "username": u.username,
        "phone": u.phone,
    }


@api.get("/telegram/accounts")
async def list_accounts():
    """Return every account we've ever stored credentials for, with live auth status.
    This lets the UI show a list of connected accounts and switch between them
    without asking the user to re-enter phone/code."""
    docs = await db.credentials.find({}, {"_id": 0}).to_list(length=200)
    out = []
    for d in docs:
        phone = d["phone"]
        authorized = False
        me = None
        try:
            c = await _get_client(phone)
            authorized = await c.is_user_authorized()
            if authorized:
                try:
                    u = await c.get_me()
                    me = {
                        "id": u.id,
                        "first_name": u.first_name or "",
                        "last_name": u.last_name or "",
                        "username": u.username or "",
                    }
                except Exception:
                    pass
        except Exception:
            pass
        out.append({
            "phone": phone,
            "authorized": authorized,
            "me": me,
        })
    # authorized first, then by phone
    out.sort(key=lambda x: (not x["authorized"], x["phone"]))
    return {"accounts": out}


@api.delete("/telegram/accounts")
async def remove_account(phone: str):
    """Delete stored credentials + session for an account."""
    c = clients.pop(phone, None)
    if c:
        try:
            await c.log_out()
        except Exception:
            pass
        try:
            await c.disconnect()
        except Exception:
            pass
    login_state.pop(phone, None)
    sf = SESSIONS_DIR / f"{phone.replace('+','')}.session"
    if sf.exists():
        sf.unlink()
    await db.credentials.delete_one({"phone": phone})
    return {"ok": True}


@api.post("/telegram/send-code")
async def send_code(body: SendCodeIn):
    c = await _get_client(body.phone)
    if await c.is_user_authorized():
        return {"ok": True, "already_authorized": True}
    try:
        sent = await _retry(lambda: c.send_code_request(body.phone))
    except errors.PhoneNumberInvalidError:
        raise HTTPException(400, "Invalid phone number format")
    except errors.ApiIdInvalidError:
        raise HTTPException(400, "Invalid api_id/api_hash")
    login_state.setdefault(body.phone, {})["phone_code_hash"] = sent.phone_code_hash
    return {"ok": True, "already_authorized": False}


@api.post("/telegram/verify-code")
async def verify_code(body: VerifyCodeIn):
    c = await _get_client(body.phone)
    state = login_state.get(body.phone) or {}
    pch = state.get("phone_code_hash")
    if not pch:
        raise HTTPException(400, "No pending code — call /send-code first")
    try:
        user = await c.sign_in(phone=body.phone, code=body.code, phone_code_hash=pch)
        return {"ok": True, "need_2fa": False, "user_id": user.id}
    except errors.SessionPasswordNeededError:
        return {"ok": True, "need_2fa": True}
    except errors.PhoneCodeInvalidError:
        raise HTTPException(400, "Invalid code")
    except errors.PhoneCodeExpiredError:
        raise HTTPException(400, "Code expired, request a new one")


@api.post("/telegram/verify-password")
async def verify_password(body: VerifyPasswordIn):
    c = await _get_client(body.phone)
    try:
        user = await c.sign_in(password=body.password)
        return {"ok": True, "user_id": user.id}
    except errors.PasswordHashInvalidError:
        raise HTTPException(400, "Invalid 2FA password")


@api.post("/telegram/logout")
async def logout(body: SendCodeIn):
    c = clients.get(body.phone)
    if c:
        try:
            await c.log_out()
        except Exception as e:
            log.warning("log_out failed: %s", e)
        await c.disconnect()
        clients.pop(body.phone, None)
    login_state.pop(body.phone, None)
    # remove session file
    sf = SESSIONS_DIR / f"{body.phone.replace('+','')}.session"
    if sf.exists():
        sf.unlink()
    return {"ok": True}


@api.get("/telegram/contacts")
async def contacts(phone: str):
    """Return the filtered contact list used for group creation (first_name/username in {! ?})."""
    c = await _get_client(phone)
    if not await c.is_user_authorized():
        raise HTTPException(401, "Not authorized")
    all_users = await _fetch_contacts(c)
    marked = {"!", "?"}
    filtered = []
    for u in all_users:
        if (u.first_name in marked) or (u.username in marked):
            filtered.append({
                "id": u.id,
                "first_name": u.first_name or "",
                "last_name": u.last_name or "",
                "username": u.username or "",
            })
    return {"total": len(all_users), "matched": len(filtered), "contacts": filtered}


_PEOPLE_SEPARATORS = ("|", "\t", ",")

# DD.MM.YYYY anchor for the compact "ФИО: NAME DOB PHONE / PHONE" format.
_DOB_RE = re.compile(r"\b(\d{1,2}\.\d{1,2}\.\d{4})\b")
# Strip leading "ФИО:" / "FIO:" / "ФИО-" etc.
_NAME_PREFIX_RE = re.compile(r"^\s*(?:ФИО|фио|Ф\.И\.О\.?|FIO|fio)\s*[:\-–—]?\s*", re.IGNORECASE)


def _split_person_line(line: str) -> List[str]:
    """Split a single line into fields using the first separator found."""
    for sep in _PEOPLE_SEPARATORS:
        if sep in line:
            return [p.strip() for p in line.split(sep)]
    return [p.strip() for p in re.split(r"\s{2,}", line)]


def _parse_person_line(line: str) -> Optional[Dict[str, str]]:
    """Parse a single line into {name, dob}. Returns None if the line has no DOB / name."""
    line = line.strip()
    if not line:
        return None

    # 1) Compact format: "ФИО: САЯПИНА … 12.11.1963 79161234567 / +7…"
    m = _DOB_RE.search(line)
    if m:
        dob = m.group(1)
        name_part = line[: m.start()]
        name_part = _NAME_PREFIX_RE.sub("", name_part).strip(" \t-–—:|,")
        # discard everything after DOB (phones, slashes, etc.)
        if name_part:
            return {"name": name_part, "dob": dob}

    # 2) Fallback: separator-based format kept for backwards compatibility
    parts = [p for p in _split_person_line(line) if p]
    if len(parts) < 2:
        return None
    name = _NAME_PREFIX_RE.sub("", parts[0]).strip()
    dob = parts[1]
    if not name or not dob:
        return None
    return {"name": name, "dob": dob}


def _parse_people(raw: str) -> List[Dict[str, str]]:
    """Parse a multi-line list into a list of {name, dob} dicts. Phone numbers are ALWAYS discarded."""
    out: List[Dict[str, str]] = []
    for line in raw.splitlines():
        parsed = _parse_person_line(line)
        if parsed:
            out.append(parsed)
    return out


def _append_log(task_id: str, level: str, msg: str):
    if task_id not in tasks:
        return
    tasks[task_id]["logs"].append({
        "t": datetime.now(timezone.utc).isoformat(),
        "level": level,
        "msg": msg,
    })
    log.info("[%s] %s: %s", task_id, level, msg)


async def _resolve_username(c: TelegramClient, base_username: str, task_id: str) -> Optional[str]:
    """Try base username, then base + random suffix until an available one is found."""
    tried = set()
    candidates = [base_username]
    for _ in range(USERNAME_MAX_TRIES):
        for cand in candidates:
            if cand in tried:
                continue
            tried.add(cand)
            # Telegram username must be 5-32 chars
            if not (5 <= len(cand) <= 32):
                continue
            try:
                available = await c(functions.account.CheckUsernameRequest(username=cand))
                if available:
                    return cand
            except errors.UsernameInvalidError:
                _append_log(task_id, "warn", f"Username '{cand}' invalid, generating alternative")
            except errors.UsernamePurchaseAvailableError:
                _append_log(task_id, "warn", f"Username '{cand}' requires purchase, skipping")
            except errors.FloodWaitError as e:
                await asyncio.sleep(min(e.seconds + 1, 30))
        # generate new candidate list
        base_short = base_username[:22].rstrip("_")
        candidates = [f"{base_short}_{_random_suffix(USERNAME_SUFFIX_LEN)}" for _ in range(3)]
    return None


async def _create_supergroup(c: TelegramClient, title: str, task_id: str):
    """Create a new supergroup and return (channel, InputChannel).
    History-visible toggle is now done in parallel with the rest of the
    per-group operations for speed — see `_process_group_fast`."""
    result = await _retry(lambda: c(functions.channels.CreateChannelRequest(
        title=title, about="", megagroup=True,
    )))
    channel = result.chats[0]
    _append_log(task_id, "ok", f"Created supergroup id={channel.id}")
    input_channel = types.InputChannel(channel_id=channel.id, access_hash=channel.access_hash)
    return channel, input_channel


async def _set_history_visible(c: TelegramClient, input_channel, task_id: str):
    """Make prior chat history VISIBLE to new members
    (Telegram UI → "Chat history for new members" = Visible)."""
    try:
        await _retry(lambda: c(functions.channels.TogglePreHistoryHiddenRequest(
            channel=input_channel, enabled=False,
        )))
        _append_log(task_id, "ok", "История чата для новых участников: Visible")
    except Exception as e:
        _append_log(task_id, "warn", f"Не удалось выставить историю Visible: {e}")


async def _resolve_input_users(c: TelegramClient, users, task_id: str):
    """Resolve a list of user records to InputPeers once so we don't hit
    Telegram's `resolveUsername`/`getUsers` again for every group."""
    resolved = []
    for u in users:
        try:
            resolved.append(await c.get_input_entity(u.id))
        except Exception as ie:
            _append_log(task_id, "warn", f"Skip contact {u.id}: {ie}")
    return resolved


async def _invite_filtered_users(c: TelegramClient, input_channel, filtered_users, task_id: str):
    """Invite the pre-filtered ! / ? contacts into the given channel.
    Accepts either raw User objects OR pre-resolved InputPeers (for speed —
    the caller can resolve once and reuse across many groups)."""
    try:
        if filtered_users and hasattr(filtered_users[0], "user_id"):
            input_users = list(filtered_users)  # already InputPeers
        else:
            input_users = await _resolve_input_users(c, filtered_users, task_id)
        if input_users:
            await _retry(lambda: c(functions.channels.InviteToChannelRequest(
                channel=input_channel, users=input_users,
            )))
            _append_log(task_id, "ok", f"Invited {len(input_users)} filtered contacts")
        else:
            _append_log(task_id, "warn", "No invitable users after resolution")
    except errors.UserPrivacyRestrictedError:
        _append_log(task_id, "warn", "Some users have privacy restrictions, continuing")
    except Exception as e:
        _append_log(task_id, "warn", f"Invite step warning: {e}")


def _normalize_username_base(raw: str) -> str:
    """Clean a candidate username so it passes Telegram's rules."""
    base = re.sub(r"[^a-zA-Z0-9_]", "_", raw.lower()).strip("_")
    if base and not base[0].isalpha():
        base = "g_" + base
    if len(base) < 5:
        base = base + "_grp"
    return base[:32]


async def _assign_public_username_fast(c: TelegramClient, input_channel, base: str, task_id: str):
    """Assign a public username with no CheckUsernameRequest — try UpdateUsername
    directly, on conflict/invalid retry with a random suffix. Saves one RPC
    round-trip per group compared to the two-step (check + update) approach."""
    candidates = [base] + [
        f"{base[:22].rstrip('_')}_{_random_suffix(USERNAME_SUFFIX_LEN)}"
        for _ in range(USERNAME_MAX_TRIES)
    ]
    for cand in candidates:
        if not (5 <= len(cand) <= 32):
            continue
        try:
            await c(functions.channels.UpdateUsernameRequest(
                channel=input_channel, username=cand,
            ))
            _append_log(task_id, "ok", f"Public username set: @{cand}")
            return cand
        except (errors.UsernameOccupiedError, errors.UsernameInvalidError):
            continue  # try next candidate silently
        except errors.UsernamePurchaseAvailableError:
            continue
        except errors.FloodWaitError as e:
            await asyncio.sleep(min(e.seconds + 1, 30))
        except Exception as e:
            _append_log(task_id, "warn", f"Set username failed: {e}")
            return None
    _append_log(task_id, "warn", "Could not find an available username after retries")
    return None


async def _upload_avatar_once(c: TelegramClient, avatar_path: Optional[Path],
                              task_id: str) -> Optional[types.InputChatUploadedPhoto]:
    """Upload the avatar file ONCE and return an InputChatUploadedPhoto that
    can be reused across many EditPhotoRequests. None if no avatar given."""
    if not avatar_path or not avatar_path.exists():
        return None
    try:
        uploaded = await c.upload_file(str(avatar_path))
        return types.InputChatUploadedPhoto(file=uploaded)
    except Exception as e:
        _append_log(task_id, "warn", f"Avatar upload failed: {e}")
        return None


async def _apply_avatar_cached(c: TelegramClient, input_channel,
                               photo: Optional[types.InputChatUploadedPhoto], task_id: str):
    """Apply a pre-uploaded avatar photo to the given channel."""
    if photo is None:
        return
    try:
        await c(functions.channels.EditPhotoRequest(channel=input_channel, photo=photo))
        _append_log(task_id, "ok", "Group avatar applied")
    except Exception as e:
        _append_log(task_id, "warn", f"Avatar set failed: {e}")


async def _process_group_fast(
    c: TelegramClient, idx: int, params: "ExecuteIn",
    invite_peers, people, uploaded_photo: Optional[types.InputChatUploadedPhoto],
    task_id: str,
):
    """Speed-optimized per-group pipeline:
      1) sequentially: CreateChannelRequest (only step whose result other
         RPCs depend on)
      2) concurrently: TogglePreHistoryHidden + InviteToChannel +
         UpdateUsername (with random-suffix fallback) + EditPhoto +
         SendMessage — Telegram accepts these in parallel.
    That collapses ~7 sequential round-trips into 1 + (max of the parallel)."""
    title = _group_title(params.group_name_template, idx, params.group_count)
    _, input_channel = await _create_supergroup(c, title, task_id)

    person = people[idx - 1] if idx - 1 < len(people) else None
    text = _build_message(params.message_text, person)
    username_base = _username_base_for(params, idx)

    await asyncio.gather(
        _set_history_visible(c, input_channel, task_id),
        _invite_filtered_users(c, input_channel, invite_peers, task_id),
        _assign_public_username_fast(c, input_channel, username_base, task_id),
        _apply_avatar_cached(c, input_channel, uploaded_photo, task_id),
        _send_group_message(c, input_channel, text, task_id),
        return_exceptions=True,
    )


async def _create_groups_batch(
    c: TelegramClient, params: "ExecuteIn", invite_peers, people,
    uploaded_photo: Optional[types.InputChatUploadedPhoto], task_id: str,
    start_idx: int, already_done: List[int],
    on_start=None, on_done=None,
    concurrency: int = BATCH_CONCURRENCY,
):
    """Create groups start_idx+1..group_count in PARALLEL with bounded concurrency.
    `already_done` is a list of indices to skip (resume from checkpoint).
    Returns (completed_indices, errors_by_idx). Callers get progress via
    the on_start / on_done async callbacks."""
    done_set = set(already_done)
    sem = asyncio.Semaphore(max(1, concurrency))
    completed: List[int] = []
    errors_by_idx: Dict[int, BaseException] = {}
    completed_lock = asyncio.Lock()

    async def _one(idx: int):
        async with sem:
            if on_start:
                await on_start(idx)
            try:
                await _process_group_fast(c, idx, params, invite_peers, people, uploaded_photo, task_id)
                async with completed_lock:
                    completed.append(idx)
                if on_done:
                    await on_done(idx, None)
            except BaseException as e:  # noqa: BLE001
                errors_by_idx[idx] = e
                if on_done:
                    await on_done(idx, e)

    todo = [i for i in range(start_idx + 1, params.group_count + 1) if i not in done_set]
    tasks = [asyncio.create_task(_one(i)) for i in todo]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    completed.sort()
    return completed, errors_by_idx


async def _apply_username_once(c: TelegramClient, input_channel, username: str, task_id: str) -> bool:
    """Call UpdateUsername. Returns True on success."""
    await _retry(lambda: c(functions.channels.UpdateUsernameRequest(
        channel=input_channel, username=username,
    )))
    _append_log(task_id, "ok", f"Public username set: @{username}")
    return True


async def _assign_public_username(c: TelegramClient, input_channel, base: str, task_id: str):
    """Resolve an available username (with fallback random suffixes) and apply it."""
    chosen = await _resolve_username(c, base, task_id)
    if not chosen:
        _append_log(task_id, "warn", "Could not find an available username after retries")
        return
    try:
        await _apply_username_once(c, input_channel, chosen, task_id)
        return
    except errors.UsernameOccupiedError:
        _append_log(task_id, "warn", f"@{chosen} taken after check — retrying with random suffix")
    except Exception as e:
        _append_log(task_id, "warn", f"Could not set username: {e}")
        return
    # one more attempt after race condition
    alt = await _resolve_username(c, base, task_id)
    if not alt:
        return
    try:
        await _apply_username_once(c, input_channel, alt, task_id)
    except Exception as e:
        _append_log(task_id, "warn", f"Could not set username: {e}")


async def _apply_avatar(c: TelegramClient, input_channel, avatar_path: Optional[Path], task_id: str):
    """Upload and set the given avatar for the channel. No-op if no avatar given."""
    if not avatar_path or not avatar_path.exists():
        return
    try:
        uploaded = await c.upload_file(str(avatar_path))
        photo = types.InputChatUploadedPhoto(file=uploaded)
        await _retry(lambda: c(functions.channels.EditPhotoRequest(
            channel=input_channel, photo=photo,
        )))
        _append_log(task_id, "ok", "Group avatar applied")
    except Exception as e:
        _append_log(task_id, "warn", f"Avatar upload failed: {e}")


def _build_message(base_text: str, person: Optional[Dict[str, str]]) -> str:
    """Compose the single message posted to a group.
    Per the operator's screenshot: the appended line is just '<NAME> <DOB>' —
    no 'ФИО:' prefix, no extra separator characters — so it visually matches
    the rows in the base text list."""
    if not person:
        return base_text
    return f"{base_text}\n\n{person['name']} {person['dob']}"


async def _send_group_message(c: TelegramClient, input_channel, text: str, task_id: str):
    try:
        await _retry(lambda: c.send_message(input_channel, text))
        _append_log(task_id, "ok", "Message sent")
    except Exception as e:
        _append_log(task_id, "warn", f"Send message failed: {e}")


def _group_title(template: str, idx: int, total: int) -> str:  # noqa: ARG001
    """Return the group title for a given index.
    If the template contains an explicit '{n}' placeholder it is replaced with the
    index; otherwise the template is used AS-IS for every group (no automatic
    numbering, per the operator's requirement)."""
    if "{n}" in template:
        return template.replace("{n}", str(idx))
    return template


def _username_base_for(params: "ExecuteIn", idx: int) -> str:
    """Compute a normalized username base for group #idx."""
    if params.username_template:
        raw = params.username_template.replace("{n}", str(idx))
    else:
        raw = _slugify_username(params.group_name_template.replace("{n}", str(idx)), idx)
    return _normalize_username_base(raw)


async def _process_group(
    c: TelegramClient, idx: int, params: "ExecuteIn",
    filtered_users, people, avatar_path: Optional[Path], task_id: str,
):
    """Run the full per-group pipeline: create → invite → username → avatar → message."""
    title = _group_title(params.group_name_template, idx, params.group_count)
    _append_log(task_id, "info", f"[{idx}/{params.group_count}] Creating supergroup '{title}'...")
    try:
        _channel, input_channel = await _create_supergroup(c, title, task_id)
    except Exception as e:
        _append_log(task_id, "error", f"Failed to create group: {e}")
        return

    await _invite_filtered_users(c, input_channel, filtered_users, task_id)
    await _assign_public_username(c, input_channel, _username_base_for(params, idx), task_id)
    await _apply_avatar(c, input_channel, avatar_path, task_id)

    person = people[idx - 1] if idx - 1 < len(people) else None
    await _send_group_message(c, input_channel, _build_message(params.message_text, person), task_id)


async def _load_filtered_contacts(c: TelegramClient, task_id: str):
    """Fetch contacts and keep only ones whose first_name/username == ! or ?."""
    all_users = await _fetch_contacts(c)
    marked = {"!", "?"}
    filtered = [u for u in all_users if (u.first_name in marked) or (u.username in marked)]
    _append_log(task_id, "info",
                f"Filtered contacts (first_name/username == '!' or '?'): {len(filtered)}")
    if not filtered:
        _append_log(task_id, "error",
                    "No contacts match the filter. Cannot create groups (need at least one member).")
    return filtered


async def _execute_flow(task_id: str, phone: str, params: "ExecuteIn", avatar_path: Optional[Path]):
    """Coordinator: validate → fetch contacts → loop over groups."""
    try:
        c = await _get_client(phone)
        if not await c.is_user_authorized():
            _append_log(task_id, "error", "Not authorized. Login first.")
            tasks[task_id]["status"] = "error"
            return

        people = _parse_people(params.people_list)
        _append_log(task_id, "info", f"Parsed {len(people)} people (phone numbers discarded)")
        if len(people) < params.group_count:
            _append_log(task_id, "warn",
                        f"Only {len(people)} records, but {params.group_count} groups requested. "
                        f"Groups beyond record count will use no personal data.")

        filtered_users = await _load_filtered_contacts(c, task_id)
        if not filtered_users:
            tasks[task_id]["status"] = "error"
            return

        async with _lock(phone):
            for i in range(params.group_count):
                await _process_group(c, i + 1, params, filtered_users, people, avatar_path, task_id)
                await asyncio.sleep(GROUP_INTERVAL_SEC)

        tasks[task_id]["status"] = "done"
        _append_log(task_id, "ok", "All done.")
    except Exception as e:
        log.exception("execute_flow crashed")
        _append_log(task_id, "error", f"Fatal: {e}")
        tasks[task_id]["status"] = "error"


@api.post("/telegram/execute")
async def execute(body: ExecuteIn):
    c = await _get_client(body.phone)
    if not await c.is_user_authorized():
        raise HTTPException(401, "Not authorized. Login first.")

    # save avatar if provided
    avatar_path: Optional[Path] = None
    if body.avatar_b64:
        raw = body.avatar_b64
        if raw.startswith("data:"):
            raw = raw.split(",", 1)[1]
        try:
            data = base64.b64decode(raw)
            avatar_path = AVATARS_DIR / f"{uuid.uuid4().hex}.jpg"
            avatar_path.write_bytes(data)
        except Exception as e:
            raise HTTPException(400, f"Invalid avatar image: {e}")

    task_id = uuid.uuid4().hex[:12]
    tasks[task_id] = {
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "logs": [],
    }
    asyncio.create_task(_execute_flow(task_id, body.phone, body, avatar_path))
    return {"ok": True, "task_id": task_id}


@api.get("/telegram/task/{task_id}")
async def get_task(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Task not found")
    return t


# ---------------- lifecycle ----------------
@app.on_event("startup")
async def _startup():
    log.info("TG service starting — sessions dir=%s", SESSIONS_DIR)
    try:
        # Import lazily so a bot-side import error never blocks the API.
        from bot import start_bot  # noqa: WPS433
        await start_bot()
    except Exception:  # pragma: no cover
        log.exception("Failed to start Telegram bot (API still up)")


@app.on_event("shutdown")
async def _shutdown():
    try:
        from bot import stop_bot  # noqa: WPS433
        await stop_bot()
    except Exception:  # pragma: no cover
        log.warning("stop_bot failed", exc_info=True)
    for phone, c in list(clients.items()):
        try:
            await c.disconnect()
        except Exception:
            pass
    mongo_client.close()


app.include_router(api)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
