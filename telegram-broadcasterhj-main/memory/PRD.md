# Telegram Automation Console — PRD

## Original Problem Statement
Automate a Telegram user account: connect via phone + code, bulk-create groups with a shared avatar, add the user's contacts (whose Telegram first_name or username is exactly "!" or "?"), and send a personalized message per group combining a base text with a person's Full Name and Date of Birth. Phone numbers in the people list must be discarded and never stored / displayed / sent. Added requirement: each new group must be made public with a public username; if a username is taken, auto-generate an alternative and continue.

## User Choices
- MTProto/Telethon web dashboard (not a bot)
- User pastes their own api_id / api_hash into the UI
- Group type: Supergroups (mandatory for public usernames)
- Contact filter: first_name equals "!" or "?" OR username equals "!" or "?"
- Deployment: web dashboard hosted here

## Architecture
- **Backend**: FastAPI + Telethon 1.44.0 + MongoDB (motor). One TelegramClient per phone, kept in memory, session file persisted to /app/backend/sessions/. Per-phone asyncio.Lock serializes multi-step operations. Background asyncio task drives the execute flow; live logs streamed via polling.
- **Frontend**: React + Tailwind. Terminal-inspired dark ops console (Azeret Mono + Chivo). Single-page, four numbered steps + right-side status/log panel. All controls have `data-testid`.
- **Storage**: Mongo `credentials` collection stores api_id/api_hash per phone. Telethon SQLite session files at /app/backend/sessions/<phone>.session.

## What's Been Implemented (2026-07-20)
- Credentials save endpoint + status polling
- Phone/code/2FA login flow (SessionPasswordNeededError handled)
- Logout endpoint (removes session file + in-memory client)
- Contact filter endpoint (first_name/username == "!" or "?")
- Execute pipeline (async background task):
  1. Parse people list; strip phone column
  2. Filter user's contacts by "!" / "?" rule
  3. For each group index n:
     a. `channels.CreateChannelRequest(megagroup=True)` → supergroup
     b. `channels.InviteToChannelRequest` invites filtered contacts
     c. `account.CheckUsernameRequest` → `channels.UpdateUsernameRequest`; on conflict, generate `base_<rand>` and retry up to ~15 tries
     d. Upload avatar → `channels.EditPhotoRequest`
     e. Send single personalized message: base text + Full Name + DOB (never the phone)
  6. FloodWait retry, `asyncio.sleep(1.2)` between groups
- Task log endpoint (`/api/telegram/task/{id}`)
- Front-end phone stripping (display-only defense in depth)

## Testing
- Backend: 8/8 pytest tests pass (iteration_1.json)
- Frontend: 11/11 UI assertions pass after DOB-strip fix

## Known Limitations
- Send-code path relies on Telethon network reachability from the container
- Regular groups can't have public usernames — we always create supergroups
- If <group_count records provided, later groups still get created but the message is sent without personal data
- CORS is wildcard (fine for demo, not for production)

## Backlog / Next
- P1: Persist task history in Mongo for review after page refresh
- P1: Rate-limit / batch invite users when count is large (Telegram limits ~200 members/day for new accounts)
- P2: WebSocket log streaming instead of polling
- P2: Encrypt api_hash at rest
- P2: Multi-account switcher (currently key is phone)

## Enhancement Idea
Add a "Dry Run" mode that prints exactly which contacts would be invited and which usernames would be attempted, without touching Telegram — great for verifying the plan before burning any FloodWait quota.

## Update (2026-07-20, later)
- Full UI translated to Russian (headings, labels, buttons, log messages, placeholders, HTML title, lang="ru").
- User-provided tiger family photo added as the page background (`/app/frontend/src/assets/tigers.jpg`, bundled via webpack). Overlay `linear-gradient(rgba(5,5,5,0.35), rgba(5,5,5,0.55))` keeps text readable; console panels use semi-transparent (55% opacity) surfaces with `backdrop-filter: blur(10px)` so the tigers show through the gaps and around the console.
- Fixed a subtle bug where `#root` had a solid dark background that was hiding the body image.

## Update (2026-07-21) — Multi-account + Pink redesign
- **Multi-account persistence**: connect once, add more accounts later; all sessions kept on disk under `/app/backend/sessions/`. Two new endpoints: `GET /api/telegram/accounts` (list with live authorized status) and `DELETE /api/telegram/accounts?phone=…` (removes creds + session file). Frontend now shows account chips at Step 1; clicking a chip sets the active phone used by /execute — no re-login needed.
- **Pink / soft / relaxing UI**: complete restyle with a blush palette (--primary #E85A8A rose, warm --fg #2A1D22), Fraunces display serif + DM Sans body + DM Mono for technical labels, generously rounded cards (24px), pill buttons, dashed dividers. Tigers background retained but tinted with a pink linear-gradient (rgba(255,241,243,0.86) → rgba(255,224,231,0.78)).
- Brand renamed to "Мягкое облако / TG · автоматизация групп".
- Testing (iteration_3): 23/23 backend PASSED (5 new tests for accounts endpoints), 100% of requested frontend flows verified.

### Known non-blocking items (carry-over)
- FastAPI on_event startup/shutdown deprecated → migrate to lifespan
- CORS allow_credentials=True with '*' origins invalid combo
- api_hash stored in Mongo plaintext (encrypt before production)
- /accounts endpoint spawns Telethon connect on every poll — cache with short TTL if scaling

## Update (2026-07-21) — Code quality refactor pass
- **Backend refactor (behavior-preserving)**:
  - Replaced `random` with `secrets` in `_random_suffix` (cryptographic randomness for username retries).
  - Extracted 11 pure helpers from the monolithic `_execute_flow` (was 142 lines / complexity 30 → now ~30-line coordinator + `_process_group` + per-step helpers: `_create_supergroup`, `_invite_filtered_users`, `_assign_public_username`, `_apply_avatar`, `_send_group_message`, `_build_message`, `_group_title`, `_username_base_for`, `_normalize_username_base`, `_load_filtered_contacts`).
  - Split `_get_client` into `_get_existing_client` + `_load_credentials` (each single-purpose).
  - Split `_parse_people` into `_split_person_line` + main loop.
  - `/api/telegram/status` delegates to a new `_describe_me` helper (also fixes the linter's false-positive about `c` possibly undefined).
  - Added tunable module constants: `GROUP_INTERVAL_SEC`, `FLOOD_WAIT_CAP_SEC`, `RETRY_ATTEMPTS`, `USERNAME_MAX_TRIES`, `USERNAME_SUFFIX_LEN`.
- **Frontend refactor**: App.js broken into `components/{Step,LogView,AccountChip,AddAccountForm,StatusPanel}.jsx`, `lib/format.js` (`stripPhones`, `accountInitials`, `accountDisplayName`, `accountDisplayHint`, `logLevelClass`, `logKey`) and `constants.js` (`ACCOUNTS_POLL_MS=6000`, `TASK_POLL_MS=1200`, avatar/icon sizes). Empty catch blocks now use `reportError()` → console.error + local log; craco.config.js `console.warn` removed; list `key`s use content-based strings; nested log-level ternary replaced by `logLevelClass()`.
- **Testing (iteration_4)**: 49/49 pytest tests PASSED (22 new unit tests for pure helpers in `test_helpers.py`). Frontend regression clean; zero console errors/warnings on load.

## Update (2026-07-21) — Telegram bot interface + spec changes
- **New primary interface: Telegram bot** (aiogram 3.30.0) running against @Botemanormbot (token in backend/.env). Web dashboard retained but no longer primary.
- **Bot commands**: /start, /help, /accounts, /connect (phone → code → optional 2FA; instructs user to insert spaces between code digits so Telegram doesn't auto-revoke), /count, /name, /username, /message, /people, /avatar, /preview, /reset, /run. Under the hood the bot reuses the existing Telethon engine (`_process_group`, `_load_filtered_contacts`, etc.).
- **New people-list format supported**: `ФИО: САЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963 79161234567 / +79161234567` — extracts ФИО and DOB only, discards all phone digits. Backward-compat with `|`, `,`, `\t`, and 2+ spaces preserved.
- **Message format changed**: appended block is now a single line `ФИО: <NAME> <DOB>` (no more separate "Full Name:" / "Date of Birth:" labels).
- **Group titles no longer auto-numbered**: template used AS-IS for every group; use `{n}` explicitly if you want an index. Public usernames still differ (collision retry with random suffix works as before).
- **Env vars** added to backend/.env: `BOT_TOKEN`, `DEFAULT_API_ID=38933935`, `DEFAULT_API_HASH=63efa5d9b13cd75ab7052aa57e9be2d0` (so /connect only asks for the phone).
- **Testing (iteration_5)**: 72/72 pytest tests PASSED (21 new tests in `test_bot_and_spec.py`, updated tests in `test_helpers.py`). One regression found and fixed by the tester (`_parse_person_line` was leaving trailing `|`/`,` on the name — 1-char strip() extension fixed it).

### Known non-blocking (carry-over)
- FastAPI on_event → migrate to lifespan
- CORS allow_credentials + '*' — tighten origins for prod
- api_hash stored in plaintext in Mongo
- `_fetch_contacts` invite loop doesn't chunk at Telegram's 50-user cap
- Bot dispatcher is a large closure — could split into `bot/handlers/*.py`

## Update (2026-07-22) — Chat-history-visible fix
- Added `_set_history_visible(c, input_channel, task_id)` that calls `channels.TogglePreHistoryHiddenRequest(channel, enabled=False)` — makes prior chat history VISIBLE to new members (matches the operator's Telegram UI screenshots: "Chat history for new members" = Visible).
- `_create_supergroup` invokes it immediately after `CreateChannelRequest` so every new supergroup has history visible from the start.
- Bot @Botemanormbot verified live via `getMe` and fresh polling in logs.
- Tests: 76/76 pytest PASSED (4 new tests in `test_history_visible.py`).

## Update (2026-07-22) — Dashboard UX v2 + multi-user + checkpoint resume
- **New bot UX**: dashboard welcome message with reply-keyboard menu (Импортирование · Инвайтинг · Статистика · Аккаунт · Помощь). Inline sub-menus for each section. All command handlers rewritten around the new UX.
- **Multi-user + persistence**: per-user state (`user_state` collection: active_phone + config) and progress checkpoints (`task_checkpoints`) live in MongoDB. Daily stats in `daily_stats`. Two users can operate the bot in parallel — states are isolated by `user_id`.
- **Auto-remove previous account**: `_forget_account(phone)` wipes session file + credentials + in-memory client + login state atomically. Called automatically when a user connects a new phone.
- **Error → stop → resume**: `_run_pipeline` saves a checkpoint after every successful group (status=running, next_index=idx). On any exception → status=error + error message + stop. User's "Инвайтинг" menu now shows «Продолжить с точки остановки» / «Начать заново». Resume only works for the same active_phone.
- **Task-reference retention**: pipeline tasks stored in `_running_tasks` dict so Python's GC can't cancel them; double-start guard for the same (user_id, phone).
- **Testing (iteration_7)**: 96/96 pytest tests PASSED (20 new tests in `test_bot_ui_v2.py`, `test_bot_and_spec.py` updated for v2 command list).

### Known non-blocking (carry-over)
- `on_event` startup/shutdown deprecated → lifespan
- `server.py` 762 lines — consider extracting `tg_flow.py`
- No Mongo indexes yet on {user_id, phone} or {user_id, date} — add before scaling to 100+ users
- `_forget_account` swallows log_out errors (warn-level logging would help)

## Update (2026-07-22, evening) — Dashboard v3: labels aligned with original spec
- Kept the dashboard **layout** from the reference photo (welcome + statistics + reply keyboard) but the **button labels** now reflect the app's actual functions (per original spec):
  - Row 1: ⚙️ Настройки групп · 💬 Текст сообщения
  - Row 2: 👥 Список людей · 🖼 Аватар групп
  - Row 3: 👤 Аккаунт · 📊 Статистика
  - Row 4: 🚀 Создать группы · ❓ Помощь
- New inline sub-menus:
  - `groups_menu_kb()` → count / name / username / preview
  - `run_menu_kb(has_pending)` → resume + fresh (or fresh only)
- Removed obsolete v2 code paths (`show_invite_menu`, `invite_menu_kb`, `on_import`, `cb_invite`).
- Updated help text and error message to reference the new button names ("🚀 Создать группы" → "▶️ Продолжить").
- Testing (iteration_8): 100/100 pytest tests PASSED. Bot @Botemanormbot polling live.

## Update (2026-07-22, late) — Message format fix + ~4-5s/group speedup
- **Message format**: `_build_message` no longer prepends "ФИО: " — the appended line is now `<NAME> <DOB>`, matching the row format of the base text list per the operator's screenshot.
- **Speed**:
  - `GROUP_INTERVAL_SEC` reduced from 1.2s → 0.3s (both in server.py constant and bot's per-group sleep).
  - New `_resolve_input_users(c, users, task_id)` helper resolves InputPeers once; bot's `_run_pipeline` calls it BEFORE the group loop and passes the cached list into every `_invite_filtered_users` call. Eliminates N×`get_input_entity` round-trips per group.
  - `_invite_filtered_users` is now dual-mode: accepts raw User objects OR pre-resolved InputPeers (fast-path via `hasattr(u, 'user_id')`).
- Updated the `💬 Текст сообщения` hint text so the user-facing description matches the new format.
- **Testing (iteration_9)**: 118/118 pytest tests PASSED serial (2 known flaky http-timing tests pass on isolated re-run). Fresh `test_speed_and_message_format.py` covers 15 cases; `test_helpers.py` and `test_bot_and_spec.py` updated to the new no-ФИО format.

## Update (2026-07-22, night) — Fast pipeline (~1-2s/group target)
- **Sequential → parallel per group.** Only `CreateChannelRequest` is now sequential; the remaining 5 RPCs (`TogglePreHistoryHidden`, `InviteToChannel`, `UpdateUsername`, `EditPhoto`, `SendMessage`) fire concurrently via `asyncio.gather(..., return_exceptions=True)` inside the new `_process_group_fast` coroutine. That collapses ~6-7 sequential round-trips into `Create` + `max(parallel batch)`.
- **Skip `CheckUsername`** — new `_assign_public_username_fast` calls `UpdateUsernameRequest` directly and retries with a random suffix on `UsernameOccupiedError`/`UsernameInvalidError`. Saves 1 RPC/group in the common (available) case.
- **Upload avatar once** — new `_upload_avatar_once` uploads the file a single time before the group loop; `_apply_avatar_cached` reuses the same `InputChatUploadedPhoto` for every group's `EditPhotoRequest`. Removes N×upload chunks and 1 RPC/group.
- **No inter-group delay** — `asyncio.sleep(0.3)` → `asyncio.sleep(0)` (yield only, no artificial wait).
- Legacy sequential helpers (`_apply_avatar`, `_assign_public_username`, `_process_group`) still exist for compatibility but are no longer called by `bot.py`.
- **Testing (iteration_10)**: 139/139 pytest tests PASSED. New `test_fast_pipeline.py` (21 cases) plus AsyncMock end-to-end concurrency proof: all 6 RPCs fire within <100ms wall-time (vs 120ms sequential baseline at 20ms/RPC each). `test_history_visible.py` and `test_speed_and_message_format.py` updated to match the new architecture.

## Update (2026-07-22, midnight) — Cross-group parallelism (target: 20 groups / 3-4 min)
- **New `_create_groups_batch(c, params, invite_peers, people, uploaded_photo, task_id, start_idx, already_done, on_start, on_done, concurrency)`** — spawns `_process_group_fast` tasks for every idx not in `already_done`, bounded by `asyncio.Semaphore(BATCH_CONCURRENCY)` (env-tunable, default 5). Errors don't cancel siblings — the failing indices are collected in `errors_by_idx` and the successful ones in `completed` for checkpoint saving.
- **Checkpoint format extended**: bot now writes `completed_indices` (sorted list). On resume, `_create_groups_batch` receives it as `already_done` and skips those exact indices — safe with out-of-order completion.
- **bot._run_pipeline simplified**: no more per-group `for` loop, `for … in range(…)` gone. Single call to `_create_groups_batch(...)` with `on_done` callback streaming per-group `✅ i/N` messages.
- **Final report**: after the batch, bot prints `🎉 Все N групп готовы за X.Xс (~Y.Y гр/с)`. Operator sees exact rate.
- **Speed math**: at Telegram's typical ~2s per group of RPCs, with concurrency=5 we get ~ceil(20/5)*2 = 8s for 20 groups. Real-world will be slower due to Telegram's server-side flood limits, but 20 groups in <3 min is well within reach for an established account.
- **Testing (iteration_11)**: 162/162 pytest PASSED. New `test_batch_parallel.py` (23 tests) includes an AsyncMock concurrency proof: 20 groups × 100ms → <2s wall-time (vs 2.0s+ sequential baseline). Also validates: already_done skip, error isolation (siblings finish), progress callbacks, resume via completed_indices, env-var reading.
