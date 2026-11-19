import { describe, expect, it } from "vitest";
import { buildExportFilename, summarizeBundle } from "./export-file";
import type { DebugExportBundle } from "./types";

describe("buildExportFilename", () => {
  it("优先使用 user_id，其次 agent_id，再次 run_id", () => {
    expect(
      buildExportFilename(
        { user_id: "hermes-user-2", agent_id: "agent-a", run_id: "run-a" },
        new Date(2026, 10, 18, 9, 5, 3),
      ),
    ).toBe("mem0-debug-hermes-user-2-20261118-090503.json");

    expect(
      buildExportFilename(
        { agent_id: "agent-a", run_id: "run-a" },
        new Date(2026, 10, 18, 9, 5, 3),
      ),
    ).toBe("mem0-debug-agent-a-20261118-090503.json");

    expect(
      buildExportFilename({ run_id: "run-a" }, new Date(2026, 10, 18, 9, 5, 3)),
    ).toBe("mem0-debug-run-a-20261118-090503.json");
  });

  it("没有过滤条件时使用 all", () => {
    expect(buildExportFilename({}, new Date(2026, 10, 18, 9, 5, 3))).toBe(
      "mem0-debug-all-20261118-090503.json",
    );
  });

  it("清理非法字符、合并连续连字符并去掉首尾连字符", () => {
    expect(
      buildExportFilename(
        { user_id: "  a/b c..d--e  " },
        new Date(2026, 10, 18, 9, 5, 3),
      ),
    ).toBe("mem0-debug-a-b-c-d-e-20261118-090503.json");

    expect(
      buildExportFilename({ user_id: "///" }, new Date(2026, 10, 18, 9, 5, 3)),
    ).toBe("mem0-debug-all-20261118-090503.json");
  });

  it("scope 超过 40 字符时截断", () => {
    const filename = buildExportFilename(
      { user_id: "a".repeat(60) },
      new Date(2026, 10, 18, 9, 5, 3),
    );
    expect(filename).toBe(`mem0-debug-${"a".repeat(40)}-20261118-090503.json`);
  });

  it("使用本地时间并补零", () => {
    const filename = buildExportFilename(
      { user_id: "u1" },
      new Date(2026, 10, 18, 9, 5, 3),
    );
    expect(filename).toContain("20261118-090503");
  });
});

describe("summarizeBundle", () => {
  it("输出记忆数、快照数与调用次数", () => {
    const bundle: DebugExportBundle = {
      exported_at: "2026-11-18T00:00:00+00:00",
      source: "mem0-console",
      notes: "notes",
      filters: { user_id: null, agent_id: null, run_id: null },
      counts: { memories: 12, memories_with_snapshot: 3, llm_calls: 5 },
      memories: [],
    };

    const summary = summarizeBundle(bundle);
    expect(summary).toContain("12");
    expect(summary).toContain("3");
    expect(summary).toContain("5");
    expect(summary).toContain("条记忆");
    expect(summary).toContain("含原始快照");
    expect(summary).toContain("次模型调用");
  });
});
