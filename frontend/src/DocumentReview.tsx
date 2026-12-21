import { useEffect, useRef, useState } from "react";
import { Plus } from "lucide-react";
import type { CheckFinding, DocumentBlock } from "./api/results";

import { ReviewTools, type Source } from "./ReviewTools";
import "./review-tools.css";

type Props = Source & {
  scope: string;
  findings: CheckFinding[];
  blocks: DocumentBlock[];
  unchecked: string[];
  onNew: () => void;
};

export function DocumentReview({ scope, findings, blocks, unchecked, onNew, ...source }: Props) {
  const { fileName } = source;
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [target, setTarget] = useState(findings[0]?.blockId ?? "");
  const [jump, setJump] = useState(0);
  const panel = useRef<HTMLElement>(null);
  const original = blocks.flatMap(b => b.kind === "table" ? b.rows.flat() : [b])
    .find(item => item.id === target)?.text;
  const [selected, setSelected] = useState(0);
  const sheetRef = useRef<HTMLDivElement>(null);
  const active = findings[selected];

  useEffect(() => {
    if (!jump) return;
    const anchor = target;
    if (!anchor || typeof CSS === "undefined" || !CSS.escape) return;
    sheetRef.current
      ?.querySelector(`[data-anchor="${CSS.escape(anchor)}"]`)
      ?.scrollIntoView({ block: "center" });
    panel.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: "nearest" });
  }, [jump, target]);

  function go(index: number) {
    setSelected(index);
    setTarget(findings[index]?.blockId ?? "");
    setJump(n => n + 1);
  }

  function selectAnchor(anchor: string) {
    const index = findings.findIndex((finding) => finding.blockId === anchor);
    setSelected(index);
    setTarget(anchor);
  }

  return (
    <div className="review appear">
      <div className="review-topline">
        <div>
          <span className="eyebrow">Документ</span>
          <h2>{fileName}</h2>
          <p>{scope} · замечаний: {findings.length}</p>
        </div>
        <button className="text-button" onClick={() => {
          if (!Object.keys(edits).length || window.confirm("Закрыть документ и сбросить правки?")) onNew();
        }}>
          <Plus size={15} />
          Новый документ
        </button>
      </div>
      <ReviewTools {...source} edits={edits} reset={() => setEdits({})} />
      {unchecked.length > 0 && <details className="manual-review">
        <summary>Требуется ручная проверка · {unchecked.length}</summary>
        <ul>{unchecked.map((item, i) => <li key={i}>{item}</li>)}</ul>
      </details>}
      <div className="edit-row">
        {!!findings.length && <>
          <button aria-label="Предыдущее замечание" onClick={() => go(selected <= 0 ? findings.length - 1 : selected - 1)}>←</button>
          <span>{selected + 1} / {findings.length}</span>
          <button aria-label="Следующее замечание" onClick={() => go((selected + 1) % findings.length)}>→</button>
        </>}
        {original !== undefined && <label>Текст · {target}
          <input maxLength={20000} value={edits[target] ?? original} onChange={e => {
            const next = { ...edits, [target]: e.target.value };
            if (next[target] === original) delete next[target];
            setEdits(next);
          }} />
        </label>}
        {edits[target] !== undefined && <button onClick={() => {
          const next = {...edits};
          delete next[target];
          setEdits(next);
        }}>Отменить правку</button>}
      </div>
      <div className="review-panes">
        <div className="sheet-scroll" ref={sheetRef}>
          <article className="sheet" aria-label="Текст документа">
            {blocks.map((block) => (
              <SheetBlock
                key={block.id}
                block={block}
                findings={findings}
                edits={edits}
                activeId={target || active?.blockId || ""}
                onSelect={selectAnchor}
              />
            ))}
          </article>
        </div>
        <aside ref={panel} className="annotation-pane" aria-label="Замечания к документу">
          {findings.length === 0 ? (
            <p className="annotation-empty">В документе нет замечаний по правилам выбранного профиля.</p>
          ) : findings.map((finding, index) => (
            <button
              key={`${finding.ruleId}-${finding.blockId}-${index}`}
              className={`annotation ${index === selected ? "is-selected" : ""}`}
              aria-pressed={index === selected}
              onClick={() => go(index)}
            >
              <span>{finding.ruleId} · {finding.location} · {finding.category}</span>
              <strong>{finding.problem}</strong>
              {index === selected && (
                <>
                  <p>{finding.rule}</p>
                  <p>{finding.recommendation}</p>
                </>
              )}
            </button>
          ))}
        </aside>
      </div>
    </div>
  );
}

function SheetBlock({
  block, findings, activeId, onSelect, edits,
}: {
  edits: Record<string, string>;
  block: DocumentBlock;
  findings: CheckFinding[];
  activeId: string;
  onSelect: (anchor: string) => void;
}) {
  if (block.kind === "table") {
    const tableMarked = findings.some((finding) => finding.blockId === block.id);
    return (
      <table
        data-anchor={block.id}
        className={markClass(tableMarked, activeId === block.id)}
        onClick={tableMarked ? () => onSelect(block.id) : undefined}
      >
        <tbody>
          {block.rows.map((row) => (
            <tr key={row.map((cell) => cell.id).join()}>
              {row.map((cell) => {
                const marked = findings.some((finding) => finding.blockId === cell.id);
                return (
                  <td
                    key={cell.id}
                    data-anchor={cell.id}
                    className={markClass(marked, activeId === cell.id)}
                    onClick={(event) => {
                      event.stopPropagation();
                      onSelect(cell.id);
                    }}
                  >
                    {edits[cell.id] !== undefined ? <ins>{edits[cell.id]}</ins> : cell.text}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  const marked = findings.some((finding) => finding.blockId === block.id);
  const className = `sheet-${block.role} sheet-l${block.level} ${markClass(marked, activeId === block.id)}`;
  const content = edits[block.id] !== undefined ? <ins>{edits[block.id]}</ins> : block.runs.length > 0
    ? block.runs.map((run, index) => run.bold
      ? <strong key={index}>{run.text}</strong>
      : <span key={index}>{run.text}</span>)
    : block.text || "\u00a0";
  if (block.role === "heading") {
    return (
      <h3 data-anchor={block.id} className={className} onClick={() => onSelect(block.id)}>
        {content}
      </h3>
    );
  }
  return (
    <p data-anchor={block.id} className={className} onClick={() => onSelect(block.id)}>
      {content}
    </p>
  );
}

function markClass(marked: boolean, selected: boolean) {
  return `${marked ? "is-marked" : ""} ${selected ? "is-selected" : ""}`.trim();
}
