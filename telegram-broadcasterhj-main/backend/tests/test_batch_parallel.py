"""Iteration-11 tests: across-group parallelism via `_create_groups_batch`.

These tests verify:
  1. BATCH_CONCURRENCY constant is exported from server and reads from env.
  2. `_create_groups_batch` coroutine exists with the expected signature.
  3. The coroutine source uses asyncio.Semaphore + asyncio.gather + _process_group_fast.
  4. bot._run_pipeline replaced the sequential per-group loop with a single
     _create_groups_batch(...) call and writes `completed_indices` in the checkpoint.
  5. End-to-end concurrency proof: 20 groups with 100ms-per-RPC each complete
     in <2.0s wall-time (vs ~2.4s sequential baseline).
  6. `already_done` skip semantics: indices in `already_done` are never scheduled.
  7. Error handling: sibling tasks finish and (completed, errors_by_idx) is returned.
"""
import asyncio
import inspect
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402
import bot as bot_mod  # noqa: E402


# =============================================================================
# 1. BATCH_CONCURRENCY constant
# =============================================================================
class TestBatchConcurrencyConstant:
    def test_constant_exists(self):
        assert hasattr(server, "BATCH_CONCURRENCY"), (
            "server module must export BATCH_CONCURRENCY constant"
        )

    def test_constant_reads_from_env(self):
        expected = int(os.environ.get("BATCH_CONCURRENCY", "5"))
        assert server.BATCH_CONCURRENCY == expected, (
            f"expected BATCH_CONCURRENCY={expected} from env, got {server.BATCH_CONCURRENCY}"
        )

    def test_default_is_5(self):
        # If no env override, must default to 5
        if "BATCH_CONCURRENCY" not in os.environ:
            assert server.BATCH_CONCURRENCY == 5

    def test_bot_imports_batch_concurrency(self):
        assert hasattr(bot_mod, "BATCH_CONCURRENCY"), (
            "bot.py must import BATCH_CONCURRENCY from server"
        )
        assert bot_mod.BATCH_CONCURRENCY == server.BATCH_CONCURRENCY


# =============================================================================
# 2. _create_groups_batch coroutine existence + signature
# =============================================================================
class TestCreateGroupsBatchSignature:
    def test_coroutine_exists(self):
        assert hasattr(server, "_create_groups_batch")
        assert inspect.iscoroutinefunction(server._create_groups_batch)

    def test_signature_has_expected_params(self):
        sig = inspect.signature(server._create_groups_batch)
        names = list(sig.parameters.keys())
        # Required positional-ish params
        for required in ["c", "params", "invite_peers", "people",
                         "uploaded_photo", "task_id", "start_idx",
                         "already_done"]:
            assert required in names, f"missing param '{required}' in {names}"
        # Optional keyword callbacks + concurrency
        for opt in ["on_start", "on_done", "concurrency"]:
            assert opt in names, f"missing kw param '{opt}' in {names}"

    def test_bot_imports_create_groups_batch(self):
        assert hasattr(bot_mod, "_create_groups_batch"), (
            "bot.py must import _create_groups_batch from server"
        )


# =============================================================================
# 3. Source-level guarantees on _create_groups_batch
# =============================================================================
class TestCreateGroupsBatchSource:
    def test_uses_semaphore(self):
        src = inspect.getsource(server._create_groups_batch)
        assert "asyncio.Semaphore" in src, (
            "_create_groups_batch must use asyncio.Semaphore for bounded concurrency"
        )

    def test_uses_gather(self):
        src = inspect.getsource(server._create_groups_batch)
        assert "asyncio.gather" in src, (
            "_create_groups_batch must use asyncio.gather to fan out group tasks"
        )

    def test_calls_process_group_fast(self):
        src = inspect.getsource(server._create_groups_batch)
        assert "_process_group_fast" in src, (
            "_create_groups_batch must delegate per-group work to _process_group_fast"
        )


# =============================================================================
# 4. bot._run_pipeline source guarantees (no sequential loop, has batch call)
# =============================================================================
class TestRunPipelineNoSequentialLoop:
    def test_no_sequential_for_loop_over_groups(self):
        src = inspect.getsource(bot_mod._run_pipeline)
        assert "for i in range(start_idx, params.group_count)" not in src, (
            "bot._run_pipeline must NOT contain the legacy sequential per-group loop"
        )

    def test_calls_create_groups_batch(self):
        src = inspect.getsource(bot_mod._run_pipeline)
        assert "_create_groups_batch(" in src, (
            "bot._run_pipeline must call _create_groups_batch(...) exactly once"
        )
        # Should be called exactly once
        assert src.count("_create_groups_batch(") == 1

    def test_writes_completed_indices_in_checkpoint(self):
        src = inspect.getsource(bot_mod._run_pipeline)
        assert "completed_indices=" in src, (
            "_run_pipeline must save `completed_indices=` in the checkpoint "
            "so resume works with out-of-order completion."
        )

    def test_reads_completed_indices_from_prev_checkpoint(self):
        src = inspect.getsource(bot_mod._run_pipeline)
        # Must call get_checkpoint AND reference completed_indices from it
        assert "get_checkpoint(" in src, "_run_pipeline must call get_checkpoint()"
        assert "completed_indices" in src, (
            "_run_pipeline must read prior completed_indices from get_checkpoint"
        )


# =============================================================================
# 5. End-to-end concurrency proof: 20 groups × 100ms RPCs → total < 2.0s
# =============================================================================
class TestConcurrencyProof:
    def test_20_groups_completes_under_2_seconds(self, monkeypatch):
        monkeypatch.setattr(server, "BATCH_CONCURRENCY", 5)

        params = SimpleNamespace(
            group_count=20,
            group_name_template="G{i}",
            message_text="hi",
            username_base="grp",
        )
        people = [SimpleNamespace(name=f"P{i}", dob="01.01.1990") for i in range(20)]

        call_indices = []

        async def fake_process_group_fast(c, idx, params, invite_peers, people,
                                          uploaded_photo, task_id):
            call_indices.append(idx)
            await asyncio.sleep(0.1)

        monkeypatch.setattr(server, "_process_group_fast", fake_process_group_fast)

        c = MagicMock()

        async def run():
            started = time.perf_counter()
            completed, errors = await server._create_groups_batch(
                c, params, invite_peers=[], people=people,
                uploaded_photo=None, task_id="t1",
                start_idx=0, already_done=[],
                concurrency=5,
            )
            elapsed = time.perf_counter() - started
            return completed, errors, elapsed

        completed, errors, elapsed = asyncio.run(run())

        assert elapsed < 2.0, (
            f"20 groups × 100ms with concurrency=5 must finish in <2.0s; "
            f"got {elapsed:.2f}s (sequential baseline is 2.0s+)"
        )
        # Math check: 20 groups / 5 concurrent = 4 waves × 100ms = 400ms minimum
        assert elapsed >= 0.35, (
            f"With bounded concurrency=5 for 20 tasks × 100ms each, "
            f"elapsed must be >= 0.35s (4 waves). Got {elapsed:.2f}s"
        )
        assert sorted(completed) == list(range(1, 21))
        assert errors == {}
        assert sorted(call_indices) == list(range(1, 21))


# =============================================================================
# 6. `already_done` skip semantics
# =============================================================================
class TestAlreadyDoneSkip:
    def test_skips_already_done_indices(self, monkeypatch):
        params = SimpleNamespace(
            group_count=10,
            group_name_template="G{i}",
            message_text="hi",
            username_base="grp",
        )
        people = [SimpleNamespace(name=f"P{i}", dob="01.01.1990") for i in range(10)]

        called_indices = []

        async def fake_process_group_fast(c, idx, params, invite_peers, people,
                                          uploaded_photo, task_id):
            called_indices.append(idx)

        monkeypatch.setattr(server, "_process_group_fast", fake_process_group_fast)

        c = MagicMock()

        async def run():
            return await server._create_groups_batch(
                c, params, invite_peers=[], people=people,
                uploaded_photo=None, task_id="t1",
                start_idx=0, already_done=[1, 3, 5, 7, 9],
                concurrency=5,
            )

        completed, errors = asyncio.run(run())

        # Exactly 5 tasks scheduled (indices 2,4,6,8,10)
        assert len(called_indices) == 5, (
            f"expected exactly 5 tasks scheduled, got {len(called_indices)}: {called_indices}"
        )
        # None of already_done invoked
        for skip in [1, 3, 5, 7, 9]:
            assert skip not in called_indices, (
                f"idx {skip} was in already_done but was still scheduled"
            )
        # Only expected fresh indices
        assert sorted(called_indices) == [2, 4, 6, 8, 10]
        assert sorted(completed) == [2, 4, 6, 8, 10]
        assert errors == {}


# =============================================================================
# 7. Error handling: one raising task does NOT cancel siblings
# =============================================================================
class TestErrorHandling:
    def test_one_failing_task_does_not_cancel_siblings(self, monkeypatch):
        params = SimpleNamespace(
            group_count=3,
            group_name_template="G{i}",
            message_text="hi",
            username_base="grp",
        )
        people = [SimpleNamespace(name=f"P{i}", dob="01.01.1990") for i in range(3)]

        async def fake_process_group_fast(c, idx, params, invite_peers, people,
                                          uploaded_photo, task_id):
            await asyncio.sleep(0.01)
            if idx == 2:
                raise RuntimeError("boom")

        monkeypatch.setattr(server, "_process_group_fast", fake_process_group_fast)

        c = MagicMock()

        async def run():
            return await server._create_groups_batch(
                c, params, invite_peers=[], people=people,
                uploaded_photo=None, task_id="t1",
                start_idx=0, already_done=[],
                concurrency=5,
            )

        completed, errors = asyncio.run(run())

        assert sorted(completed) == [1, 3], (
            f"expected sibling tasks 1,3 to succeed; got completed={completed}"
        )
        assert 2 in errors
        assert isinstance(errors[2], RuntimeError)
        assert str(errors[2]) == "boom"

    def test_progress_callbacks_fire(self, monkeypatch):
        params = SimpleNamespace(
            group_count=3,
            group_name_template="G{i}",
            message_text="hi",
            username_base="grp",
        )
        people = [SimpleNamespace(name=f"P{i}", dob="01.01.1990") for i in range(3)]

        async def fake_process_group_fast(c, idx, params, invite_peers, people,
                                          uploaded_photo, task_id):
            await asyncio.sleep(0.005)

        monkeypatch.setattr(server, "_process_group_fast", fake_process_group_fast)

        started_calls = []
        done_calls = []

        async def on_start(idx):
            started_calls.append(idx)

        async def on_done(idx, err):
            done_calls.append((idx, err))

        c = MagicMock()

        async def run():
            return await server._create_groups_batch(
                c, params, invite_peers=[], people=people,
                uploaded_photo=None, task_id="t1",
                start_idx=0, already_done=[],
                on_start=on_start, on_done=on_done,
                concurrency=5,
            )

        completed, errors = asyncio.run(run())
        assert sorted(started_calls) == [1, 2, 3]
        assert sorted([i for i, _ in done_calls]) == [1, 2, 3]
        assert all(err is None for _, err in done_calls)


# =============================================================================
# 8. Regression: legacy pieces unchanged
# =============================================================================
class TestRegression:
    def test_group_interval_sec_still_0_3(self):
        assert server.GROUP_INTERVAL_SEC == 0.3

    def test_process_group_fast_unchanged_signature(self):
        sig = inspect.signature(server._process_group_fast)
        names = list(sig.parameters.keys())
        assert names == ["c", "idx", "params", "invite_peers", "people",
                         "uploaded_photo", "task_id"], (
            f"unexpected _process_group_fast signature: {names}"
        )

    def test_upload_avatar_once_still_exists(self):
        assert hasattr(server, "_upload_avatar_once")
        assert inspect.iscoroutinefunction(server._upload_avatar_once)

    def test_apply_avatar_cached_still_exists(self):
        assert hasattr(server, "_apply_avatar_cached")
        assert inspect.iscoroutinefunction(server._apply_avatar_cached)

    def test_build_message_no_fio_prefix(self):
        # sanity: iteration_9 rule still holds
        person = {"name": "Иванов Иван", "dob": "01.01.1990"}
        out = server._build_message("Base", person)
        assert "ФИО" not in out
