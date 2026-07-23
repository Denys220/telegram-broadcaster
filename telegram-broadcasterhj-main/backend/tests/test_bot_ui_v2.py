"""Iteration_8 tests — dashboard UX v3 for bot.py (functional button labels).

Covers the following requirements from the operator:
  1. bot.build_dispatcher() imports cleanly and returns a Dispatcher.
  2. _welcome_text() renders the expected fields (unchanged from v2).
  3. main_kb() has exactly the 8 functional buttons in a 4x2 layout, and OLD
     labels '📥 Импортирование' / '📩 Инвайтинг' are gone from bot.py source.
  4. Mongo persistence: get_user_state / set_config / isolation across users.
  5. _forget_account() wipes session file + credentials + user state.
  6. Checkpoint save/load/clear cycle.
  7. Resume path in _start_pipeline honours get_checkpoint + next_index and
     does NOT clear_checkpoint on resume (only on 'fresh').
  8. groups_menu_kb / run_menu_kb / account_menu_kb inline sub-menus.
  9. stats_bump_invited + stats_today increment / read.
 10. /api/telegram/accounts and /api/ still respond (server.py regression).

The tests hit real MongoDB via `bot.db` (motor). All test data uses
throwaway phone / user_id values and is cleaned up in teardown.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "/app/backend")

import bot  # noqa: E402


# ---------------- helpers ----------------
# Motor's AsyncIOMotorClient (used by server.db / bot.db) binds to the FIRST
# event loop it sees. `asyncio.run()` closes its loop on exit, which then
# breaks every subsequent motor call with "Event loop is closed". We keep a
# module-level loop alive for the whole test session and drive coroutines on
# it via run_until_complete.
_LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(_LOOP)


def _run(coro):
    return _LOOP.run_until_complete(coro)


# Monkey-patch asyncio.run for the two tests that call it directly (so the
# same persistent loop is reused).
asyncio.run = _run  # type: ignore[assignment]


# ==========================================================================
# 1. Dispatcher builds cleanly
# ==========================================================================
class TestDispatcherBuild:
    def test_build_dispatcher_returns_dispatcher(self):
        from aiogram import Dispatcher
        dp = bot.build_dispatcher()
        assert isinstance(dp, Dispatcher)

    def test_build_dispatcher_has_many_message_handlers(self):
        dp = bot.build_dispatcher()
        assert len(dp.message.handlers) >= 10


# ==========================================================================
# 2. _welcome_text() renders expected labels
# ==========================================================================
class TestWelcomeText:
    def test_welcome_text_contains_all_labels(self):
        text = asyncio.run(bot._welcome_text(999999999, "Тестер"))
        for token in (
            "Привет,",
            "Сегодня",
            "Импортировано:",
            "Приглашено:",
            "Контактов в базе:",
            "Аккаунт:",
            "Выберите раздел:",
        ):
            assert token in text, f"Missing token in welcome text: {token!r}\n---\n{text}"
        # first_name should be embedded
        assert "Тестер" in text

    def teardown_method(self, _m):
        # remove the user_state doc created above
        asyncio.run(bot.db.user_state.delete_one({"user_id": 999999999}))


# ==========================================================================
# 3. main_kb ordering / labels
# ==========================================================================
class TestMainKeyboard:
    def test_main_kb_has_exactly_8_buttons_in_expected_order(self):
        kb = bot.main_kb()
        rows = [[b.text for b in row] for row in kb.keyboard]
        assert rows == [
            ["⚙️ Настройки групп", "💬 Текст сообщения"],
            ["👥 Список людей",     "🖼 Аватар групп"],
            ["👤 Аккаунт",          "📊 Статистика"],
            ["🚀 Создать группы",   "❓ Помощь"],
        ]
        # persistent + resize on
        assert kb.resize_keyboard is True

    def test_main_kb_wrapped_in_four_rows_of_two(self):
        kb = bot.main_kb()
        assert len(kb.keyboard) == 4
        for row in kb.keyboard:
            assert len(row) == 2

    def test_old_labels_not_present_in_bot_source(self):
        """Grep-check: the OLD reference-photo labels must be gone."""
        src = (Path("/app/backend/bot.py")).read_text(encoding="utf-8")
        assert "📥 Импортирование" not in src, "OLD label '📥 Импортирование' still in bot.py"
        assert "📩 Инвайтинг" not in src, "OLD label '📩 Инвайтинг' still in bot.py"

    def test_help_handler_references_new_labels(self):
        """The on_help handler string must reference all v3 functional labels
        and not the deprecated 'Импортирование'/'Инвайтинг' words."""
        src = inspect.getsource(bot.build_dispatcher)
        # Isolate the on_help block for a tighter check
        idx = src.find("async def on_help")
        assert idx != -1, "on_help handler not found in build_dispatcher"
        help_block = src[idx: idx + 1500]  # generous window
        for token in (
            "Настройки групп",
            "Текст сообщения",
            "Список людей",
            "Аватар групп",
            "Создать группы",
            "Аккаунт",
        ):
            assert token in help_block, f"'{token}' missing from on_help block"
        assert "Инвайтинг" not in help_block, "on_help still references 'Инвайтинг'"
        assert "Импортирование" not in help_block, "on_help still references 'Импортирование'"


# ==========================================================================
# 4. Mongo per-user persistence + isolation
# ==========================================================================
class TestMongoPersistence:
    # Use different IDs from TestForgetAccount to avoid xdist parallel-worker collisions
    U1 = 10101
    U2 = 20202

    def teardown_method(self, _m):
        async def _cleanup():
            await bot.db.user_state.delete_many({"user_id": {"$in": [self.U1, self.U2]}})
        asyncio.run(_cleanup())

    def test_get_user_state_creates_defaults(self):
        st = asyncio.run(bot.get_user_state(self.U1))
        assert st["user_id"] == self.U1
        assert st["active_phone"] is None
        assert st["config"]["group_count"] == bot.DEFAULT_CFG["group_count"]

    def test_set_config_persists_and_reread(self):
        asyncio.run(bot.get_user_state(self.U1))  # ensure doc
        asyncio.run(bot.set_config(self.U1, "group_count", 7))
        st = asyncio.run(bot.get_user_state(self.U1))
        assert st["config"]["group_count"] == 7

    def test_users_isolated(self):
        asyncio.run(bot.set_config(self.U1, "group_count", 11))
        asyncio.run(bot.set_config(self.U2, "group_count", 22))
        s1 = asyncio.run(bot.get_user_state(self.U1))
        s2 = asyncio.run(bot.get_user_state(self.U2))
        assert s1["config"]["group_count"] == 11
        assert s2["config"]["group_count"] == 22

    def test_set_user_state_updates_active_phone(self):
        asyncio.run(bot.set_user_state(self.U1, active_phone="+79999999999"))
        st = asyncio.run(bot.get_user_state(self.U1))
        assert st["active_phone"] == "+79999999999"


# ==========================================================================
# 5. _forget_account wipes session file + creds + can flip active_phone
# ==========================================================================
class TestForgetAccount:
    U = 30303
    OLD = "+79000000091"
    NEW = "+79000000092"

    def setup_method(self, _m):
        # seed creds and a fake session file for OLD
        async def _seed():
            for ph in (self.OLD, self.NEW):
                await bot.db.credentials.update_one(
                    {"phone": ph},
                    {"$set": {"phone": ph, "api_id": 12345, "api_hash": "abc"}},
                    upsert=True,
                )
            await bot.set_user_state(self.U, active_phone=self.OLD)
            # touch a fake .session file for OLD
            sf = bot.SESSIONS_DIR / f"{self.OLD.replace('+','')}.session"
            sf.parent.mkdir(exist_ok=True)
            sf.write_bytes(b"fake-session")
        asyncio.run(_seed())

    def teardown_method(self, _m):
        async def _cleanup():
            await bot.db.credentials.delete_many({"phone": {"$in": [self.OLD, self.NEW]}})
            await bot.db.user_state.delete_one({"user_id": self.U})
        asyncio.run(_cleanup())
        for ph in (self.OLD, self.NEW):
            sf = bot.SESSIONS_DIR / f"{ph.replace('+','')}.session"
            if sf.exists():
                sf.unlink()

    def test_forget_removes_creds_and_session_file(self):
        # sanity
        sf_old = bot.SESSIONS_DIR / f"{self.OLD.replace('+','')}.session"
        assert sf_old.exists()

        asyncio.run(bot._forget_account(self.OLD))

        # credentials removed
        creds = asyncio.run(bot.db.credentials.find_one({"phone": self.OLD}))
        assert creds is None
        # session file gone
        assert not sf_old.exists()

    def test_switch_flow_updates_active_phone(self):
        asyncio.run(bot._forget_account(self.OLD))
        asyncio.run(bot.set_user_state(self.U, active_phone=self.NEW))
        st = asyncio.run(bot.get_user_state(self.U))
        assert st["active_phone"] == self.NEW


# ==========================================================================
# 6. Checkpoint save/load/clear
# ==========================================================================
class TestCheckpoints:
    U = 303
    PH = "+79000000003"

    def teardown_method(self, _m):
        asyncio.run(bot.db.task_checkpoints.delete_many({"user_id": self.U}))

    def test_save_get_clear_cycle(self):
        asyncio.run(bot.save_checkpoint(
            self.U, self.PH,
            status="error", error="boom",
            params={"group_count": 5}, next_index=2,
        ))
        cp = asyncio.run(bot.get_checkpoint(self.U, self.PH))
        assert cp is not None
        assert cp["status"] == "error"
        assert cp["error"] == "boom"
        assert cp["next_index"] == 2
        assert cp["params"]["group_count"] == 5

        asyncio.run(bot.clear_checkpoint(self.U, self.PH))
        cp2 = asyncio.run(bot.get_checkpoint(self.U, self.PH))
        assert cp2 is None


# ==========================================================================
# 7. Resume path in _start_pipeline honours checkpoint
# ==========================================================================
class TestResumeStartIdx:
    def test_start_pipeline_source_reads_checkpoint_on_resume(self):
        src = inspect.getsource(bot._start_pipeline)
        assert "get_checkpoint" in src
        assert "next_index" in src
        # Resume block must be gated by `if resume:` (not else)
        assert "if resume:" in src

    def test_fresh_path_clears_checkpoint_but_resume_does_not(self):
        """Resume must NOT call clear_checkpoint; fresh path must.

        The 'fresh' path lives in cb_run() under action == 'fresh', and it
        clears the checkpoint before invoking _start_pipeline. _start_pipeline
        itself must NOT clear the checkpoint at the top of the resume branch,
        otherwise `next_index` would be lost.
        """
        # Resume branch (top of _start_pipeline) must not clear
        sp_src = inspect.getsource(bot._start_pipeline)
        assert "clear_checkpoint" not in sp_src, (
            "_start_pipeline must not clear the checkpoint — that only happens "
            "on the 'fresh' path (cb_run handler) or when the pipeline "
            "completes successfully inside _run_pipeline."
        )

        # Fresh path in cb_run (inside build_dispatcher) must clear
        disp_src = inspect.getsource(bot.build_dispatcher)
        assert 'action == "fresh"' in disp_src
        assert "clear_checkpoint" in disp_src


# ==========================================================================
# 8. groups_menu_kb + run_menu_kb + account_menu_kb variants
# ==========================================================================
class TestSubMenuKeyboards:
    def _cb_data(self, kb):
        return [btn.callback_data for row in kb.inline_keyboard for btn in row]

    def _texts(self, kb):
        return [btn.text for row in kb.inline_keyboard for btn in row]

    # ---- groups_menu_kb ----
    def test_groups_menu_kb_contains_all_prefixes(self):
        kb = bot.groups_menu_kb()
        cbs = self._cb_data(kb)
        for token in ("grp:count", "grp:name", "grp:username", "grp:preview"):
            assert token in cbs, f"'{token}' missing from groups_menu_kb: {cbs}"

    # ---- run_menu_kb ----
    def test_run_menu_kb_pending_variant_has_resume_and_fresh(self):
        kb = bot.run_menu_kb(has_pending=True)
        cbs = self._cb_data(kb)
        texts = self._texts(kb)
        assert "run:resume" in cbs
        assert "run:fresh" in cbs
        assert any("Продолжить" in t for t in texts)
        assert any("Начать заново" in t for t in texts)

    def test_run_menu_kb_no_pending_variant_has_fresh_only(self):
        kb = bot.run_menu_kb(has_pending=False)
        cbs = self._cb_data(kb)
        texts = self._texts(kb)
        assert "run:fresh" in cbs
        assert "run:resume" not in cbs
        assert any("Запустить" in t for t in texts)

    # ---- account_menu_kb (unchanged from iteration_7) ----
    def test_account_menu_kb_has_connect_and_disconnect(self):
        kb = bot.account_menu_kb()
        cbs = self._cb_data(kb)
        assert "acc:connect" in cbs
        assert "acc:disconnect" in cbs


# ==========================================================================
# 9. stats_bump_invited + stats_today
# ==========================================================================
class TestStats:
    U = 555

    def teardown_method(self, _m):
        asyncio.run(bot.db.daily_stats.delete_many({"user_id": self.U}))

    def test_bump_and_read(self):
        asyncio.run(bot.stats_bump_invited(self.U, 3))
        s = asyncio.run(bot.stats_today(self.U))
        assert s == {"invited": 3, "imported": 0}

    def test_bump_accumulates(self):
        asyncio.run(bot.stats_bump_invited(self.U, 2))
        asyncio.run(bot.stats_bump_invited(self.U, 5))
        s = asyncio.run(bot.stats_today(self.U))
        assert s["invited"] == 7


# ==========================================================================
# 10. Regression: /api/telegram/accounts still responds
# ==========================================================================
def _resolve_base_url():
    """Return REACT_APP_BACKEND_URL from env or /app/frontend/.env."""
    base = os.environ.get("REACT_APP_BACKEND_URL")
    if not base:
        try:
            for line in Path("/app/frontend/.env").read_text().splitlines():
                if line.startswith("REACT_APP_BACKEND_URL="):
                    base = line.split("=", 1)[1].strip()
                    break
        except FileNotFoundError:
            pass
    if not base:
        base = "http://localhost:8001"
    return base.rstrip("/")


class TestAccountsEndpointStillWorks:
    def test_accounts_get_returns_list(self):
        import requests
        base = _resolve_base_url()
        r = requests.get(f"{base}/api/telegram/accounts", timeout=30)
        assert r.status_code == 200, r.text
        body = r.json()
        assert "accounts" in body
        assert isinstance(body["accounts"], list)

    def test_root_api_ok(self):
        import requests
        base = _resolve_base_url()
        r = requests.get(f"{base}/api/", timeout=30)
        assert r.status_code == 200
        assert r.json().get("status") == "ok"
