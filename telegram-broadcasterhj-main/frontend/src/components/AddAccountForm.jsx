/**
 * Login sub-form used when adding a new Telegram account.
 * All controlled state is passed in from the parent — this component only
 * renders and calls handlers, so it stays easy to test and reuse.
 */
export default function AddAccountForm({
  apiId, apiHash, phone, code, password,
  credsSaved, needCode, need2fa, busy,
  onChange, onSaveCreds, onSendCode, onVerifyCode, onVerifyPassword,
}) {
  return (
    <div className="mt-6 p-5 border border-[#F5C9D2] rounded-[18px] bg-[#FFF6F8]/70">
      <div className="text-[13px] text-[#6B5058] mb-4">
        Возьмите{" "}
        <a
          className="underline text-[#E85A8A]"
          href="https://my.telegram.org"
          target="_blank"
          rel="noreferrer"
        >
          api_id и api_hash
        </a>{" "}
        на my.telegram.org. Указывайте их только для новых аккаунтов —
        уже добавленные останутся подключены.
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div>
          <div className="label mb-2">api_id</div>
          <input
            data-testid="api-id-input"
            className="field"
            placeholder="123456"
            value={apiId}
            onChange={(e) => onChange("apiId", e.target.value)}
          />
        </div>
        <div className="md:col-span-2">
          <div className="label mb-2">api_hash</div>
          <input
            data-testid="api-hash-input"
            className="field"
            placeholder="0123456789abcdef…"
            value={apiHash}
            onChange={(e) => onChange("apiHash", e.target.value)}
          />
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-[1fr_auto] gap-3 mt-4 items-end">
        <div>
          <div className="label mb-2">телефон (международный формат)</div>
          <input
            data-testid="phone-input"
            className="field"
            placeholder="+380XXXXXXXXX"
            value={phone}
            onChange={(e) => onChange("phone", e.target.value)}
          />
        </div>
        <button
          data-testid="save-creds-btn"
          className="btn btn-primary"
          disabled={busy || !apiId || !apiHash || !phone}
          onClick={onSaveCreds}
        >
          Сохранить и начать вход
        </button>
      </div>

      {credsSaved && (
        <div className="mt-5">
          {!needCode && !need2fa && (
            <button
              data-testid="send-code-btn"
              className="btn btn-primary"
              disabled={busy}
              onClick={onSendCode}
            >
              Отправить код подтверждения
            </button>
          )}

          {needCode && !need2fa && (
            <div className="grid grid-cols-1 md:grid-cols-[1fr_auto] gap-3 items-end">
              <div>
                <div className="label mb-2">код из telegram</div>
                <input
                  data-testid="code-input"
                  className="field"
                  placeholder="12345"
                  value={code}
                  onChange={(e) => onChange("code", e.target.value)}
                />
              </div>
              <button
                data-testid="verify-code-btn"
                className="btn btn-primary"
                disabled={busy || !code}
                onClick={onVerifyCode}
              >
                Подтвердить код
              </button>
            </div>
          )}

          {need2fa && (
            <div className="grid grid-cols-1 md:grid-cols-[1fr_auto] gap-3 items-end mt-4">
              <div>
                <div className="label mb-2">пароль 2fa</div>
                <input
                  data-testid="password-input"
                  type="password"
                  className="field"
                  placeholder="••••••"
                  value={password}
                  onChange={(e) => onChange("password", e.target.value)}
                />
              </div>
              <button
                data-testid="verify-password-btn"
                className="btn btn-primary"
                disabled={busy || !password}
                onClick={onVerifyPassword}
              >
                Подтвердить 2fa
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
