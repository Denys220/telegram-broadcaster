import { useCallback, useEffect, useMemo, useState } from "react";
import axios from "axios";
import "@/App.css";
import {
  Sparkles, AlertTriangle, Loader2, Upload, Users, Heart,
} from "lucide-react";
import tigersBg from "@/assets/tigers.jpg";

import { ACCOUNTS_POLL_MS, TASK_POLL_MS } from "@/constants";
import { stripPhones } from "@/lib/format";
import Step from "@/components/Step";
import LogView from "@/components/LogView";
import { AccountChip, AddAccountChip } from "@/components/AccountChip";
import AddAccountForm from "@/components/AddAccountForm";
import StatusPanel from "@/components/StatusPanel";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
const API = `${BACKEND_URL}/api`;

// Initial default text (Russian) so the form is inviting.
const DEFAULT_MESSAGE = "Здравствуйте! Сегодня мы будем изучать новую тему…";
const DEFAULT_PEOPLE  = "Иван Иванов | 01.01.2000 | +380XXXXXXXXX\nМария Петрова | 15.06.1999 | +380XXXXXXXXX";
const DEFAULT_GROUP_TEMPLATE = "Учебная группа {n}";

// Apply pink-tinted tiger background to <body> once.
function applyBackground() {
  const style = document.body.style;
  style.backgroundImage = `linear-gradient(rgba(255,241,243,0.86), rgba(255,224,231,0.78)), url(${tigersBg})`;
  style.backgroundSize = "cover";
  style.backgroundPosition = "center top";
  style.backgroundAttachment = "fixed";
  style.backgroundRepeat = "no-repeat";
}

export default function App() {
  // ---- multi-account
  const [accounts, setAccounts] = useState([]);
  const [activePhone, setActivePhone] = useState("");
  const [showAddForm, setShowAddForm] = useState(false);

  // ---- credentials/login form (used when adding an account)
  const [form, setForm] = useState({
    apiId: "", apiHash: "", phone: "", code: "", password: "",
  });
  const [credsSaved, setCredsSaved] = useState(false);
  const [needCode, setNeedCode] = useState(false);
  const [need2fa, setNeed2fa]   = useState(false);
  const [busy, setBusy] = useState(false);

  const onFormChange = useCallback((k, v) => {
    setForm((prev) => ({ ...prev, [k]: v }));
  }, []);

  // ---- group settings & content
  const [groupCount, setGroupCount] = useState(3);
  const [groupTemplate, setGroupTemplate] = useState(DEFAULT_GROUP_TEMPLATE);
  const [usernameTemplate, setUsernameTemplate] = useState("");
  const [avatarB64, setAvatarB64] = useState("");
  const [avatarPreview, setAvatarPreview] = useState("");
  const [messageText, setMessageText] = useState(DEFAULT_MESSAGE);
  const [peopleRaw, setPeopleRaw] = useState(DEFAULT_PEOPLE);

  // ---- logs
  const [taskId, setTaskId] = useState(null);
  const [logs, setLogs] = useState([]);
  const [running, setRunning] = useState(false);

  const pushLocalLog = useCallback((level, msg) => {
    setLogs((prev) => [...prev, { t: new Date().toISOString(), level, msg }]);
  }, []);

  const reportError = useCallback((e) => {
    const msg = e?.response?.data?.detail || e?.message || "Неизвестная ошибка";
    // eslint-disable-next-line no-console
    console.error("[tg-console]", e);
    pushLocalLog("error", msg);
  }, [pushLocalLog]);

  const sanitizedPeople = useMemo(
    () => peopleRaw.split("\n").map(stripPhones).filter(Boolean),
    [peopleRaw],
  );

  const activeAccount = useMemo(
    () => accounts.find((a) => a.phone === activePhone) || null,
    [accounts, activePhone],
  );

  const loadAccounts = useCallback(async () => {
    try {
      const r = await axios.get(`${API}/telegram/accounts`);
      const list = r.data.accounts || [];
      setAccounts(list);
      setActivePhone((prev) => {
        if (prev && list.some((a) => a.phone === prev && a.authorized)) return prev;
        const firstAuth = list.find((a) => a.authorized);
        return firstAuth ? firstAuth.phone : "";
      });
    } catch (e) {
      // eslint-disable-next-line no-console
      console.warn("[tg-console] loadAccounts failed:", e?.message);
    }
  }, []);

  // one-shot side effects on mount
  useEffect(() => { applyBackground(); }, []);
  useEffect(() => { loadAccounts(); }, [loadAccounts]);
  useEffect(() => {
    const id = setInterval(loadAccounts, ACCOUNTS_POLL_MS);
    return () => clearInterval(id);
  }, [loadAccounts]);

  // -------- login flow actions
  const saveCreds = async () => {
    const { apiId, apiHash, phone } = form;
    if (!apiId || !apiHash || !phone) return;
    setBusy(true);
    try {
      await axios.post(`${API}/telegram/credentials`, {
        phone, api_id: Number(apiId), api_hash: apiHash,
      });
      setCredsSaved(true);
      pushLocalLog("ok", `Данные сохранены для ${phone}`);
      await loadAccounts();
    } catch (e) { reportError(e); }
    finally { setBusy(false); }
  };

  const resetAddForm = () => {
    setShowAddForm(false);
    setForm({ apiId: "", apiHash: "", phone: "", code: "", password: "" });
    setNeedCode(false); setNeed2fa(false); setCredsSaved(false);
  };

  const sendCode = async () => {
    setBusy(true);
    try {
      const r = await axios.post(`${API}/telegram/send-code`, { phone: form.phone });
      if (r.data.already_authorized) {
        pushLocalLog("ok", "Уже авторизован");
        await loadAccounts();
        resetAddForm();
      } else {
        setNeedCode(true);
        pushLocalLog("info", "Код подтверждения отправлен через Telegram");
      }
    } catch (e) { reportError(e); }
    finally { setBusy(false); }
  };

  const verifyCode = async () => {
    setBusy(true);
    try {
      const r = await axios.post(`${API}/telegram/verify-code`, {
        phone: form.phone, code: form.code,
      });
      if (r.data.need_2fa) {
        setNeed2fa(true);
        pushLocalLog("info", "Требуется пароль двухфакторной аутентификации");
      } else {
        pushLocalLog("ok", `Вход выполнен для ${form.phone}`);
        await loadAccounts();
        setActivePhone(form.phone);
        resetAddForm();
      }
    } catch (e) { reportError(e); }
    finally { setBusy(false); }
  };

  const verifyPassword = async () => {
    setBusy(true);
    try {
      await axios.post(`${API}/telegram/verify-password`, {
        phone: form.phone, password: form.password,
      });
      pushLocalLog("ok", `Вход выполнен с 2FA для ${form.phone}`);
      await loadAccounts();
      setActivePhone(form.phone);
      resetAddForm();
    } catch (e) { reportError(e); }
    finally { setBusy(false); }
  };

  const removeAccount = async (p) => {
    if (!window.confirm(`Удалить аккаунт ${p}? Сессия будет отвязана.`)) return;
    setBusy(true);
    try {
      await axios.delete(`${API}/telegram/accounts`, { params: { phone: p } });
      pushLocalLog("info", `Аккаунт удалён: ${p}`);
      if (activePhone === p) setActivePhone("");
      await loadAccounts();
    } catch (e) { reportError(e); }
    finally { setBusy(false); }
  };

  const startLoginForExisting = (p) => {
    setForm((prev) => ({ ...prev, phone: p, apiId: "", apiHash: "" }));
    setCredsSaved(false); setNeedCode(false); setNeed2fa(false);
    setShowAddForm(true);
  };

  const onAvatar = (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    const reader = new FileReader();
    reader.onload = () => { setAvatarB64(reader.result); setAvatarPreview(reader.result); };
    reader.readAsDataURL(f);
  };

  const execute = async () => {
    if (!activeAccount?.authorized) {
      pushLocalLog("error", "Сначала выберите подключённый аккаунт");
      return;
    }
    setRunning(true); setLogs([]); setTaskId(null);
    try {
      const r = await axios.post(`${API}/telegram/execute`, {
        phone: activePhone,
        group_count: Number(groupCount),
        group_name_template: groupTemplate,
        username_template: usernameTemplate || null,
        message_text: messageText,
        people_list: peopleRaw,
        avatar_b64: avatarB64 || null,
      });
      setTaskId(r.data.task_id);
      pushLocalLog("info", `Задача поставлена в очередь: ${r.data.task_id}`);
    } catch (e) {
      reportError(e);
      setRunning(false);
    }
  };

  // poll task logs while a task is running
  useEffect(() => {
    if (!taskId) return undefined;
    const id = setInterval(async () => {
      try {
        const r = await axios.get(`${API}/telegram/task/${taskId}`);
        setLogs(r.data.logs || []);
        if (r.data.status !== "running") {
          setRunning(false);
          clearInterval(id);
        }
      } catch (e) {
        // eslint-disable-next-line no-console
        console.warn("[tg-console] task poll failed:", e?.message);
      }
    }, TASK_POLL_MS);
    return () => clearInterval(id);
  }, [taskId]);

  const authorizedCount = accounts.filter((a) => a.authorized).length;
  const executeDisabled = running || !activeAccount?.authorized;
  const headerCountText = authorizedCount > 0
    ? `${authorizedCount} аккаунт(ов) подключено`
    : "нет подключённых аккаунтов";
  let executeButtonText;
  if (running) executeButtonText = "Мягко выполняется…";
  else executeButtonText = "Создать группы и запустить";

  return (
    <div className="App min-h-screen">
      {/* Top bar */}
      <header className="px-8 py-6 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div
            className="w-9 h-9 rounded-full flex items-center justify-center"
            style={{ background: "linear-gradient(135deg,#F79FBB,#E85A8A)" }}
          >
            <Heart size={16} className="text-white" fill="white" />
          </div>
          <div>
            <div className="font-serif-display text-[22px] leading-none text-[#2A1D22]">Мягкое облако</div>
            <div className="font-mono text-[10.5px] tracking-[0.22em] uppercase text-[#A98590] mt-1">
              tg · автоматизация групп
            </div>
          </div>
        </div>
        <div className="font-mono text-[11px] tracking-[0.16em] uppercase text-[#B58996]">
          {headerCountText}
        </div>
      </header>

      <main className="mx-auto max-w-[1500px] px-6 pb-10 grid grid-cols-12 gap-6">
        {/* LEFT column */}
        <div className="col-span-12 lg:col-span-8 space-y-5">
          {/* Step 1 — accounts */}
          <Step
            n={1}
            title="Ваши аккаунты Telegram"
            subtitle="Подключите один раз — и он остаётся здесь. Добавляйте другие и переключайтесь одним кликом."
          >
            {accounts.length === 0 && !showAddForm && (
              <div className="text-[14px] text-[#6B5058] mb-4">
                Пока ни одного аккаунта. Добавьте свой основной аккаунт — сессия сохранится, и в следующий раз ничего повторно вводить не нужно.
              </div>
            )}
            <div className="flex flex-wrap items-center gap-3">
              {accounts.map((a) => (
                <AccountChip
                  key={a.phone}
                  account={a}
                  active={a.phone === activePhone}
                  onSelect={setActivePhone}
                  onLogin={startLoginForExisting}
                  onRemove={removeAccount}
                />
              ))}
              <AddAccountChip
                open={showAddForm}
                onToggle={() => setShowAddForm((v) => !v)}
              />
            </div>

            {showAddForm && (
              <AddAccountForm
                apiId={form.apiId}
                apiHash={form.apiHash}
                phone={form.phone}
                code={form.code}
                password={form.password}
                credsSaved={credsSaved}
                needCode={needCode}
                need2fa={need2fa}
                busy={busy}
                onChange={onFormChange}
                onSaveCreds={saveCreds}
                onSendCode={sendCode}
                onVerifyCode={verifyCode}
                onVerifyPassword={verifyPassword}
              />
            )}
          </Step>

          {/* Step 2 — group settings */}
          <Step
            n={2}
            title="Настройки групп"
            subtitle="Сколько создать, как назвать и какой аватар поставить."
          >
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div>
                <div className="label mb-2">количество групп</div>
                <input
                  data-testid="group-count-input"
                  type="number" min={1} max={50}
                  className="field"
                  value={groupCount}
                  onChange={(e) => setGroupCount(e.target.value)}
                />
              </div>
              <div className="md:col-span-2">
                <div className="label mb-2">
                  шаблон названия <span className="text-[#C4A0AB]">(&#123;n&#125; = номер)</span>
                </div>
                <input
                  data-testid="group-template-input"
                  className="field"
                  placeholder="Учебная группа {n}"
                  value={groupTemplate}
                  onChange={(e) => setGroupTemplate(e.target.value)}
                />
              </div>
              <div className="md:col-span-3">
                <div className="label mb-2">
                  шаблон публичного username{" "}
                  <span className="text-[#C4A0AB]">(необязательно; &#123;n&#125; = номер)</span>
                </div>
                <input
                  data-testid="username-template-input"
                  className="field"
                  placeholder="study_group_{n}"
                  value={usernameTemplate}
                  onChange={(e) => setUsernameTemplate(e.target.value)}
                />
              </div>
            </div>

            <div className="mt-6">
              <div className="label mb-2">аватар группы</div>
              <div className="flex items-center gap-4">
                <label
                  data-testid="avatar-label"
                  className="btn cursor-pointer inline-flex items-center gap-2"
                >
                  <Upload size={14} />
                  <span>Выбрать изображение</span>
                  <input
                    data-testid="avatar-input"
                    type="file" accept="image/*"
                    className="hidden"
                    onChange={onAvatar}
                  />
                </label>
                {avatarPreview ? (
                  <img
                    data-testid="avatar-preview"
                    src={avatarPreview}
                    alt="avatar"
                    className="w-14 h-14 object-cover rounded-full border-2 border-white shadow-md"
                  />
                ) : (
                  <div className="text-[12px] text-[#A98590]">изображение не выбрано</div>
                )}
              </div>
            </div>
          </Step>

          {/* Step 3 — message */}
          <Step
            n={3}
            title="Текст сообщения"
            subtitle="Отправляется один раз в каждую группу; к нему добавляются ФИО и дата рождения."
          >
            <textarea
              data-testid="message-textarea"
              className="field" rows={5}
              value={messageText}
              onChange={(e) => setMessageText(e.target.value)}
            />
          </Step>

          {/* Step 4 — people list */}
          <Step
            n={4}
            title="Список людей"
            subtitle="Формат: ФИО | Дата рождения | Телефон. Телефон игнорируется — не сохраняется и не отправляется."
          >
            <textarea
              data-testid="people-textarea"
              className="field" rows={7}
              value={peopleRaw}
              onChange={(e) => setPeopleRaw(e.target.value)}
            />
            <div className="mt-3 text-[12px] text-[#A98590]">
              Предпросмотр (без телефонов) ·{" "}
              <span className="text-[#3E8F65] font-medium">
                {sanitizedPeople.length} запис(ей)
              </span>
            </div>
            <div className="mt-2 p-4 rounded-2xl border border-[#F5C9D2] bg-[#FFFBFC] max-h-44 overflow-y-auto">
              {sanitizedPeople.length === 0 && (
                <div className="text-[12px] text-[#C4A0AB]">пока ничего не распознано</div>
              )}
              {sanitizedPeople.map((line, i) => (
                <div
                  key={`${i}-${line}`}
                  data-testid={`people-preview-${i}`}
                  className="text-[13px] text-[#2A1D22] leading-[1.7]"
                >
                  <span className="text-[#C4A0AB] font-mono text-[11px] mr-2">
                    #{String(i + 1).padStart(2, "0")}
                  </span>
                  {line}
                </div>
              ))}
            </div>
          </Step>

          {/* Execute */}
          <div className="pt-2">
            <button
              data-testid="execute-btn"
              className="btn-execute inline-flex items-center justify-center gap-3"
              onClick={execute}
              disabled={executeDisabled}
            >
              {running ? <Loader2 className="animate-spin" size={20} /> : <Sparkles size={20} />}
              <span>{executeButtonText}</span>
            </button>
            {!activeAccount?.authorized && (
              <div className="mt-3 flex items-center gap-2 text-[12.5px] text-[#C67736]">
                <AlertTriangle size={13} /> Сначала выберите (или подключите) аккаунт в шаге 1.
              </div>
            )}
          </div>
        </div>

        {/* RIGHT column */}
        <aside className="col-span-12 lg:col-span-4 space-y-5">
          <StatusPanel account={activeAccount} />

          <div className="panel overflow-hidden">
            <div className="px-6 py-4 flex items-center gap-2 border-b border-dashed border-[#F5C9D2]">
              <Users size={14} className="text-[#E85A8A]" />
              <div className="label" style={{ letterSpacing: "0.12em" }}>журнал операций</div>
            </div>
            <LogView logs={logs} running={running} />
          </div>
        </aside>
      </main>

      <footer className="px-8 py-6 text-center text-[11.5px] text-[#B58996]">
        Сервис работает от вашего собственного аккаунта Telegram. Номера телефонов из списка всегда отбрасываются.
      </footer>
    </div>
  );
}
