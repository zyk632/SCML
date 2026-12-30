export function formatNumber(value: number | null | undefined): string {
  return new Intl.NumberFormat("zh-CN").format(value || 0);
}

export function formatDateTime(value: string | null | undefined, full = false): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    ...(full ? { year: "numeric" as const } : {}),
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: full ? "2-digit" : undefined,
    hour12: false,
  }).format(date);
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`;
}

export function formatTokens(prompt: number, completion: number): string {
  return `${formatNumber(prompt)} / ${formatNumber(completion)}`;
}

export function shortId(value: string, head = 8, tail = 6): string {
  if (value.length <= head + tail + 1) return value;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function userNumber(userNo: number): string {
  return `U${String(userNo).padStart(3, "0")}`;
}

export function chatKind(chatId: string): string {
  if (chatId.startsWith("group:")) return "群聊";
  if (chatId.startsWith("c2c:")) return "私聊";
  return "会话";
}

export function totalTokens(stats: Record<string, unknown> | null | undefined): number {
  if (!stats) return 0;
  const direct = stats.today_tokens ?? stats.token_total ?? stats.total_tokens;
  if (typeof direct === "number") return direct;
  const prompt = stats.today_prompt_tokens;
  const completion = stats.today_completion_tokens;
  return (typeof prompt === "number" ? prompt : 0) + (typeof completion === "number" ? completion : 0);
}

export function blobSizeText(meta: Record<string, number>, name: string): string {
  const chars = meta[`${name}_chars`];
  const count = meta[`${name}_messages`] ?? meta[`${name}_hits`] ?? meta[`${name}_count`];
  const parts: string[] = [];
  if (typeof count === "number") parts.push(`${formatNumber(count)} 条`);
  if (typeof chars === "number") {
    parts.push(chars >= 10_000 ? `${(chars / 10_000).toFixed(1)} 万字符` : `${formatNumber(chars)} 字符`);
  }
  return parts.length ? parts.join(" · ") : "已采集，点击查看";
}
