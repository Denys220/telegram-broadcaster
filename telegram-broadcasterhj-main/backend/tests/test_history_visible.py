"""Tests for the new "Chat history for new members: Visible" wiring.

Verifies that:
  (a) `_set_history_visible` exists and references
      `TogglePreHistoryHiddenRequest`.
  (b) `_create_supergroup` invokes `_set_history_visible` AFTER
      `CreateChannelRequest` (position of the substring 'CreateChannelRequest'
      must precede the substring '_set_history_visible').
  (c) `enabled=False` appears inside `_set_history_visible` (Telegram's
      field is inverted — enabled=False === history VISIBLE).
  (d) When called with a mocked client, `_set_history_visible` actually
      invokes the client with a `TogglePreHistoryHiddenRequest` whose
      `enabled` attribute is False.
"""
import sys
import inspect
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, "/app/backend")

import server  # noqa: E402
from telethon.tl import functions, types  # noqa: E402


def test_set_history_visible_exists_and_uses_toggle_request():
    assert hasattr(server, "_set_history_visible"), (
        "server._set_history_visible must exist"
    )
    src = inspect.getsource(server._set_history_visible)
    assert "TogglePreHistoryHiddenRequest" in src, (
        "_set_history_visible must call channels.TogglePreHistoryHiddenRequest"
    )


def test_set_history_visible_uses_enabled_false():
    src = inspect.getsource(server._set_history_visible)
    # enabled=False → Telegram's inverted flag → history VISIBLE to new members
    assert "enabled=False" in src.replace(" ", ""), (
        "_set_history_visible must call the toggle with enabled=False so that "
        "history is VISIBLE to new members (Telegram inverts this flag)."
    )


def test_process_group_fast_calls_set_history_visible_after_create():
    """As of iteration 10, `_set_history_visible` moved OUT of
    `_create_supergroup` and into the parallel batch inside
    `_process_group_fast`. Verify it's still invoked, still AFTER the
    channel is created, but now in the parallel gather.
    """
    create_src = inspect.getsource(server._create_supergroup)
    # New: _create_supergroup must NOT invoke _set_history_visible anymore
    assert "_set_history_visible" not in create_src, (
        "_create_supergroup should no longer call _set_history_visible "
        "(moved to the parallel batch in _process_group_fast)."
    )

    fast_src = inspect.getsource(server._process_group_fast)
    assert "_set_history_visible" in fast_src, (
        "_process_group_fast must invoke _set_history_visible"
    )
    assert "_create_supergroup" in fast_src, (
        "_process_group_fast must invoke _create_supergroup"
    )
    assert "asyncio.gather" in fast_src, (
        "_process_group_fast must use asyncio.gather for the parallel step"
    )
    create_pos = fast_src.index("_create_supergroup")
    gather_pos = fast_src.index("asyncio.gather")
    toggle_pos = fast_src.index("_set_history_visible")
    # create must run before gather; toggle must be inside gather (after gather_pos)
    assert create_pos < gather_pos < toggle_pos, (
        "In _process_group_fast the order must be: _create_supergroup -> asyncio.gather(_set_history_visible, ...)"
    )


def test_set_history_visible_invokes_client_with_enabled_false():
    """Mock the Telethon client and confirm the helper builds a
    TogglePreHistoryHiddenRequest with enabled=False and awaits the client."""
    async_call = AsyncMock(return_value=MagicMock())

    # Telethon clients are called like functions: `await c(request)`.
    # Wrap the AsyncMock so `client(request)` returns the coroutine.
    class FakeClient:
        def __call__(self, request):
            return async_call(request)

    client = FakeClient()

    # Patch module-level _retry so it just awaits the passed lambda once.
    original_retry = server._retry

    async def fake_retry(fn, *a, **kw):
        return await fn()

    server._retry = fake_retry
    original_log = server._append_log
    server._append_log = lambda *a, **kw: None

    try:
        input_channel = types.InputChannel(channel_id=12345, access_hash=999)
        asyncio.run(
            server._set_history_visible(client, input_channel, task_id="t_test")
        )

        assert async_call.await_count == 1, (
            f"Expected exactly 1 client invocation, got {async_call.await_count}"
        )
        (called_request,), _ = async_call.call_args
        assert isinstance(
            called_request, functions.channels.TogglePreHistoryHiddenRequest
        ), (
            "Client must be invoked with a "
            "channels.TogglePreHistoryHiddenRequest instance, "
            f"got {type(called_request).__name__}"
        )
        assert called_request.enabled is False, (
            f"TogglePreHistoryHiddenRequest.enabled must be False "
            f"(got {called_request.enabled!r}) so history stays VISIBLE"
        )
    finally:
        server._retry = original_retry
        server._append_log = original_log
