import type { ButtonHTMLAttributes, ReactNode } from "react";
import { Check, Copy, LoaderCircle } from "lucide-react";
import { useState } from "react";

export type Tone = "neutral" | "success" | "warning" | "danger" | "info" | "purple";

export function Button({
  variant = "secondary",
  size = "md",
  loading = false,
  children,
  disabled,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md";
  loading?: boolean;
}) {
  return (
    <button className={`button button-${variant} button-${size}`} disabled={disabled || loading} {...props}>
      {loading ? <LoaderCircle size={15} className="spin" /> : null}
      {children}
    </button>
  );
}

export function Badge({ children, tone = "neutral", dot = false }: { children: ReactNode; tone?: Tone; dot?: boolean }) {
  return <span className={`badge badge-${tone}`}>{dot ? <i className="badge-dot" /> : null}{children}</span>;
}

export function Panel({
  title,
  subtitle,
  actions,
  children,
  className = "",
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      {title || actions ? (
        <header className="panel-header">
          <div>{title ? <h2>{title}</h2> : null}{subtitle ? <p>{subtitle}</p> : null}</div>
          {actions ? <div className="panel-actions">{actions}</div> : null}
        </header>
      ) : null}
      {children}
    </section>
  );
}

export function CopyButton({ text, label = "复制" }: { text: string; label?: string }) {
  const [state, setState] = useState<"idle" | "done" | "error">("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setState("done");
    } catch {
      setState("error");
    }
    window.setTimeout(() => setState("idle"), 1600);
  }
  return (
    <Button size="sm" variant="ghost" onClick={copy} title={state === "error" ? "复制失败，请手动选择文本" : label}>
      {state === "done" ? <Check size={14} /> : <Copy size={14} />}
      {state === "done" ? "已复制" : state === "error" ? "复制失败" : label}
    </Button>
  );
}

export function KeyValue({ label, value, mono = false }: { label: ReactNode; value: ReactNode; mono?: boolean }) {
  return <div className="key-value"><dt>{label}</dt><dd className={mono ? "mono" : ""}>{value ?? "—"}</dd></div>;
}

export function SkeletonRows({ count = 5 }: { count?: number }) {
  return <div className="skeleton-list" aria-label="正在加载">{Array.from({ length: count }, (_, index) => <div className="skeleton-row" key={index} />)}</div>;
}
