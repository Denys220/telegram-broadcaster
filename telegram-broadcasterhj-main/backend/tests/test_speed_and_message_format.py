"""Tests for the January-2026 speed + message-format change:

Spec (from user screenshot):
  * The line appended to each group message must match the format of the rows
    of the base text list — plain '<NAME> <DOB>' — with NO 'ФИО' prefix and NO
    extra colon/space.
  * Group creation should be faster (~4-5s per group). Concretely:
      - server.GROUP_INTERVAL_SEC dropped 1.2 -> 0.3
      - bot.py's per-group sleep dropped 1.2 -> 0.3
  * server exposes a new helper _resolve_input_users(client, users, task_id).
  * bot._run_pipeline resolves InputPeers ONCE before the group loop and
    reuses them across every iteration (big RPC-latency win).
  * _invite_filtered_users is dual-mode: accepts raw User objects OR
    pre-resolved InputPeers.
"""
from __future__ import annotations

import inspect
import re
import sys

import pytest

sys.path.insert(0, "/app/backend")

import server  # noqa: E402
import bot  # noqa: E402


# ==========================================================================
# _build_message — new plain "NAME DOB" format (no 'ФИО' prefix)
# ==========================================================================
class TestBuildMessagePlainFormat:
    """Every case listed in the review request (a)-(d)."""

    def test_a_hi_yurgaev(self):
        out = server._build_message(
            "Hi", {"name": "ЮРГАЕВ ЕГОР ЕГОРОВИЧ", "dob": "06.09.1974"}
        )
        assert out == "Hi\n\nЮРГАЕВ ЕГОР ЕГОРОВИЧ 06.09.1974"

    def test_b_appended_row_matches_list_format(self):
        base = "Список квартир:\n\nСАЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963"
        out = server._build_message(
            base, {"name": "ЮРГАЕВ ЕГОР ЕГОРОВИЧ", "dob": "06.09.1974"}
        )
        assert "ФИО" not in out
        assert out.endswith("ЮРГАЕВ ЕГОР ЕГОРОВИЧ 06.09.1974")
        # And the appended line is separated from the base by exactly one blank line
        assert out == f"{base}\n\nЮРГАЕВ ЕГОР ЕГОРОВИЧ 06.09.1974"

    def test_c_no_person_returns_base_unchanged(self):
        assert server._build_message("Hi", None) == "Hi"

    def test_d_never_contains_fio_prefix(self):
        for person in [
            {"name": "ЮРГАЕВ ЕГОР ЕГОРОВИЧ", "dob": "06.09.1974"},
            {"name": "САЯПИНА ЛЮДМИЛА ЮРЬЕВНА", "dob": "12.11.1963"},
            {"name": "N", "dob": "01.01.2000"},
        ]:
            out = server._build_message("Base", person)
            assert "ФИО:" not in out, f"'ФИО:' leaked in {out!r}"
            assert "ФИО " not in out, f"'ФИО ' leaked in {out!r}"
            assert "ФИО" not in out, f"'ФИО' leaked in {out!r}"


# ==========================================================================
# GROUP_INTERVAL_SEC dropped to 0.3
# ==========================================================================
class TestGroupIntervalTuning:
    def test_server_group_interval_is_0_3(self):
        assert hasattr(server, "GROUP_INTERVAL_SEC")
        assert server.GROUP_INTERVAL_SEC == 0.3, (
            f"expected 0.3, got {server.GROUP_INTERVAL_SEC!r}"
        )

    def test_bot_pipeline_no_artificial_sleep(self):
        """Iteration 11: bot._run_pipeline delegates to _create_groups_batch
        (parallel with Semaphore). There is no per-iteration sleep at all —
        the old 0.3s / 1.2s / 0s inter-group sleeps must be gone from
        _run_pipeline (batch does its own scheduling)."""
        src = inspect.getsource(bot._run_pipeline)
        assert "asyncio.sleep(0.3)" not in src, "old 0.3s sleep still present in bot._run_pipeline"
        assert "asyncio.sleep(1.2)" not in src, "old 1.2s sleep still present in bot._run_pipeline"


# ==========================================================================
# _resolve_input_users helper + pipeline uses it once
# ==========================================================================
class TestResolveInputUsersHelper:
    def test_helper_exists_and_is_coroutine(self):
        assert hasattr(server, "_resolve_input_users")
        assert inspect.iscoroutinefunction(server._resolve_input_users)

    def test_helper_signature(self):
        sig = inspect.signature(server._resolve_input_users)
        params = list(sig.parameters.keys())
        # (client, users, task_id)
        assert len(params) == 3, f"expected 3 params, got {params}"

    def test_bot_imports_resolve_input_users(self):
        """bot.py must import _resolve_input_users from server."""
        assert hasattr(bot, "_resolve_input_users"), (
            "bot.py does not import _resolve_input_users from server"
        )

    def test_pipeline_resolves_once_before_loop(self):
        """The critical speed win: _resolve_input_users must be called BEFORE
        the group batch and the resulting variable must be passed into
        _create_groups_batch (which internally hands it to _process_group_fast
        for every parallel group)."""
        src = inspect.getsource(bot._run_pipeline)
        assert "_resolve_input_users" in src, (
            "_run_pipeline does not call _resolve_input_users"
        )
        m = re.search(
            r"(\w+)\s*=\s*await\s+_resolve_input_users\s*\(", src
        )
        assert m, f"expected an assignment '<var> = await _resolve_input_users(...)' in _run_pipeline:\n{src}"
        var_name = m.group(1)
        assert var_name == "invite_peers", (
            f"expected the cached variable to be named 'invite_peers', got {var_name!r}"
        )
        # Iteration 11: invite_peers is now passed into _create_groups_batch
        # (not directly into _process_group_fast). The batch fans it out.
        pattern = rf"_create_groups_batch\([^)]*\b{re.escape(var_name)}\b"
        assert re.search(pattern, src, re.DOTALL), (
            f"expected _create_groups_batch(..., {var_name}, ...) in _run_pipeline:\n{src}"
        )

    def test_pipeline_resolves_BEFORE_group_loop(self):
        """The resolve step must happen OUTSIDE the batch call —
        i.e. its position in the source must come before the
        `_create_groups_batch` invocation."""
        src = inspect.getsource(bot._run_pipeline)
        resolve_pos = src.find("_resolve_input_users")
        batch_pos = src.find("_create_groups_batch")
        assert resolve_pos != -1 and batch_pos != -1
        assert resolve_pos < batch_pos, (
            "The resolve step must happen BEFORE _create_groups_batch "
            "(otherwise we'd re-resolve inside every parallel group task "
            "and lose the speed win)."
        )


# ==========================================================================
# _invite_filtered_users dual-mode (raw User OR pre-resolved InputPeer)
# ==========================================================================
class TestInviteFilteredUsersDualMode:
    def test_source_has_fast_path_for_input_peers(self):
        src = inspect.getsource(server._invite_filtered_users)
        # The fast path checks .user_id (which is present on InputPeerUser but
        # NOT on raw telethon User objects — those use .id).
        assert 'hasattr(filtered_users[0], "user_id")' in src or \
               "hasattr(filtered_users[0], 'user_id')" in src, (
            "Expected fast-path branch checking hasattr(filtered_users[0], 'user_id')"
        )
        # And the slow path still calls _resolve_input_users
        assert "_resolve_input_users" in src, (
            "Slow-path branch must fall back to _resolve_input_users(c, filtered_users, task_id)"
        )


# ==========================================================================
# Grep-style guard — the OUTPUT builder must not contain 'ФИО'
# ==========================================================================
class TestNoFIOInOutputBuilder:
    def test_build_message_body_has_no_fio(self):
        """The RETURN statement / code path of _build_message must not
        interpolate 'ФИО'. Docstrings that describe the OLD format for
        historical context are OK, so we strip the docstring before checking."""
        src = inspect.getsource(server._build_message)
        # Strip triple-quoted docstring
        stripped = re.sub(r'""".*?"""', "", src, count=1, flags=re.DOTALL)
        assert "ФИО" not in stripped, (
            f"_build_message CODE (post-docstring) contains 'ФИО':\n{stripped}"
        )
        # Extra guard: the return line must not contain ФИО
        return_lines = [ln for ln in src.splitlines() if ln.strip().startswith("return")]
        for rl in return_lines:
            assert "ФИО" not in rl, f"return line contains 'ФИО': {rl!r}"

    def test_build_message_returns_only_name_and_dob_after_base(self):
        """Exhaustively: no matter the input, the appended segment must be
        exactly '<name> <dob>' (nothing more, nothing less)."""
        for name, dob in [
            ("A", "01.01.2000"),
            ("Иван Иванов", "31.12.1999"),
            ("САЯПИНА ЛЮДМИЛА ЮРЬЕВНА", "12.11.1963"),
        ]:
            out = server._build_message("BASE", {"name": name, "dob": dob})
            assert out == f"BASE\n\n{name} {dob}"


# ==========================================================================
# Import + polling regression
# ==========================================================================
class TestImportRegression:
    def test_bot_module_imports_cleanly(self):
        import importlib
        import bot as _bot
        importlib.reload(_bot)  # reload should not raise
        assert _bot is not None

    def test_build_dispatcher_still_ok(self):
        from aiogram import Dispatcher
        dp = bot.build_dispatcher()
        assert isinstance(dp, Dispatcher)
