/**
 * Numbered step container shared by all four configuration steps.
 */
export default function Step({ n, title, subtitle, children }) {
  const stepNumber = String(n).padStart(2, "0");
  return (
    <section className="panel">
      <div className="step-header">
        <span className="step-num">Шаг {stepNumber}</span>
        <div>
          <div className="step-title">{title}</div>
          {subtitle && (
            <div className="text-[13px] text-[#8a6a72] mt-1 font-normal">{subtitle}</div>
          )}
        </div>
      </div>
      <div className="px-7 py-6">{children}</div>
    </section>
  );
}
