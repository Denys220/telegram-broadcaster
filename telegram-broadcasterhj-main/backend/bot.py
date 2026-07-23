"""
Telegram bot interface for the automation service.

Features:
  • Dashboard-style welcome screen with a reply-keyboard menu
    (Настройки групп · Текст сообщения · Список людей · Аватар групп ·
     Аккаунт · Статистика · Создать группы · Помощь)
  • Per-user config + checkpoint persisted in MongoDB — many users can use
    the bot at once; each user's state is isolated by user_id.
  • Auto-remove previous account when a new one is connected — no leftover
    session files or credential rows for the same user.
  • On error the pipeline stops, sends the error line to the chat, and saves
    a checkpoint. Re-running on the SAME account resumes from the group where
    it failed. Switching account starts fresh.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove,
)
from aiogram.client.default import DefaultBotProperties
from telethon import errors

from server import (
    AVATARS_DIR, SESSIONS_DIR, BATCH_CONCURRENCY,
    _apply_avatar, _apply_avatar_cached, _assign_public_username,
    _assign_public_username_fast, _build_message, _create_groups_batch,
    _create_supergroup, _fetch_contacts, _get_client, _group_title,
    _invite_filtered_users, _load_filtered_contacts, _lock, _parse_people,
    _process_group_fast, _resolve_input_users, _send_group_message,
    _set_history_visible, _upload_avatar_once, _username_base_for,
    clients, db, login_state,
    ExecuteIn,
)

log = logging.getLogger("tg-bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN") or ""
DEFAULT_API_ID = os.environ.get("DEFAULT_API_ID") or ""
DEFAULT_API_HASH = os.environ.get("DEFAULT_API_HASH") or ""

# ---------------- Menu labels (соответствуют пунктам ТЗ: подключение, настройки групп,
# сообщение, список людей, аватар, запуск + сервисные разделы) ----------------
BTN_GROUPS  = "⚙️ Настройки групп"
BTN_MESSAGE = "💬 Текст сообщения"
BTN_PEOPLE  = "👥 Список людей"
BTN_AVATAR  = "🖼 Аватар групп"
BTN_ACCT    = "👤 Аккаунт"
BTN_STATS   = "📊 Статистика"
BTN_RUN     = "🚀 Создать группы"
BTN_HELP    = "❓ Помощь"
BTN_BACK    = "◀️ Назад в меню"

# ---------------- FSM ----------------
class Login(StatesGroup):
    waiting_phone = State()
    waiting_code = State()
    waiting_password = State()


class Compose(StatesGroup):
    waiting_count = State()
    waiting_name = State()
    waiting_username = State()
    waiting_message = State()
    waiting_people = State()
    waiting_avatar = State()


# ---------------- Mongo helpers (persist per-user state) ----------------
DEFAULT_CFG: Dict[str, Any] = {
    "group_count": 3,
    "group_name": "Учебная группа",
    "username_template": "study_group_{n}",
    "message_text": "Здравствуйте! Сегодня мы будем изучать новую тему…",
    "people_raw": "",
    "avatar_path": None,
}


async def get_user_state(user_id: int) -> Dict[str, Any]:
    doc = await db.user_state.find_one({"user_id": user_id})
    if not doc:
        doc = {
            "user_id": user_id,
            "active_phone": None,
            "config": dict(DEFAULT_CFG),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.user_state.insert_one(dict(doc))
    doc.setdefault("config", dict(DEFAULT_CFG))
    for k, v in DEFAULT_CFG.items():
        doc["config"].setdefault(k, v)
    return doc


async def set_user_state(user_id: int, **fields):
    fields["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.user_state.update_one({"user_id": user_id}, {"$set": fields}, upsert=True)


async def set_config(user_id: int, key: str, value: Any):
    await db.user_state.update_one(
        {"user_id": user_id},
        {"$set": {f"config.{key}": value,
                  "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )


async def get_checkpoint(user_id: int, phone: str) -> Optional[Dict[str, Any]]:
    return await db.task_checkpoints.find_one({"user_id": user_id, "phone": phone})


async def save_checkpoint(user_id: int, phone: str, **fields):
    fields["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.task_checkpoints.update_one(
        {"user_id": user_id, "phone": phone},
        {"$set": {"user_id": user_id, "phone": phone, **fields}},
        upsert=True,
    )


async def clear_checkpoint(user_id: int, phone: str):
    await db.task_checkpoints.delete_one({"user_id": user_id, "phone": phone})


async def stats_today(user_id: int) -> Dict[str, int]:
    today = datetime.now(timezone.utc).date().isoformat()
    doc = await db.daily_stats.find_one({"user_id": user_id, "date": today}) or {}
    return {"invited": int(doc.get("invited", 0)),
            "imported": int(doc.get("imported", 0))}


async def stats_bump_invited(user_id: int, delta: int):
    today = datetime.now(timezone.utc).date().isoformat()
    await db.daily_stats.update_one(
        {"user_id": user_id, "date": today},
        {"$inc": {"invited": delta}},
        upsert=True,
    )


# ---------------- Keyboards ----------------
def main_kb() -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_GROUPS),  KeyboardButton(text=BTN_MESSAGE)],
        [KeyboardButton(text=BTN_PEOPLE),  KeyboardButton(text=BTN_AVATAR)],
        [KeyboardButton(text=BTN_ACCT),    KeyboardButton(text=BTN_STATS)],
        [KeyboardButton(text=BTN_RUN),     KeyboardButton(text=BTN_HELP)],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


def back_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_BACK)]],
        resize_keyboard=True, is_persistent=True,
    )


def groups_menu_kb() -> InlineKeyboardMarkup:
    """Sub-menu for '⚙️ Настройки групп' — expose the fields specified in the
    original spec: number of groups, name template, public username template."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔢 Количество групп", callback_data="grp:count"),
         InlineKeyboardButton(text="🏷 Название групп",   callback_data="grp:name")],
        [InlineKeyboardButton(text="🔗 Шаблон username",  callback_data="grp:username")],
        [InlineKeyboardButton(text="👁 Предпросмотр всех настроек", callback_data="grp:preview")],
    ])


def run_menu_kb(has_pending: bool) -> InlineKeyboardMarkup:
    """When starting the pipeline: offer resume vs fresh if a checkpoint exists."""
    if has_pending:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="▶️ Продолжить с точки остановки", callback_data="run:resume")],
            [InlineKeyboardButton(text="🆕 Начать заново",                 callback_data="run:fresh")],
        ])
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚀 Запустить сейчас", callback_data="run:fresh")],
    ])


def account_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔑 Подключить (заменит текущий)", callback_data="acc:connect")],
        [InlineKeyboardButton(text="🚪 Отключить активный аккаунт",   callback_data="acc:disconnect")],
    ])


# ---------------- Utilities ----------------
def _normalize_code(raw: str) -> str:
    return re.sub(r"\D", "", raw or "")


async def _forget_account(phone: str):
    """Fully wipe a Telegram account from the service: session file, in-memory
    client, credentials in Mongo, cached login state."""
    c = clients.pop(phone, None)
    if c:
        try: await c.log_out()
        except Exception: pass
        try: await c.disconnect()
        except Exception: pass
    login_state.pop(phone, None)
    sf = SESSIONS_DIR / f"{phone.replace('+','')}.session"
    if sf.exists():
        try: sf.unlink()
        except Exception: pass
    await db.credentials.delete_one({"phone": phone})


async def _get_authorized_client(phone: str):
    """Return an authorized Telethon client or None."""
    try:
        c = await _get_client(phone)
    except Exception:
        return None
    if not await c.is_user_authorized():
        return None
    return c


async def _account_display(phone: str) -> str:
    """Human-friendly label for an account (phone if we can't fetch the name)."""
    c = await _get_authorized_client(phone)
    if not c:
        return phone
    try:
        me = await c.get_me()
        return f"{(me.first_name or '').strip() or phone} · {phone}"
    except Exception:
        return phone


async def _welcome_text(user_id: int, first_name: str) -> str:
    state = await get_user_state(user_id)
    phone = state.get("active_phone")
    stats = await stats_today(user_id)
    people_count = len(_parse_people(state["config"].get("people_raw") or ""))
    acc_dot = "🟢" if phone else "⚪️"
    acc_line = f"🎯 {acc_dot} Аккаунт: <code>{phone}</code>" if phone else \
               f"🎯 {acc_dot} Аккаунт: <i>не подключён</i>"
    return (
        f"👋 Привет, <b>{first_name}</b>!\n\n"
        f"📅 <b>Сегодня</b>\n"
        f"    ✉️ Импортировано: <b>{stats['imported']}</b>   "
        f"📨 Приглашено: <b>{stats['invited']}</b>\n\n"
        f"📦 Контактов в базе: <b>{people_count}</b> "
        f"(импорт: {people_count} · инвайт: {stats['invited']})\n\n"
        f"{acc_line}\n\n"
        f"Выберите раздел:"
    )


# ---------------- Handlers registration ----------------
def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())

    # =============== /start & main menu ===============
    async def show_welcome(msg: Message):
        text = await _welcome_text(msg.from_user.id, msg.from_user.first_name or "друг")
        await msg.answer(text, reply_markup=main_kb())

    @dp.message(CommandStart())
    async def on_start(msg: Message, state: FSMContext):
        await state.clear()
        await show_welcome(msg)

    @dp.message(F.text == BTN_BACK)
    async def on_back(msg: Message, state: FSMContext):
        await state.clear()
        await show_welcome(msg)

    @dp.message(F.text == BTN_HELP)
    async def on_help(msg: Message):
        await msg.answer(
            "<b>Помощь</b>\n\n"
            "1) <b>👤 Аккаунт</b> → «Подключить» — войдите по номеру + коду.\n"
            "   ⚠️ Код Telegram вводите с пробелами (например <code>1 2 3 4 5</code>), иначе он аннулируется.\n"
            "2) <b>⚙️ Настройки групп</b> — задайте количество, название и шаблон username.\n"
            "3) <b>💬 Текст сообщения</b>, <b>👥 Список людей</b>, <b>🖼 Аватар групп</b> — по одной кнопке на каждое.\n"
            "4) <b>🚀 Создать группы</b> — запуск. При ошибке бот остановится и покажет её; повторный запуск на том же аккаунте — продолжит с точки остановки.\n"
            "5) Каждый пользователь работает независимо; у бота может быть много активных пользователей одновременно.\n\n"
            "<i>Телефоны из списка людей всегда отбрасываются — используются только ФИО и дата рождения.</i>",
            reply_markup=main_kb(),
        )

    # =============== Statistics ===============
    @dp.message(F.text == BTN_STATS)
    async def on_stats(msg: Message):
        state = await get_user_state(msg.from_user.id)
        stats = await stats_today(msg.from_user.id)
        checkpoint = None
        if state.get("active_phone"):
            checkpoint = await get_checkpoint(msg.from_user.id, state["active_phone"])
        cp_line = ""
        if checkpoint:
            cp_line = (f"\n\n⏸ <b>Незавершённая задача</b>: "
                       f"выполнено {checkpoint.get('next_index', 0)} из "
                       f"{checkpoint.get('params', {}).get('group_count', '?')} — "
                       f"нажмите «🚀 Создать группы» → «Продолжить».")
        await msg.answer(
            f"📊 <b>Статистика</b>\n\n"
            f"Сегодня приглашено: <b>{stats['invited']}</b>\n"
            f"Записей в базе: <b>{len(_parse_people(state['config'].get('people_raw') or ''))}</b>"
            f"{cp_line}",
            reply_markup=main_kb(),
        )

    # =============== Account section ===============
    @dp.message(F.text == BTN_ACCT)
    async def on_acct(msg: Message):
        state = await get_user_state(msg.from_user.id)
        phone = state.get("active_phone")
        line = "<i>Аккаунт не подключён.</i>"
        if phone:
            display = await _account_display(phone)
            line = f"🟢 Активный: <b>{display}</b>"
        await msg.answer(
            f"👤 <b>Аккаунт</b>\n\n{line}\n\n"
            "Подключение нового аккаунта <b>автоматически удалит</b> текущий "
            "(сессия, ключи и файл сессии — всё сотрётся, чтобы не оставался мусор).",
            reply_markup=account_menu_kb(),
        )

    @dp.callback_query(F.data == "acc:connect")
    async def cb_connect(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        if not DEFAULT_API_ID or not DEFAULT_API_HASH:
            await cb.message.answer("Ошибка: DEFAULT_API_ID / DEFAULT_API_HASH не заданы на сервере.")
            return
        await state.set_state(Login.waiting_phone)
        await cb.message.answer(
            "Введите номер телефона в международном формате, например <code>+79261112233</code>.",
            reply_markup=back_kb(),
        )

    @dp.callback_query(F.data == "acc:disconnect")
    async def cb_disconnect(cb: CallbackQuery):
        await cb.answer()
        st = await get_user_state(cb.from_user.id)
        phone = st.get("active_phone")
        if not phone:
            await cb.message.answer("Нет активного аккаунта.", reply_markup=main_kb())
            return
        await _forget_account(phone)
        await set_user_state(cb.from_user.id, active_phone=None)
        await clear_checkpoint(cb.from_user.id, phone)
        await cb.message.answer(f"Аккаунт <code>{phone}</code> отключён.", reply_markup=main_kb())

    @dp.message(Login.waiting_phone)
    async def on_phone(msg: Message, state: FSMContext):
        phone = (msg.text or "").strip()
        if not phone.startswith("+") or len(phone) < 6:
            await msg.answer("Неверный формат. Пример: <code>+380631112233</code>.")
            return
        # 1) Auto-remove previously connected account for THIS user
        prev = (await get_user_state(msg.from_user.id)).get("active_phone")
        if prev and prev != phone:
            await _forget_account(prev)
            await clear_checkpoint(msg.from_user.id, prev)
            await msg.answer(f"🧹 Прошлый аккаунт <code>{prev}</code> удалён.")
        # 2) Store creds & start login
        await db.credentials.update_one(
            {"phone": phone},
            {"$set": {"phone": phone,
                      "api_id": int(DEFAULT_API_ID),
                      "api_hash": DEFAULT_API_HASH}},
            upsert=True,
        )
        try:
            c = await _get_client(phone, int(DEFAULT_API_ID), DEFAULT_API_HASH)
            if await c.is_user_authorized():
                await set_user_state(msg.from_user.id, active_phone=phone)
                await state.clear()
                await msg.answer(
                    f"Аккаунт <code>{phone}</code> уже авторизован. Активный.",
                    reply_markup=main_kb(),
                )
                return
            sent = await c.send_code_request(phone)
            await state.update_data(phone=phone, phone_code_hash=sent.phone_code_hash)
        except errors.PhoneNumberInvalidError:
            await msg.answer("Telegram отклонил номер как невалидный.", reply_markup=main_kb())
            await state.clear(); return
        except Exception as e:
            await msg.answer(f"Ошибка отправки кода: {e}", reply_markup=main_kb())
            await state.clear(); return
        await state.set_state(Login.waiting_code)
        await msg.answer(
            "Telegram отправил вам код.\n"
            "⚠️ Введите его с пробелами между цифрами (например <code>1 2 3 4 5</code>), "
            "иначе Telegram аннулирует код.",
        )

    @dp.message(Login.waiting_code)
    async def on_code(msg: Message, state: FSMContext):
        data = await state.get_data()
        phone = data.get("phone")
        pch = data.get("phone_code_hash")
        code = _normalize_code(msg.text)
        if not (phone and pch and code):
            await msg.answer("Не могу распознать код. Отправьте цифры (можно с пробелами).")
            return
        c = await _get_client(phone)
        try:
            user = await c.sign_in(phone=phone, code=code, phone_code_hash=pch)
            await set_user_state(msg.from_user.id, active_phone=phone)
            await state.clear()
            await msg.answer(
                f"✅ Вход выполнен (id={user.id}). Активный аккаунт: <code>{phone}</code>.",
                reply_markup=main_kb(),
            )
        except errors.SessionPasswordNeededError:
            await state.set_state(Login.waiting_password)
            await msg.answer("Требуется пароль 2FA. Введите его следующим сообщением.")
        except errors.PhoneCodeInvalidError:
            await msg.answer("Код неверный. Попробуйте ещё раз (с пробелами между цифрами).")
        except errors.PhoneCodeExpiredError:
            await msg.answer("Код истёк. Начните заново: 👤 Аккаунт → Подключить.", reply_markup=main_kb())
            await state.clear()
        except Exception as e:
            await msg.answer(f"Ошибка входа: {e}", reply_markup=main_kb())
            await state.clear()

    @dp.message(Login.waiting_password)
    async def on_password(msg: Message, state: FSMContext):
        data = await state.get_data()
        phone = data.get("phone")
        if not phone:
            await state.clear(); return
        c = await _get_client(phone)
        try:
            user = await c.sign_in(password=(msg.text or "").strip())
            await set_user_state(msg.from_user.id, active_phone=phone)
            await state.clear()
            await msg.answer(
                f"✅ Вход с 2FA выполнен (id={user.id}). Активный: <code>{phone}</code>.",
                reply_markup=main_kb(),
            )
        except errors.PasswordHashInvalidError:
            await msg.answer("Неверный пароль 2FA. Введите ещё раз.")
        except Exception as e:
            await msg.answer(f"Ошибка 2FA: {e}", reply_markup=main_kb())
            await state.clear()

    # =============== Groups settings (⚙️) ===============
    async def show_config_summary(msg_or_cb):
        """Compact preview of current config — used after edits and by 'Preview'."""
        target = msg_or_cb.message if isinstance(msg_or_cb, CallbackQuery) else msg_or_cb
        user_id = msg_or_cb.from_user.id
        st = await get_user_state(user_id)
        phone = st.get("active_phone")
        cfg = st["config"]
        pretty = (
            f"⚙️ <b>Настройки групп</b>\n\n"
            f"Аккаунт: <code>{phone or '—'}</code>\n"
            f"Количество: <b>{cfg['group_count']}</b>\n"
            f"Название: <b>{cfg['group_name']}</b> (одинаковое во всех)\n"
            f"Шаблон username: <code>{cfg['username_template']}</code>\n"
            f"Записей в списке людей: <b>{len(_parse_people(cfg.get('people_raw') or ''))}</b>\n"
            f"Аватар: {'есть' if cfg.get('avatar_path') else 'нет'}\n"
            f"Длина текста сообщения: {len(cfg.get('message_text') or '')} симв."
        )
        await target.answer(pretty, reply_markup=groups_menu_kb())

    @dp.message(F.text == BTN_GROUPS)
    async def on_groups_btn(msg: Message):
        await show_config_summary(msg)

    @dp.callback_query(F.data.startswith("grp:"))
    async def cb_groups(cb: CallbackQuery, state: FSMContext):
        await cb.answer()
        action = cb.data.split(":", 1)[1]
        m = cb.message
        if action == "count":
            await state.set_state(Compose.waiting_count)
            await m.answer("Введите количество групп (1–50):", reply_markup=back_kb())
        elif action == "name":
            await state.set_state(Compose.waiting_name)
            await m.answer("Введите название групп (без нумерации — во всех группах будет одно и то же):",
                           reply_markup=back_kb())
        elif action == "username":
            await state.set_state(Compose.waiting_username)
            await m.answer("Шаблон публичного username, <code>{n}</code> = номер группы.\n"
                           "Пример: <code>study_group_{n}</code>", reply_markup=back_kb())
        elif action == "preview":
            await show_config_summary(cb)

    # =============== Message / People / Avatar (быстрые точки входа с reply-кнопок) ===============
    @dp.message(F.text == BTN_MESSAGE)
    async def on_message_btn(msg: Message, state: FSMContext):
        await state.set_state(Compose.waiting_message)
        await msg.answer(
            "Пришлите текст сообщения. Он будет отправлен в каждую группу один раз, "
            "а в конец бот автоматически добавит строку <code>&lt;NAME&gt; &lt;DOB&gt;</code> "
            "(без префикса «ФИО», чтобы визуально совпадать со строками списка).",
            reply_markup=back_kb(),
        )

    @dp.message(F.text == BTN_PEOPLE)
    async def on_people_btn(msg: Message, state: FSMContext):
        await state.set_state(Compose.waiting_people)
        await msg.answer(
            "Пришлите список людей. По одной записи в строке.\n"
            "Пример: <code>ФИО: САЯПИНА ЛЮДМИЛА ЮРЬЕВНА 12.11.1963 79161234567</code>\n"
            "Телефоны из строк отбрасываются — сохраняются только ФИО и дата рождения.",
            reply_markup=back_kb(),
        )

    @dp.message(F.text == BTN_AVATAR)
    async def on_avatar_btn(msg: Message, state: FSMContext):
        await state.set_state(Compose.waiting_avatar)
        await msg.answer("Пришлите фото — оно станет аватаром для всех создаваемых групп.",
                         reply_markup=back_kb())

    # =============== Run (🚀) ===============
    @dp.message(F.text == BTN_RUN)
    async def on_run_btn(msg: Message):
        st = await get_user_state(msg.from_user.id)
        phone = st.get("active_phone")
        if not phone:
            await msg.answer("Сначала подключите аккаунт: 👤 Аккаунт → Подключить.",
                             reply_markup=main_kb())
            return
        cp = await get_checkpoint(msg.from_user.id, phone)
        has_pending = bool(cp and cp.get("status") == "error")
        cfg = st["config"]
        line = (
            f"🚀 <b>Запуск создания групп</b>\n\n"
            f"Аккаунт: <code>{phone}</code>\n"
            f"Групп: <b>{cfg['group_count']}</b> · "
            f"Название: <b>{cfg['group_name']}</b>\n"
            f"Записей людей: <b>{len(_parse_people(cfg.get('people_raw') or ''))}</b> · "
            f"Аватар: {'есть' if cfg.get('avatar_path') else 'нет'}"
        )
        if has_pending:
            line += (f"\n\n⏸ Есть незавершённая задача: выполнено "
                     f"{cp.get('next_index', 0)} из "
                     f"{cp.get('params', {}).get('group_count', '?')}. "
                     f"Ошибка: <code>{cp.get('error', '—')}</code>")
        await msg.answer(line, reply_markup=run_menu_kb(has_pending))

    @dp.callback_query(F.data.startswith("run:"))
    async def cb_run(cb: CallbackQuery, bot: Bot):
        await cb.answer()
        action = cb.data.split(":", 1)[1]
        if action == "resume":
            await _start_pipeline(bot, cb.from_user.id, cb.message.chat.id, resume=True)
        elif action == "fresh":
            st = await get_user_state(cb.from_user.id)
            if st.get("active_phone"):
                await clear_checkpoint(cb.from_user.id, st["active_phone"])
            await _start_pipeline(bot, cb.from_user.id, cb.message.chat.id, resume=False)

    # =============== FSM: text input handlers (общие для группа-настроек и сообщения/людей) ===============
    @dp.message(Compose.waiting_count)
    async def set_count(msg: Message, state: FSMContext):
        v = (msg.text or "").strip()
        if not v.isdigit() or not (1 <= int(v) <= 50):
            await msg.answer("Нужно число от 1 до 50."); return
        await set_config(msg.from_user.id, "group_count", int(v))
        await state.clear()
        await msg.answer(f"Количество групп: <b>{v}</b>", reply_markup=main_kb())
        await show_config_summary(msg)

    @dp.message(Compose.waiting_name)
    async def set_name(msg: Message, state: FSMContext):
        v = (msg.text or "").strip()
        if not v: await msg.answer("Пустое название."); return
        await set_config(msg.from_user.id, "group_name", v)
        await state.clear()
        await msg.answer(f"Название: <b>{v}</b>", reply_markup=main_kb())
        await show_config_summary(msg)

    @dp.message(Compose.waiting_username)
    async def set_uname(msg: Message, state: FSMContext):
        v = (msg.text or "").strip()
        if not v: await msg.answer("Пустой шаблон."); return
        await set_config(msg.from_user.id, "username_template", v)
        await state.clear()
        await msg.answer(f"Шаблон username: <code>{v}</code>", reply_markup=main_kb())
        await show_config_summary(msg)

    @dp.message(Compose.waiting_message)
    async def set_msg(msg: Message, state: FSMContext):
        v = (msg.text or "").strip()
        if not v: await msg.answer("Пустой текст."); return
        await set_config(msg.from_user.id, "message_text", v)
        await state.clear()
        await msg.answer(f"Сохранён текст ({len(v)} симв.).", reply_markup=main_kb())

    @dp.message(Compose.waiting_people)
    async def set_people(msg: Message, state: FSMContext):
        v = msg.text or ""
        parsed = _parse_people(v)
        await set_config(msg.from_user.id, "people_raw", v)
        await state.clear()
        preview = "\n".join(f"• {p['name']} {p['dob']}" for p in parsed[:10]) or "—"
        more = f"\n… ещё {len(parsed) - 10}" if len(parsed) > 10 else ""
        await msg.answer(f"Распознано записей: <b>{len(parsed)}</b>\n{preview}{more}",
                         reply_markup=main_kb())
        await show_config_summary(msg)

    @dp.message(Compose.waiting_avatar, F.photo)
    async def set_avatar(msg: Message, state: FSMContext, bot: Bot):
        photo = msg.photo[-1]
        buf = io.BytesIO()
        await bot.download(photo, destination=buf)
        buf.seek(0)
        path = AVATARS_DIR / f"avatar_{msg.from_user.id}.jpg"
        path.write_bytes(buf.getvalue())
        await set_config(msg.from_user.id, "avatar_path", str(path))
        await state.clear()
        await msg.answer("Аватар сохранён.", reply_markup=main_kb())
        await show_config_summary(msg)

    @dp.message(Compose.waiting_avatar)
    async def set_avatar_wrong(msg: Message):
        await msg.answer("Это не фото. Пришлите изображение (не файл).")

    return dp


# ============================================================
# PIPELINE with checkpoint + resume + error stop
# ============================================================
# running pipeline tasks — retained so Python's GC doesn't cancel them
_running_tasks: Dict[str, asyncio.Task] = {}


async def _start_pipeline(bot: Bot, user_id: int, chat_id: int, resume: bool):
    st = await get_user_state(user_id)
    phone = st.get("active_phone")
    if not phone:
        await bot.send_message(chat_id, "Сначала подключите аккаунт: 👤 Аккаунт → Подключить.")
        return
    c = await _get_authorized_client(phone)
    if not c:
        await bot.send_message(chat_id, "Аккаунт не авторизован. Подключите заново.")
        return

    cfg = st["config"]
    params = ExecuteIn(
        phone=phone,
        group_count=int(cfg["group_count"]),
        group_name_template=cfg["group_name"],
        username_template=cfg["username_template"],
        message_text=cfg["message_text"],
        people_list=cfg.get("people_raw") or "",
        avatar_b64=None,
    )
    avatar_path = Path(cfg["avatar_path"]) if cfg.get("avatar_path") else None

    start_idx = 0
    if resume:
        cp = await get_checkpoint(user_id, phone)
        if cp and cp.get("params", {}).get("group_count") == params.group_count:
            start_idx = int(cp.get("next_index", 0))
    task_id = f"user{user_id}-{phone}"
    # Prevent double-start for the same user/phone
    prev = _running_tasks.get(task_id)
    if prev and not prev.done():
        await bot.send_message(chat_id, "⚠️ Задача уже выполняется для этого аккаунта.")
        return
    task = asyncio.create_task(
        _run_pipeline(bot, chat_id, user_id, phone, task_id, params, avatar_path, start_idx)
    )
    _running_tasks[task_id] = task
    task.add_done_callback(lambda _t, tid=task_id: _running_tasks.pop(tid, None))


async def _run_pipeline(bot: Bot, chat_id: int, user_id: int, phone: str, task_id: str,
                        params: ExecuteIn, avatar_path: Optional[Path], start_idx: int):
    """The one that actually creates groups + saves checkpoint after each step."""
    try:
        c = await _get_client(phone)
        people = _parse_people(params.people_list)
        await bot.send_message(chat_id, f"📥 Разобрано записей: <b>{len(people)}</b>")
        if len(people) < params.group_count:
            await bot.send_message(
                chat_id,
                f"⚠️ Записей ({len(people)}) меньше, чем групп ({params.group_count}). "
                f"В лишние группы уйдёт только основной текст.",
            )

        filtered = await _load_filtered_contacts(c, task_id)
        if not filtered:
            err = "Не найдено контактов с именем/username '!' или '?'."
            await save_checkpoint(user_id, phone, status="error", error=err,
                                  params=params.model_dump(), next_index=start_idx)
            await bot.send_message(chat_id, f"❌ {err}\n\nБот остановлен. Добавьте нужные контакты и запустите повторно.")
            return

        # resolve InputPeers ONCE — reused across every group (big speed win)
        invite_peers = await _resolve_input_users(c, filtered, task_id)
        # upload the avatar ONCE — reused for every group's EditPhoto call
        uploaded_photo = await _upload_avatar_once(c, avatar_path, task_id)

        # Determine which groups are already done (resume from checkpoint)
        prev_cp = await get_checkpoint(user_id, phone)
        already_done: List[int] = list((prev_cp or {}).get("completed_indices") or [])
        remaining = params.group_count - len(already_done)
        await bot.send_message(
            chat_id,
            f"✅ Контактов: <b>{len(filtered)}</b>. Аватар: {'загружен' if uploaded_photo else '—'}.\n"
            f"Создаю <b>{remaining}</b> групп параллельно (конкурентность={BATCH_CONCURRENCY})…",
        )

        started = datetime.now(timezone.utc)

        async def on_start(idx):
            # skip per-group start noise when we're firing many in parallel
            return

        async def on_done(idx, err):
            if err is None:
                await stats_bump_invited(user_id, 1)
                await bot.send_message(chat_id, f"✅ {idx}/{params.group_count}")

        async with _lock(phone):
            completed, errors_by_idx = await _create_groups_batch(
                c, params, invite_peers, people, uploaded_photo, task_id,
                start_idx=0, already_done=already_done,
                on_start=on_start, on_done=on_done,
                concurrency=BATCH_CONCURRENCY,
            )
        all_done = sorted(set(already_done) | set(completed))
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()

        if errors_by_idx:
            # smallest failing index is where we ask the user to resume from
            failed_idx = min(errors_by_idx.keys())
            first_err = errors_by_idx[failed_idx]
            err_txt = f"{type(first_err).__name__}: {first_err}"
            await save_checkpoint(
                user_id, phone, status="error", error=err_txt,
                params=params.model_dump(),
                next_index=failed_idx - 1,
                completed_indices=all_done,
            )
            await bot.send_message(
                chat_id,
                f"❌ <b>Ошибка на группе {failed_idx}</b>:\n<code>{err_txt}</code>\n\n"
                f"Успешно создано: {len(all_done)}/{params.group_count} за {elapsed:.1f}с.\n"
                f"Нажмите «🚀 Создать группы» → «▶️ Продолжить», чтобы дочертить оставшиеся "
                f"(только для того же аккаунта).",
            )
            return

        await clear_checkpoint(user_id, phone)
        rate = params.group_count / elapsed if elapsed > 0 else 0
        await bot.send_message(
            chat_id,
            f"🎉 Все {params.group_count} групп готовы за <b>{elapsed:.1f}с</b> "
            f"(~{rate:.1f} гр/с)."
        )
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        log.exception("pipeline crashed")
        await save_checkpoint(user_id, phone, status="error", error=err,
                              params=params.model_dump(), next_index=start_idx)
        await bot.send_message(chat_id, f"❌ Фатальная ошибка:\n<code>{err}</code>\n\nБот остановлен.")


# ============================================================
# LIFECYCLE
# ============================================================
_bot: Optional[Bot] = None
_bot_task: Optional[asyncio.Task] = None


async def start_bot():
    global _bot, _bot_task
    if not BOT_TOKEN:
        log.warning("BOT_TOKEN not set — Telegram bot disabled.")
        return
    if _bot_task and not _bot_task.done():
        return
    _bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher()

    async def _run():
        try:
            log.info("Telegram bot polling starting…")
            await dp.start_polling(_bot, handle_signals=False)
        except asyncio.CancelledError:
            pass
        except Exception:  # pragma: no cover
            log.exception("bot polling crashed")

    _bot_task = asyncio.create_task(_run())


async def stop_bot():
    global _bot, _bot_task
    if _bot_task:
        _bot_task.cancel()
        try: await _bot_task
        except Exception: pass
    if _bot:
        try: await _bot.session.close()
        except Exception: pass
    _bot = None
    _bot_task = None
