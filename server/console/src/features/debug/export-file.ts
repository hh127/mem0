import type { DebugExportBundle, DebugWritesExportBundle } from "./types";

function sanitizeScope(value: string): string {
  const cleaned = value
    .replace(/[^A-Za-z0-9_-]/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
  return cleaned.slice(0, 40) || "all";
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/** 导出文件名共用的本地时间戳：yyyyMMdd-HHmmss。 */
function timestamp(now: Date): string {
  const date = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`;
  const time = `${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  return `${date}-${time}`;
}

/** 导出文件名：mem0-debug-<scope>-<yyyyMMdd-HHmmss>.json */
export function buildExportFilename(
  filters: { user_id?: string; agent_id?: string; run_id?: string },
  now: Date = new Date(),
): string {
  const scope = sanitizeScope(
    filters.user_id || filters.agent_id || filters.run_id || "all",
  );
  return `mem0-debug-${scope}-${timestamp(now)}.json`;
}

/** 写入对照导出文件名：mem0-debug-writes-<count>-<yyyyMMdd-HHmmss>.json */
export function buildWritesExportFilename(
  count: number,
  now: Date = new Date(),
): string {
  return `mem0-debug-writes-${count}-${timestamp(now)}.json`;
}

/** 触发浏览器下载一个 JSON Blob。 */
export function downloadJson(data: unknown, filename: string): void {
  const blob = new Blob([JSON.stringify(data, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

/** 统计摘要文案，用于导出后的 toast：「已导出 12 条记忆（3 条含原始快照，5 次模型调用）」。 */
export function summarizeBundle(bundle: DebugExportBundle): string {
  return `已导出 ${bundle.counts.memories} 条记忆（${bundle.counts.memories_with_snapshot} 条含原始快照，${bundle.counts.llm_calls} 次模型调用）`;
}

/** 写入对照导出摘要：「已导出 3 次写入 / 8 条记忆 / 6 次调用」。 */
export function summarizeWritesBundle(bundle: DebugWritesExportBundle): string {
  return `已导出 ${bundle.counts.writes} 次写入 / ${bundle.counts.memories} 条记忆 / ${bundle.counts.llm_calls} 次调用`;
}
