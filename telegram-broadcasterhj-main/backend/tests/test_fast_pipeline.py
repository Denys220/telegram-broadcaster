"""Tests for the Jan-2026 fast-pipeline speed optimization (iteration 10).

Verifies:
  - new coroutines exist: _assign_public_username_fast, _upload_avatar_once,
    _apply_avatar_cached, _process_group_fast
  - _assign_public_username_fast skips CheckUsernameRequest and handles
    UsernameOccupied/UsernameInvalid
  - _process_group_fast uses asyncio.gather with all five parallel helpers,
    with CreateChannelRequest called BEFORE the gather
  - _create_supergroup no longer awaits _set_history_visible internally
  - bot._run_pipeline uploads avatar once, calls _process_group_fast, and
    the inter-group sleep is asyncio.sleep(0) (yield only)
  - _upload_avatar_once returns None for None / non-existent path
  - _apply_avatar_cached with photo=None is a no-op
  - end-to-end concurrency: all 5 helpers fire in parallel (wall-time proof)
  - legacy sequential helpers (_apply_avatar, _assign_public_username)
    are still present for backwards compat
"""
from __future__ import annotations

import asyncio
import inspect
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, "/app/backend")

import server  # noqa: E402
import bot  # noqa: E402


# ============================================================================
# 1. New fast-path coroutines exist
# ============================================================================
class TestFastHelpersExist:
    def test_all_four_new_coroutines(self):
        for name in [
            "_assign_public_username_fast",
            "_upload_avatar_once",
            "_apply_avatar_cached",
            "_process_group_fast",
        ]:
            assert hasattr(server, name), f"server.{name} missing"
            assert inspect.iscoroutinefunction(getattr(server, name)), (
                f"server.{name} must be a coroutine function"
            )

    def test_legacy_sequential_helpers_still_present(self):
        """Old sequential helpers must still exist (backwards compat / tests)."""
        for name in ["_apply_avatar", "_assign_public_username",
                     "_process_group", "_send_group_message",
                     "_create_supergroup", "_set_history_visible",
                     "_invite_filtered_users"]:
            assert hasattr(server, name), f"legacy helper server.{name} missing"


# ============================================================================
# 2. _assign_public_username_fast source-level guarantees
# ============================================================================
class TestAssignPublicUsernameFastSource:
    def test_no_check_username_request(self):
        src = inspect.getsource(server._assign_public_username_fast)
        # Strip triple-quoted docstring (which explains WHY there's no
        # CheckUsernameRequest — the mention there is intentional documentation).
        import re as _re
        code_only = _re.sub(r'""".*?"""', "", src, count=1, flags=_re.DOTALL)
        assert "CheckUsernameRequest" not in code_only, (
            "Fast path must NOT call CheckUsernameRequest (that's the whole point — 1 fewer RPC)"
        )

    def test_calls_update_username_request(self):
        src = inspect.getsource(server._assign_public_username_fast)
        assert "UpdateUsernameRequest" in src, (
            "Fast path must call UpdateUsernameRequest directly"
        )

    def test_handles_both_username_errors(self):
        src = inspect.getsource(server._assign_public_username_fast)
        assert "UsernameOccupiedError" in src, "must handle UsernameOccupiedError"
        assert "UsernameInvalidError" in src, "must handle UsernameInvalidError"


# ============================================================================
# 3. _process_group_fast source-level guarantees
# ============================================================================
class TestProcessGroupFastSource:
    def test_uses_asyncio_gather(self):
        src = inspect.getsource(server._process_group_fast)
        assert "asyncio.gather" in src, "must use asyncio.gather for concurrency"

    def test_all_five_parallel_helpers_present(self):
        src = inspect.getsource(server._process_group_fast)
        for helper in [
            "_set_history_visible",
            "_invite_filtered_users",
            "_assign_public_username_fast",
            "_apply_avatar_cached",
            "_send_group_message",
        ]:
            assert helper in src, f"helper {helper} missing from _process_group_fast"

    def test_create_supergroup_called_before_gather(self):
        """CreateChannelRequest (via _create_supergroup) must happen BEFORE gather."""
        src = inspect.getsource(server._process_group_fast)
        create_pos = src.find("_create_supergroup")
        gather_pos = src.find("asyncio.gather")
        assert create_pos != -1, "_create_supergroup not called in _process_group_fast"
        assert gather_pos != -1, "asyncio.gather not called in _process_group_fast"
        assert create_pos < gather_pos, (
            "_create_supergroup must be called BEFORE asyncio.gather "
            "(only its result — input_channel — can drive the parallel batch)"
        )


# ============================================================================
# 4. _create_supergroup source guarantee — history toggle moved OUT
# ============================================================================
class TestCreateSupergroupSource:
    def test_no_longer_calls_set_history_visible(self):
        src = inspect.getsource(server._create_supergroup)
        assert "_set_history_visible" not in src, (
            "_create_supergroup must NOT call _set_history_visible anymore "
            "(moved to the parallel batch in _process_group_fast)"
        )
        assert "TogglePreHistoryHidden" not in src, (
            "The Toggle call must also be gone (it's now inside _set_history_visible "
            "which is fired concurrently)"
        )


# ============================================================================
# 5. bot._run_pipeline source guarantees
# ============================================================================
class TestBotRunPipelineSource:
    def test_calls_create_groups_batch(self):
        """Iteration 11: bot._run_pipeline no longer loops sequentially per group.
        It delegates to `_create_groups_batch` which spawns all groups in parallel
        under a Semaphore. _process_group_fast is invoked INSIDE that batch."""
        src = inspect.getsource(bot._run_pipeline)
        assert "_create_groups_batch" in src, (
            "bot._run_pipeline must call _create_groups_batch"
        )
        # And the old sequential per-group loop must be gone
        assert "for i in range(start_idx, params.group_count)" not in src, (
            "bot._run_pipeline must NOT contain the old sequential per-group loop"
        )

    def test_uploads_avatar_once_before_batch(self):
        """_upload_avatar_once must still be called BEFORE the batch call
        (so the uploaded photo is reused across all groups)."""
        src = inspect.getsource(bot._run_pipeline)
        upload_pos = src.find("_upload_avatar_once")
        batch_pos = src.find("_create_groups_batch")
        assert upload_pos != -1, "bot._run_pipeline must call _upload_avatar_once"
        assert batch_pos != -1, "bot._run_pipeline must call _create_groups_batch"
        assert upload_pos < batch_pos, (
            "_upload_avatar_once must be called BEFORE _create_groups_batch "
            "(single upload, reused across every parallel group)"
        )

    def test_no_inter_group_delay(self):
        src = inspect.getsource(bot._run_pipeline)
        assert "asyncio.sleep(0.3)" not in src, "0.3s inter-group sleep should be removed"
        assert "asyncio.sleep(1.2)" not in src, "1.2s sleep should also be gone"

    def test_imports_all_new_helpers(self):
        """bot module must have the new helpers re-exported at module level."""
        for name in ["_process_group_fast", "_upload_avatar_once",
                     "_apply_avatar_cached", "_assign_public_username_fast"]:
            assert hasattr(bot, name), f"bot.py does not import server.{name}"


# ============================================================================
# 6. _upload_avatar_once behavior with None / non-existent path
# ============================================================================
class TestUploadAvatarOnce:
    def test_none_path_returns_none(self):
        c = MagicMock()  # should not be touched
        c.upload_file = AsyncMock()
        result = asyncio.run(server._upload_avatar_once(c, None, "tid"))
        assert result is None
        c.upload_file.assert_not_called()

    def test_nonexistent_path_returns_none(self):
        c = MagicMock()
        c.upload_file = AsyncMock()
        result = asyncio.run(server._upload_avatar_once(
            c, Path("/tmp/definitely_does_not_exist_xyz_9876.jpg"), "tid",
        ))
        assert result is None
        c.upload_file.assert_not_called()


# ============================================================================
# 7. _apply_avatar_cached with photo=None is a no-op
# ============================================================================
class TestApplyAvatarCached:
    def test_photo_none_is_noop(self):
        c = AsyncMock()  # calling c(...) would return a coroutine — but should NOT happen
        input_channel = MagicMock()
        asyncio.run(server._apply_avatar_cached(c, input_channel, None, "tid"))
        # c must not be called
        assert c.call_count == 0, f"c() should not have been called, was called {c.call_count}x"

    def test_photo_present_calls_edit_photo(self):
        c = AsyncMock()
        input_channel = MagicMock()
        photo = MagicMock()  # pretend to be InputChatUploadedPhoto
        asyncio.run(server._apply_avatar_cached(c, input_channel, photo, "tid"))
        assert c.call_count == 1


# ============================================================================
# 8. End-to-end concurrency proof for _process_group_fast
# ============================================================================
class TestProcessGroupFastConcurrency:
    def test_all_five_helpers_called_and_run_concurrently(self, monkeypatch):
        """Fake client where each RPC records itself. All 5 parallel helpers
        should be reached and the total time should be << 5 * sleep_per_call
        (proving they run concurrently)."""
        calls: list[str] = []

        # Sleep tag per RPC — simulate 20ms latency each
        async def fake_rpc(name: str):
            await asyncio.sleep(0.02)
            calls.append(name)
            return SimpleNamespace(chats=[SimpleNamespace(id=1, access_hash=0)])

        # Build a fake client where calling c(request) dispatches by class name.
        async def fake_client_call(request):
            cls = type(request).__name__
            return await fake_rpc(cls)

        c = MagicMock()
        # Make c callable and awaitable
        c.side_effect = lambda req: fake_client_call(req)

        async def fake_send_message(peer, text):
            await asyncio.sleep(0.02)
            calls.append("send_message")

        c.send_message = AsyncMock(side_effect=fake_send_message)

        # Build a minimal ExecuteIn
        params = server.ExecuteIn(
            phone="+380111111111",
            group_count=1,
            group_name_template="Test Group",
            username_template="testgrp_{n}",
            message_text="hello",
            people_list="A | 01.01.2000",
            avatar_b64=None,
        )

        # Fake pre-resolved invite peers (fast-path branch — has .user_id attr)
        invite_peer = MagicMock()
        invite_peer.user_id = 999
        invite_peers = [invite_peer]

        people = [{"name": "A", "dob": "01.01.2000"}]

        # Fake pre-uploaded photo
        uploaded_photo = MagicMock()

        # Suppress the internal _append_log's task_id lookup — tasks dict may not
        # have this id. Patch it to a no-op.
        monkeypatch.setattr(server, "_append_log", lambda *a, **k: None)

        # Patch _retry to just await the callable's return (avoid its own retry logic slowing us)
        async def bypass_retry(fn):
            return await fn()
        monkeypatch.setattr(server, "_retry", bypass_retry)

        async def run():
            start = time.perf_counter()
            await server._process_group_fast(
                c, 1, params, invite_peers, people, uploaded_photo, "tid",
            )
            return time.perf_counter() - start

        elapsed = asyncio.run(run())

        # All five parallel RPCs (plus the sequential Create) should have fired
        expected_rpc_names = {
            "CreateChannelRequest",
            "TogglePreHistoryHiddenRequest",
            "InviteToChannelRequest",
            "UpdateUsernameRequest",
            "EditPhotoRequest",
            "send_message",
        }
        actual = set(calls)
        missing = expected_rpc_names - actual
        assert not missing, f"missing RPC calls: {missing}; actual: {actual}"

        # If they ran sequentially at 20ms each => 6*20ms = 120ms.
        # Running in parallel: 1 seq (Create, 20ms) + 1 parallel (max ~20ms) = ~40ms.
        # Give a generous cap of 100ms (well below sequential 120ms).
        assert elapsed < 0.1, (
            f"Fast path took {elapsed*1000:.1f}ms, expected << 120ms (sequential baseline). "
            f"Concurrency may be broken."
        )


# ============================================================================
# 9. Regression: _build_message + GROUP_INTERVAL_SEC + history_visible parallel
# ============================================================================
class TestRegression:
    def test_build_message_no_fio(self):
        out = server._build_message(
            "base", {"name": "ЮРГАЕВ ЕГОР ЕГОРОВИЧ", "dob": "06.09.1974"}
        )
        assert out == "base\n\nЮРГАЕВ ЕГОР ЕГОРОВИЧ 06.09.1974"
        assert "ФИО" not in out

    def test_group_interval_still_0_3(self):
        assert server.GROUP_INTERVAL_SEC == 0.3

    def test_history_visible_still_set_but_in_parallel(self):
        """_set_history_visible must still exist and still call TogglePreHistoryHidden;
        the difference is now it's inside the parallel gather."""
        src = inspect.getsource(server._set_history_visible)
        assert "TogglePreHistoryHiddenRequest" in src
        # And it should be referenced from _process_group_fast (parallel batch)
        fast_src = inspect.getsource(server._process_group_fast)
        assert "_set_history_visible" in fast_src
