import { useEffect, type ReactNode } from "react";
import { X } from "lucide-react";
import { Button } from "./ui";

function useDismiss(onClose: () => void) {
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [onClose]);
}

export function Modal({ title, description, children, onClose, width = "560px" }: {
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  onClose: () => void;
  width?: string;
}) {
  useDismiss(onClose);
  return (
    <div className="overlay" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" style={{ maxWidth: width }}>
        <header className="overlay-header"><div><h2>{title}</h2>{description ? <p>{description}</p> : null}</div><Button variant="ghost" onClick={onClose} aria-label="关闭"><X size={18} /></Button></header>
        {children}
      </div>
    </div>
  );
}

export function Drawer({ title, subtitle, children, onClose, wide = false }: {
  title: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
}) {
  useDismiss(onClose);
  return (
    <div className="overlay drawer-overlay" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <aside className={`drawer ${wide ? "drawer-wide" : ""}`} role="dialog" aria-modal="true">
        <header className="overlay-header"><div><h2>{title}</h2>{subtitle ? <p>{subtitle}</p> : null}</div><Button variant="ghost" onClick={onClose} aria-label="关闭"><X size={18} /></Button></header>
        <div className="drawer-body">{children}</div>
      </aside>
    </div>
  );
}
