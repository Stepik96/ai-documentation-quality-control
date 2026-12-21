import { useEffect, useRef, useState } from "react";
import type { DocumentProfile } from "./api/checks";
import { uploadDocument } from "./api/checks";
import { waitForResult, type CheckResult } from "./api/results";

export type Source = {
  checkId: string;
  profile: DocumentProfile;
  fileName: string;
  onReviewed: (result: CheckResult, name: string) => void;
};

type Props = Source & {
  edits: Record<string, string>;
  reset: () => void;
};

export function ReviewTools({ checkId, profile, fileName, onReviewed, edits, reset }: Props) {
  const [tables, setTables] = useState(false);
  const [justify, setJustify] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);
  const count = Object.keys(edits).length;
  const enabled = !!count || tables || justify;

  async function exportFile(recheck: boolean) {
    const controller = new AbortController();
    current.current = controller;
    const signal = controller.signal;
    setBusy(true);
    setMessage("Готовим копию…");
    try {
      const res = await fetch(`/api/v1/checks/${encodeURIComponent(checkId)}/copy`, {
        method: "POST", signal, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ edits, tables, justify }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        throw new Error(data?.error?.message ?? "Не удалось создать копию.");
      }
      const name = fileName.replace(/(-правки)?\.docx$/i, "") + "-правки.docx";
      const blob = await res.blob();
      if (recheck) {
        setMessage("Проверяем новую версию…");
        const file = new File([blob], name, { type: blob.type });
        const receipt = await uploadDocument(file, signal, fetch, profile);
        const result = await waitForResult(receipt.checkId, signal, () => {});
        if (!signal.aborted) onReviewed(result, name);
      }
      if (!signal.aborted) {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = name;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 30000);
        setMessage(`Скачивание началось. Замен текста — ${count}, выровнено абзацев — ${res.headers.get("X-Aligned")}, изменено фрагментов таблиц — ${res.headers.get("X-Resized")}.`);
      }
    } catch (error) {
      if (!signal.aborted) setMessage(error instanceof Error ? error.message : "Повторите попытку.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  return <div className="copy-tools">
    <fieldset disabled={busy}>
      <legend>Правки в копии · {count}</legend>
      {profile === "tech-spec" && <label><input type="checkbox" checked={tables}
        onChange={e => setTables(e.target.checked)} /> Таблицы · 10 пт</label>}
      {profile !== "heading-demo" && <label><input type="checkbox" checked={justify}
        onChange={e => setJustify(e.target.checked)} /> Основной текст по ширине</label>}
      <button disabled={!enabled} onClick={() => exportFile(false)}>Скачать DOCX</button>
      <button disabled={!enabled} onClick={() => exportFile(true)}>Скачать и проверить</button>
      {enabled && <button onClick={() => { reset(); setTables(false); setJustify(false); setMessage(""); }}>Сбросить</button>}
    </fieldset>
    <small role="status">{message || (enabled ? "В отчёте пока замечания к исходнику. Оформление изменится в копии." : "Выберите абзац или ячейку для правки. Сложную разметку редактируйте в Word.")}</small>
  </div>;
}
