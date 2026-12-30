import { Braces } from "lucide-react";
import { CopyButton } from "./ui";

export function JsonView({ value, emptyText = "这一块没有采集到数据" }: { value: unknown; emptyText?: string }) {
  if (value === null || value === undefined || value === "" || (Array.isArray(value) && value.length === 0)) {
    return <div className="inline-empty"><Braces size={17} />{emptyText}</div>;
  }
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <div className="json-view">
      <div className="json-toolbar"><span>原始内容</span><CopyButton text={text} /></div>
      <pre>{text}</pre>
    </div>
  );
}

export function PromptView({ value }: { value: unknown }) {
  if (!Array.isArray(value)) return <JsonView value={value} />;
  if (value.length === 0) return <JsonView value={value} />;
  return (
    <div className="prompt-blocks">
      <div className="json-toolbar"><span>{value.length} 条 messages · 按发送顺序</span><CopyButton text={JSON.stringify(value, null, 2)} label="复制全部" /></div>
      {value.map((item, index) => {
        const message = (item && typeof item === "object" ? item : {}) as Record<string, unknown>;
        const role = String(message.role || "unknown");
        const content = typeof message.content === "string" ? message.content : JSON.stringify(message.content ?? message, null, 2);
        return (
          <details className="prompt-block" key={index} open={index === value.length - 1}>
            <summary><span className={`role role-${role}`}>{role}</span><span>#{index + 1}</span><span>{content.length.toLocaleString("zh-CN")} 字符</span></summary>
            <pre>{content}</pre>
          </details>
        );
      })}
    </div>
  );
}
