import { X, Plus } from "lucide-react";
import { accountInitials, accountDisplayName, accountDisplayHint } from "@/lib/format";

/**
 * Chip representing a single Telegram account.
 * Clicking the body activates the account (if authorized).
 * Includes explicit "login" and "remove" buttons.
 */
export function AccountChip({ account, active, onSelect, onLogin, onRemove }) {
  const cls = `acc-chip ${active ? "active" : ""}`;
  const title = account.authorized ? "Выбрать этот аккаунт" : "Требуется вход";
  const handleActivate = () => {
    if (account.authorized) onSelect(account.phone);
  };
  return (
    <div
      data-testid={`account-chip-${account.phone}`}
      className={cls}
      onClick={handleActivate}
      title={title}
    >
      <span className={`acc-dot ${account.authorized ? "on" : ""}`} />
      <div className="avatar-circle">{accountInitials(account)}</div>
      <div className="flex flex-col leading-tight">
        <span className="text-[13px] font-medium text-[#2A1D22]">
          {accountDisplayName(account)}
        </span>
        <span className="font-mono text-[10.5px] text-[#A98590]">
          {accountDisplayHint(account)}
        </span>
      </div>
      {!account.authorized && (
        <button
          data-testid={`account-login-${account.phone}`}
          className="btn-ghost text-[11px] px-2 py-1 ml-1"
          style={{ borderRadius: 999 }}
          onClick={(e) => { e.stopPropagation(); onLogin(account.phone); }}
        >
          Войти
        </button>
      )}
      <button
        data-testid={`account-remove-${account.phone}`}
        className="text-[#C4A0AB] hover:text-[#E86A6A] transition ml-1"
        onClick={(e) => { e.stopPropagation(); onRemove(account.phone); }}
        title="Удалить аккаунт"
      >
        <X size={14} />
      </button>
    </div>
  );
}

/**
 * "Add account" pill button — dashed styling.
 */
export function AddAccountChip({ open, onToggle }) {
  return (
    <button
      data-testid="add-account-btn"
      className="acc-chip"
      style={{ borderStyle: "dashed" }}
      onClick={onToggle}
    >
      <Plus size={16} className="text-[#E85A8A]" />
      <span className="text-[13px] text-[#E85A8A] font-medium">
        {open ? "Скрыть форму" : "Добавить аккаунт"}
      </span>
    </button>
  );
}
