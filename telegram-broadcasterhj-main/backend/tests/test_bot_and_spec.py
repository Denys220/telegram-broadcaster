"""Tests for the new Telegram-bot interface and the updated parser/message spec.

Covers:
- bot.py imports cleanly and exposes start_bot / stop_bot coroutines and
  a build_dispatcher() factory that returns an aiogram Dispatcher with all
  the expected command handlers wired up.
- New compact people-list format: 'ФИО: <NAME> <DOB> <PHONE> / <PHONE>'
  -> phones NEVER leak into the parsed result.
- Backward-compatible people-list formats still parse.
- _build_message uses the new single-line 'ФИО: <name> <dob>' format.
- _group_title no longer auto-numbers plain templates.
- Env vars BOT_TOKEN / DEFAULT_API_ID / DEFAULT_API_HASH are populated.
"""
from __future__ import annotations

import inspect
import os
import re
import sys

import pytest

sys.path.insert(0, "/app/backend")


# ==========================================================================
# bot.py import + module surface
# ==========================================================================
class TestBotModuleImport:
    def test_bot_module_imports_cleanly(self):
        import bot  # noqa: F401
        assert bot is not None

    def test_start_and_stop_bot_are_coroutines(self):
        import bot
        assert inspect.iscoroutinefunction(bot.start_bot), "start_bot must be async"
        assert inspect.iscoroutinefunction(bot.stop_bot), "stop_bot must be async"

    def test_build_dispatcher_exists_and_is_callable(self):
        import bot
        assert callable(bot.build_dispatcher), "build_dispatcher must be callable"


# ==========================================================================
# Dispatcher wiring — handlers for every documented command
# ==========================================================================
class TestDispatcherWiring:
    def test_dispatcher_returns_aiogram_dispatcher(self):
        from aiogram import Dispatcher
        import bot
        dp = bot.build_dispatcher()
        assert isinstance(dp, Dispatcher)

    def test_dispatcher_has_enough_message_handlers(self):
        """At least 10 message handlers should be registered
        (/start, /help, /accounts, /connect, /count, /name, /username,
         /message, /people, /avatar, /preview, /reset, /run + FSM states)."""
        import bot
        dp = bot.build_dispatcher()
        handlers = dp.message.handlers
        assert len(handlers) >= 10, (
            f"Expected >=10 message handlers, got {len(handlers)}"
        )

    def test_all_documented_commands_covered(self):
        """Cross-check that source of build_dispatcher references every
        section / callback that the dashboard UX v3 exposes.

        NOTE: v3 replaced the previous v2 'Импортирование / Инвайтинг' pair
        with 6 functional reply-keyboard buttons + inline sub-menus. Group
        settings live under 'grp:*' callbacks and pipeline start lives under
        'run:*' callbacks. Account section still uses 'acc:*'.
        """
        import bot
        src = inspect.getsource(bot.build_dispatcher)
        for token in (
            # commands / core
            "CommandStart", "BTN_HELP", "BTN_STATS", "BTN_GROUPS",
            "BTN_MESSAGE", "BTN_PEOPLE", "BTN_AVATAR", "BTN_ACCT",
            "BTN_RUN", "BTN_BACK",
            # account subsection callbacks (routed one-per-handler)
            "acc:connect", "acc:disconnect",
            # groups subsection actions (matched via startswith + split)
            "grp:", "count", "name", "username", "preview",
            # run subsection actions (matched via startswith + split)
            "run:", "resume", "fresh",
            # FSM states
            "Login.waiting_phone", "Login.waiting_code", "Login.waiting_password",
            "Compose.waiting_count", "Compose.waiting_name",
            "Compose.waiting_username", "Compose.waiting_message",
            "Compose.waiting_people", "Compose.waiting_avatar",
        ):
            assert token in src, f"Token '{token}' not registered in dispatcher"


# ==========================================================================
# Env vars available in the running process
# ==========================================================================
class TestBotEnvironment:
    def test_bot_token_present(self):
        # Re-read from the process env — bot.py already snapshots at import time,
        # but the env var itself must be set for polling to succeed.
        assert os.environ.get("BOT_TOKEN"), "BOT_TOKEN missing from process env"

    def test_default_api_id_present(self):
        val = os.environ.get("DEFAULT_API_ID")
        assert val, "DEFAULT_API_ID missing from process env"
        assert val.isdigit(), f"DEFAULT_API_ID must be numeric, got {val!r}"

    def test_default_api_hash_present(self):
        val = os.environ.get("DEFAULT_API_HASH")
        assert val, "DEFAULT_API_HASH missing from process env"
        assert len(val) >= 16, f"DEFAULT_API_HASH looks too short: {val!r}"


# ==========================================================================
# _parse_people — new compact "ФИО: NAME DOB PHONE / PHONE" format
# ==========================================================================
class TestParsePeopleCompactFIOFormat:
    """New operator spec: 'ФИО: САЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963 79161234567 / +79161234567'
    should parse into {name: 'САЯПИНА ЛЮДМИЛА ЮРЬЕВНА', dob: '12.11.1963'}.
    Phone digits MUST NOT appear anywhere in the parsed output."""

    def test_full_compact_line(self):
        from server import _parse_people
        line = "ФИО: САЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963 79161234567 / +79161234567"
        recs = _parse_people(line)
        assert recs == [{"name": "САЯПИНА ЛЮДМИЛА ЮРЬЕВНА", "dob": "12.11.1963"}]
        # phone digits must NOT appear anywhere
        blob = str(recs)
        assert "79161234567" not in blob
        assert "+79161234567" not in blob
        # broad check: no run of 7+ digits
        assert not re.search(r"\d{7,}", blob), f"Digit run leaked: {blob}"

    def test_line_without_fio_prefix(self):
        """A line missing 'ФИО:' prefix but containing NAME + DOB + phone still parses."""
        from server import _parse_people
        line = "Иванов Иван 01.01.2000 +38012345"
        recs = _parse_people(line)
        assert len(recs) == 1
        assert recs[0]["name"] == "Иванов Иван"
        assert recs[0]["dob"] == "01.01.2000"
        # phone gone
        assert "38012345" not in str(recs)

    def test_case_variants_of_fio_prefix(self):
        from server import _parse_people
        variants = [
            "ФИО: Петров Пётр 05.05.1980 79001112233",
            "фио: Петров Пётр 05.05.1980 79001112233",
            "FIO: Петров Пётр 05.05.1980 79001112233",
            "Ф.И.О. Петров Пётр 05.05.1980 79001112233",
        ]
        for v in variants:
            recs = _parse_people(v)
            assert len(recs) == 1, f"Failed to parse variant: {v!r}"
            assert recs[0]["dob"] == "05.05.1980"
            assert "Петров Пётр" in recs[0]["name"]
            assert "79001112233" not in str(recs), f"phone leaked for {v!r}"

    def test_multiple_compact_lines(self):
        from server import _parse_people
        raw = (
            "ФИО: САЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963 79161234567 / +79161234567\n"
            "ФИО: ИВАНОВ ИВАН ИВАНОВИЧ 01.02.1970 79001234500\n"
        )
        recs = _parse_people(raw)
        assert len(recs) == 2
        assert recs[0]["name"] == "САЯПИНА ЛЮДМИЛА ЮРЬЕВНА"
        assert recs[0]["dob"] == "12.11.1963"
        assert recs[1]["name"] == "ИВАНОВ ИВАН ИВАНОВИЧ"
        assert recs[1]["dob"] == "01.02.1970"
        for ph in ("79161234567", "79001234500"):
            assert ph not in str(recs)


class TestParsePeopleBackwardsCompat:
    """The old separator-based formats must still work."""

    def test_pipe_format(self):
        from server import _parse_people
        recs = _parse_people("Иван Иванов | 01.01.2000 | +380")
        assert recs == [{"name": "Иван Иванов", "dob": "01.01.2000"}]

    def test_comma_format(self):
        from server import _parse_people
        recs = _parse_people("Иван Иванов, 01.01.2000, +380")
        assert recs == [{"name": "Иван Иванов", "dob": "01.01.2000"}]

    def test_tab_format(self):
        from server import _parse_people
        recs = _parse_people("Иван Иванов\t01.01.2000\t+380")
        assert recs == [{"name": "Иван Иванов", "dob": "01.01.2000"}]


# ==========================================================================
# _build_message — new single-line NAME + DOB format (no 'ФИО' prefix)
# ==========================================================================
class TestBuildMessageNewFormat:
    def test_appends_single_line_name_dob(self):
        from server import _build_message
        base = "Здравствуйте!"
        person = {"name": "САЯПИНА ЛЮДМИЛА ЮРЬЕВНА", "dob": "12.11.1963"}
        out = _build_message(base, person)
        assert out == f"{base}\n\nСАЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963"
        assert "ФИО" not in out, f"Output must NOT contain 'ФИО' prefix: {out!r}"

    def test_matches_list_row_format(self):
        """Screenshot spec: the appended line must look EXACTLY like a row
        from the base list — no 'ФИО:' label and no extra separator."""
        from server import _build_message
        base = "Список квартир:\n\nСАЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963"
        person = {"name": "ЮРГАЕВ ЕГОР ЕГОРОВИЧ", "dob": "06.09.1974"}
        out = _build_message(base, person)
        assert "ФИО" not in out
        assert out.endswith("ЮРГАЕВ ЕГОР ЕГОРОВИЧ 06.09.1974")

    def test_yurgaev_exact_from_spec(self):
        """(a) from spec: _build_message('Hi', {name:'ЮРГАЕВ ЕГОР ЕГОРОВИЧ','dob':'06.09.1974'})."""
        from server import _build_message
        out = _build_message("Hi", {"name": "ЮРГАЕВ ЕГОР ЕГОРОВИЧ", "dob": "06.09.1974"})
        assert out == "Hi\n\nЮРГАЕВ ЕГОР ЕГОРОВИЧ 06.09.1974"

    def test_no_full_name_or_dob_labels(self):
        """Old labels 'Full Name:' / 'Date of Birth:' / 'ФИО' must all be gone."""
        from server import _build_message
        out = _build_message("Hi", {"name": "N", "dob": "01.01.2000"})
        assert "Full Name" not in out
        assert "Date of Birth" not in out
        assert "Имя" not in out and "рождения" not in out
        assert "ФИО" not in out
        assert "ФИО:" not in out
        assert "ФИО " not in out

    def test_none_person_returns_base_unchanged(self):
        from server import _build_message
        assert _build_message("Base text", None) == "Base text"

    def test_no_phone_digits_leak(self):
        from server import _build_message
        out = _build_message("Hi", {"name": "X", "dob": "01.01.2000"})
        # no 7+ digit runs (dob has 4-digit year at most)
        assert not re.search(r"\d{5,}", out.replace("01.01.2000", "")), (
            f"unexpected digit run in {out!r}"
        )


# ==========================================================================
# _group_title — no auto-numbering for plain templates (spec change)
# ==========================================================================
class TestGroupTitleNoAutoNumber:
    def test_plain_template_used_as_is_for_every_idx(self):
        from server import _group_title
        assert _group_title("Учебная группа", 1, 5) == "Учебная группа"
        assert _group_title("Учебная группа", 3, 5) == "Учебная группа"
        assert _group_title("Учебная группа", 5, 5) == "Учебная группа"

    def test_placeholder_still_interpolated(self):
        from server import _group_title
        assert _group_title("Group {n}", 2, 5) == "Group 2"
        assert _group_title("Group {n}", 1, 5) == "Group 1"
