import { useEffect, useRef, useState } from "react";
import { Plus } from "lucide-react";
import type { CheckFinding, DocumentBlock } from "./api/results";

type Props = {
  fileName: string;
  scope: string;
  findings: CheckFinding[];
  blocks: DocumentBlock[];
  unchecked: string[];
  onNew: () => void;
};

export function DocumentReview({ fileName, scope, findings, blocks, unchecked, onNew }: Props) {
  const [selected, setSelected] = useState(0);
  const sheetRef = useRef<HTMLDivElement>(null);
  const active = findings[selected];

  useEffect(() => {
    const anchor = active?.blockId;
    if (!anchor || typeof CSS === "undefined" || !CSS.escape) return;
    sheetRef.current
      ?.querySelector(`[data-anchor="${CSS.escape(anchor)}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [active]);

  function selectAnchor(anchor: string) {
    const index = findings.findIndex((finding) => finding.blockId === anchor);
    if (index >= 0) setSelected(index);
  }

  return (
    <div className="review appear">
      <div className="review-topline">
        <div>
          <span className="eyebrow">Документ</span>
          <h2>{fileName}</h2>
          <p>{scope} · замечаний: {findings.length}</p>
        </div>
        <button className="text-button" onClick={onNew}>
          <Plus size={15} />
          Новый документ
        </button>
      </div>
      {unchecked.length > 0 && (
        <div className="partial-notice">
          <div>
            <strong>Частичный результат</strong>
            <ul>{unchecked.map((item) => <li key={item}>{item}</li>)}</ul>
          </div>
        </div>
      )}
      <div className="review-panes">
        <div className="sheet-scroll" ref={sheetRef}>
          <article className="sheet" aria-label="Текст документа">
            {blocks.map((block) => (
              <SheetBlock
                key={block.id}
                block={block}
                findings={findings}
                activeId={active?.blockId ?? ""}
                onSelect={selectAnchor}
              />
            ))}
          </article>
        </div>
        <aside className="annotation-pane" aria-label="Замечания к документу">
          {findings.length === 0 ? (
            <p className="annotation-empty">В документе нет замечаний по правилам выбранного профиля.</p>
          ) : findings.map((finding, index) => (
            <button
              key={`${finding.ruleId}-${finding.blockId}-${index}`}
              className={`annotation ${index === selected ? "is-selected" : ""}`}
              aria-pressed={index === selected}
              onClick={() => setSelected(index)}
            >
              <span>{finding.ruleId} · {finding.location}</span>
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
  block, findings, activeId, onSelect,
}: {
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
                    onClick={marked ? (event) => {
                      event.stopPropagation();
                      onSelect(cell.id);
                    } : undefined}
                  >
                    {cell.text}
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
  const content = block.runs.length > 0
    ? block.runs.map((run, index) => run.bold
      ? <strong key={index}>{run.text}</strong>
      : <span key={index}>{run.text}</span>)
    : block.text || "\u00a0";
  if (block.role === "heading") {
    return (
      <h3 data-anchor={block.id} className={className} onClick={marked ? () => onSelect(block.id) : undefined}>
        {content}
      </h3>
    );
  }
  return (
    <p data-anchor={block.id} className={className} onClick={marked ? () => onSelect(block.id) : undefined}>
      {content}
    </p>
  );
}

function markClass(marked: boolean, selected: boolean) {
  return `${marked ? "is-marked" : ""} ${selected ? "is-selected" : ""}`.trim();
}
