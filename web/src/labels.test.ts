import { describe, expect, it } from "vitest";
import { labelOf, PROFILE_SECTIONS, TRACE_STATUS } from "./labels";

describe("labels", () => {
  it("已知枚举显示中文", () => {
    expect(labelOf(TRACE_STATUS, "ok")).toBe("完成");
    expect(labelOf(PROFILE_SECTIONS, "identity")).toBe("身份与关系");
  });

  it("未知枚举原样透传，不误映射", () => {
    expect(labelOf(TRACE_STATUS, "future_status")).toBe("future_status");
  });

  it("空值显示明确的未记录", () => {
    expect(labelOf(TRACE_STATUS, "")).toBe("未记录");
  });
});
