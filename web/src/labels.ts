export const TRACE_STATUS: Record<string, string> = {
  ok: "完成",
  succeeded: "成功",
  failed: "失败",
  error: "错误",
  running: "处理中",
  partial: "不完整",
};

export const OP_STATUS: Record<string, string> = {
  queued: "排队中",
  running: "执行中",
  waiting_confirmation: "待确认",
  succeeded: "成功",
  failed: "失败",
  cancelled: "已取消",
  timed_out: "已超时",
  interrupted: "已中断",
};

export const ROUTE_SIGNAL: Record<string, string> = {
  entity: "实体命中",
  referent: "指代延续",
  continuity: "上下文延续",
  clarify: "需要澄清",
  heap_confirm: "堆区确认",
  new: "新话题",
  reuse: "沿用话题",
};

export const PROFILE_SECTIONS: Record<string, string> = {
  identity: "身份与关系",
  preference: "偏好与习惯",
  context: "当前关注",
};

export const BLOB_LABELS: Record<string, string> = {
  prompt: "提示词",
  retrieval: "检索命中",
  working_set: "工作集",
  config: "配置快照",
  trim: "裁剪过程",
  bubbles: "回复气泡",
};

export function labelOf(map: Record<string, string>, value: string | null | undefined, fallback = "未记录"): string {
  if (!value) return fallback;
  return map[value] || value;
}
