import { describe, expect, it } from "vitest";
import { blobSizeText, chatKind, formatDuration, shortId, totalTokens, userNumber } from "./format";

describe("format", () => {
  it("稳定生成人读用户序号", () => {
    expect(userNumber(3)).toBe("U003");
    expect(userNumber(128)).toBe("U128");
  });

  it("区分私聊、群聊和未知会话", () => {
    expect(chatKind("c2c:ABC")).toBe("私聊");
    expect(chatKind("group:ABC")).toBe("群聊");
    expect(chatKind("other")).toBe("会话");
  });

  it("长 ID 只保留首尾", () => {
    expect(shortId("1234567890abcdef", 4, 4)).toBe("1234…cdef");
    expect(shortId("short", 4, 4)).toBe("short");
  });

  it("耗时格式覆盖毫秒、秒和分钟", () => {
    expect(formatDuration(500)).toBe("500 ms");
    expect(formatDuration(2500)).toBe("2.5 s");
    expect(formatDuration(125_000)).toBe("2m 5s");
  });

  it("能从状态统计里提取 token 总数", () => {
    expect(totalTokens({ today_tokens: 12 })).toBe(12);
    expect(totalTokens({ today_prompt_tokens: 8, today_completion_tokens: 4 })).toBe(12);
    expect(totalTokens(null)).toBe(0);
  });

  it("blob 元信息优先显示条数和字符数", () => {
    expect(blobSizeText({ prompt_messages: 3, prompt_chars: 1200 }, "prompt")).toBe("3 条 · 1,200 字符");
    expect(blobSizeText({}, "config")).toBe("已采集，点击查看");
  });
});
