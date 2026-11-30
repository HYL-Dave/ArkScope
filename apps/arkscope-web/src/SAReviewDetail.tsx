import { useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useOverlayFocus } from "./ui/useOverlayFocus";

export function SAReviewDetail({ title, onClose, children, expanded=false }: { title: string; onClose: () => void; children: ReactNode; expanded?:boolean }) {
  const container = useRef<HTMLDivElement>(null);
  useOverlayFocus({ open: true, containerRef: container, onEscape: onClose });
  return createPortal(<div className="ui-overlay-backdrop sa-review-backdrop sa-review-detail-backdrop">
    <div ref={container} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1} className={"sa-review-panel sa-review-detail"+(expanded?" news-reader-expanded":"")}>
      {children}
    </div>
  </div>, document.body);
}
