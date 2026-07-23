import { CheckCircle2, ShieldCheck } from "lucide-react";
import { accountInitials, accountDisplayName } from "@/lib/format";
import { AVATAR_SIZE_LG, ICON_SM, ICON_MD } from "@/constants";

/**
 * Right-column card showing which account is currently active.
 */
export default function StatusPanel({ account }) {
  if (!account?.authorized) {
    return (
      <div className="panel p-6">
        <div className="label mb-3">активный аккаунт</div>
        <div className="flex items-center gap-2">
          <ShieldCheck size={ICON_MD} className="text-[#C4A0AB]" />
          <span className="text-[13.5px] text-[#6B5058]">аккаунт не выбран</span>
        </div>
        <div className="text-[12px] text-[#A98590] mt-2">
          Добавьте аккаунт в шаге 1 и он останется здесь навсегда — второй, третий и так далее.
        </div>
      </div>
    );
  }

  const bigAvatar = { width: AVATAR_SIZE_LG, height: AVATAR_SIZE_LG, fontSize: 16 };
  const subLabel = account.me?.username ? "@" + account.me.username : account.phone;

  return (
    <div className="panel p-6">
      <div className="label mb-3">активный аккаунт</div>
      <div className="flex items-center gap-3 mb-3">
        <div className="avatar-circle" style={bigAvatar}>{accountInitials(account)}</div>
        <div>
          <div
            data-testid="account-name"
            className="font-serif-display text-[19px] text-[#2A1D22] leading-tight"
          >
            {accountDisplayName(account)}
          </div>
          <div className="font-mono text-[11.5px] text-[#A98590]">{subLabel}</div>
        </div>
      </div>
      <div className="flex items-center gap-2 text-[12px] text-[#3E8F65] mb-4">
        <CheckCircle2 size={ICON_SM} /> подключён и готов
      </div>
      <div className="text-[12px] text-[#6B5058]">
        Переключить на другой аккаунт можно кликом по чипу в шаге 1 — вводить телефон и код заново не нужно.
      </div>
    </div>
  );
}
