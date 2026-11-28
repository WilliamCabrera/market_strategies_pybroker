import { useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

/** Icono "i" con tooltip explicativo. */
export function InfoTip({ title, text }: { title?: string; text?: string }) {
  if (!text) return null;
  return (
    <HoverTip content={<>{title && <b>{title}</b>}{text}</>}>
      <span className="info" aria-label={text}>i</span>
    </HoverTip>
  );
}

/** Tooltip en portal con posición fija: no se corta dentro de tablas con scroll. */
export function HoverTip({ content, children }: { content: ReactNode; children: ReactNode }) {
  const [pos, setPos] = useState<{ x: number; y: number; above: boolean } | null>(null);
  const show = (e: React.SyntheticEvent) => {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const x = Math.min(Math.max(r.left + r.width / 2 - 150, 8), window.innerWidth - 308);
    const above = r.bottom + 140 > window.innerHeight;
    setPos({ x, y: above ? r.top - 8 : r.bottom + 8, above });
  };
  return (
    <span
      onMouseEnter={show}
      onMouseLeave={() => setPos(null)}
      onFocus={show}
      onBlur={() => setPos(null)}
      onClick={(e) => e.stopPropagation()}
      tabIndex={0}
      style={{ display: "inline-flex" }}
    >
      {children}
      {pos &&
        createPortal(
          <div className="tip" role="tooltip" style={{ left: pos.x, top: pos.y, transform: pos.above ? "translateY(-100%)" : undefined }}>
            {content}
          </div>,
          document.body,
        )}
    </span>
  );
}
