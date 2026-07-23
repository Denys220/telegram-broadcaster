import { useEffect, useRef } from "react";
import { logLevelClass, logKey } from "@/lib/format";

/**
 * Auto-scrolling operations log panel.
 */
export default function LogView({ logs, running }) {
  const endRef = useRef(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [logs]);

  return (
    <div data-testid="log-panel" className="log-panel h-[520px] overflow-y-auto px-5 py-4">
      {logs.length === 0 && (
        <div className="log-line log-info">
          <span className="log-t">[покой]</span> всё тихо, ждём запуска
          <span className="cursor-blink" />
        </div>
      )}
      {logs.map((l, i) => (
        <div key={logKey(l, i)} className={`log-line log-anim ${logLevelClass(l.level)}`}>
          <span className="log-t">[{new Date(l.t).toLocaleTimeString()}]</span>{" "}
          <span className="uppercase mr-1 text-[10px] tracking-[0.14em]">{l.level}</span>
          <span>{l.msg}</span>
        </div>
      ))}
      {running && (
        <div className="log-line log-info mt-1">
          <span className="log-t">[live]</span> поток активен
          <span className="cursor-blink" />
        </div>
      )}
      <div ref={endRef} />
    </div>
  );
}
