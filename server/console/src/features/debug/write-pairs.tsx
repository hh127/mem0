import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, RefreshCw } from "lucide-react";
import { useSession } from "@/lib/session";
import { cn, errorMessage, formatDateTime } from "@/lib/utils";
import { Badge, Button, Card, Checkbox, Input, Select } from "@/ui/primitives";
import { EmptyState } from "@/ui/feedback";
import { useToast } from "@/ui/toast";
import { debugKeys, exportDebugWrites, fetchDebugTrace, fetchDebugWrites } from "./debug-api";
import {
  buildWritesExportFilename,
  downloadJson,
  summarizeWritesBundle,
} from "./export-file";
import { MessagesBlock } from "./llm-call-list";
import type {
  DebugTraceCall,
  DebugTraceMemory,
  DebugWrite,
  DebugWriteSource,
} from "./types";

const LIMIT_OPTIONS = [20, 50, 100, 200];
const COMPACT_STORAGE_KEY = "mem0.debug.writes.compact";

function readCompactPreference(): boolean {
  try {
    return window.localStorage.getItem(COMPACT_STORAGE_KEY) !== "0";
  } catch {
    return true;
  }
}

function persistCompactPreference(compact: boolean) {
  try {
    window.localStorage.setItem(COMPACT_STORAGE_KEY, compact ? "1" : "0");
  } catch {
    return;
  }
}

function SourceBadge({ source }: { source: DebugWriteSource }) {
  if (source === "snapshot") return <Badge tone="accent">快照</Badge>;
  if (source === "llm_call") return <Badge tone="outline">调用记录</Badge>;
  return <Badge tone="ok">两者</Badge>;
}

interface MemoryRow {
  key: string;
  requestId: string;
  memory: DebugTraceMemory;
  categories: string[];
  event: string | null;
  capturedAt: string | null;
  source: DebugWriteSource;
  userId: string | null;
}

function flattenRows(writes: DebugWrite[]): MemoryRow[] {
  return writes.flatMap((write) =>
    write.memories.map((memory, index) => ({
      key: `${write.request_id}:${memory.id ?? memory.hash ?? index}`,
      requestId: write.request_id,
      memory,
      categories: memory.categories ?? [],
      event: memory.event ?? null,
      capturedAt: write.captured_at,
      source: write.source,
      userId: write.user_id,
    })),
  );
}

function MemoryRowItem({
  row,
  active,
  checked,
  compact,
  onSelect,
  onToggleChecked,
}: {
  row: MemoryRow;
  active: boolean;
  checked: boolean;
  compact: boolean;
  onSelect: () => void;
  onToggleChecked: () => void;
}) {
  const visibleCategories = row.categories.slice(0, 2);
  const extraCategoryCount = row.categories.length - visibleCategories.length;

  return (
    <div
      role="button"
      tabIndex={0}
      aria-pressed={active}
      className={cn(
        "cursor-pointer space-y-2 px-3 py-2.5 transition-colors",
        active
          ? "border-l-2 border-accent bg-accent-soft"
          : "border-l-2 border-transparent hover:bg-panel-2/40",
      )}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelect();
        }
      }}
    >
      <div className="flex items-start gap-2">
        <span
          className="mt-0.5 inline-flex"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <Checkbox
            aria-label={`选择 ${row.requestId}`}
            checked={checked}
            onChange={() => onToggleChecked()}
          />
        </span>
        <div className="min-w-0 flex-1 space-y-2">
          <p
            className={cn(
              "text-sm text-ink",
              compact ? "line-clamp-2" : "whitespace-pre-wrap",
            )}
          >
            {row.memory.memory || "—"}
          </p>

          <div className="flex flex-wrap items-center gap-2">
            {visibleCategories.map((category) => (
              <Badge key={category} tone="accent">
                {category}
              </Badge>
            ))}
            {extraCategoryCount > 0 ? (
              <Badge tone="accent">+{extraCategoryCount}</Badge>
            ) : null}
            {row.event ? <Badge tone="outline">{row.event}</Badge> : null}
            <SourceBadge source={row.source} />
          </div>

          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-faint">
            <span>{formatDateTime(row.capturedAt)}</span>
            <span className="min-w-0 truncate">user_id：{row.userId || "—"}</span>
            <span className="min-w-0 truncate font-mono">{row.requestId}</span>
          </div>
        </div>
      </div>
    </div>
  );
}

function TraceCallItem({ call }: { call: DebugTraceCall }) {
  return (
    <details className="rounded-lg border border-line bg-panel-2/40">
      <summary className="cursor-pointer select-none space-y-1 p-3 text-xs text-ink-soft marker:text-ink-faint">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium text-ink">{formatDateTime(call.created_at)}</span>
          <Badge tone="outline">{call.operation || "—"}</Badge>
          <span className="font-mono">{call.model_name || "—"}</span>
          {call.truncated ? <Badge tone="warn">已截断</Badge> : null}
        </div>
        <p className="text-[11px] text-ink-faint">
          prompt {call.prompt_chars ?? 0} 字符 / 返回 {call.response_chars ?? 0} 字符
        </p>
      </summary>
      <div className="space-y-3 border-t border-line p-3">
        <section className="space-y-1.5">
          <p className="text-xs font-medium text-ink">Prompt messages</p>
          <MessagesBlock messages={call.messages} />
        </section>
        <section className="space-y-1.5">
          <p className="text-xs font-medium text-ink">模型原始返回</p>
          {call.response ? (
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-panel-2/60 p-3 font-mono text-xs leading-5 text-ink-soft">
              {call.response}
            </pre>
          ) : (
            <p className="text-xs text-ink-faint">无返回内容</p>
          )}
        </section>
      </div>
    </details>
  );
}

function SelectedTrace({
  selectedRow,
  onTrace,
}: {
  selectedRow: MemoryRow | null;
  onTrace: (requestId: string) => void;
}) {
  const requestId = selectedRow?.requestId ?? "";
  const traceQuery = useQuery({
    queryKey: debugKeys.trace(requestId),
    queryFn: ({ signal }) => fetchDebugTrace(requestId, signal),
    enabled: Boolean(requestId),
  });

  const trace = traceQuery.data;
  const headerUserId = trace?.user_id ?? selectedRow?.userId ?? null;
  const headerCapturedAt = trace?.captured_at ?? selectedRow?.capturedAt ?? null;
  const headerSource = selectedRow?.source;
  const selectedMemoryId = selectedRow?.memory.id ?? null;
  const inputMessages = trace?.source_messages ?? [];

  return (
    <div className="md:sticky md:top-4">
      <div className="max-h-[70vh] overflow-auto rounded-lg border border-line">
        <div className="space-y-2 border-b border-line bg-panel-2/40 p-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 truncate font-mono text-xs text-ink">
              {requestId || "未选择记忆"}
            </span>
            {headerSource ? <SourceBadge source={headerSource} /> : null}
            <span className="text-[11px] text-ink-faint">
              {formatDateTime(headerCapturedAt)}
            </span>
            <span className="min-w-0 truncate text-[11px] text-ink-faint">
              user_id：{headerUserId || "—"}
            </span>
            {trace ? (
              <span className="text-[11px] text-ink-faint">
                本次调用 {trace.counts.llm_calls} 次 / 落库 {trace.counts.memories} 条
              </span>
            ) : null}
            <Button
              variant="secondary"
              size="sm"
              disabled={!requestId}
              onClick={() => onTrace(requestId)}
            >
              打开下方时间线
            </Button>
          </div>
        </div>

        {!selectedRow ? (
          <p className="p-4 text-sm text-ink-faint">
            选择左侧任意一条记忆，即可在这里查看它被写进库的完整过程。
          </p>
        ) : traceQuery.isLoading ? (
          <p className="p-4 text-sm text-ink-soft">正在读取过程…</p>
        ) : traceQuery.isError ? (
          <p className="m-3 rounded-lg border border-danger/30 bg-danger-soft/40 px-3 py-2 text-xs leading-5 text-ink">
            读取写入过程失败：{errorMessage(traceQuery.error, "未知错误")}
          </p>
        ) : trace && !trace.found ? (
          <p className="m-3 rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-xs leading-5 text-ink">
            没有找到这次写入的过程记录：写入时两个调试开关都未开启，或记录已被清空。左侧记忆本身仍然可见。
          </p>
        ) : trace ? (
          <div className="space-y-4 p-3">
            <section className="space-y-1.5">
              <p className="text-xs font-medium text-ink">
                输入消息（{inputMessages.length} 条）
              </p>
              {inputMessages.length > 0 ? (
                <MessagesBlock messages={trace.source_messages} />
              ) : (
                <p className="text-xs text-ink-faint">
                  未记录输入消息（写入时可能未开启原始消息快照）
                </p>
              )}
            </section>

            <section className="space-y-2">
              <p className="text-xs font-medium text-ink">
                模型调用（{trace.counts.llm_calls} 次）
              </p>
              {trace.llm_calls.length > 0 ? (
                <div className="space-y-2">
                  {trace.llm_calls.map((call, index) => (
                    <TraceCallItem
                      key={`${call.created_at ?? "call"}-${index}`}
                      call={call}
                    />
                  ))}
                </div>
              ) : (
                <p className="text-xs text-ink-faint">这次写入没有记录到模型调用。</p>
              )}
            </section>

            <section className="space-y-2">
              <p className="text-xs font-medium text-ink">
                本次落库记忆（{trace.counts.memories} 条）
              </p>
              {trace.memories.length > 0 ? (
                <div className="space-y-2">
                  {trace.memories.map((memory, index) => {
                    const isCurrent =
                      selectedMemoryId !== null && memory.id === selectedMemoryId;
                    return (
                      <div
                        key={memory.id ?? `${memory.hash ?? "memory"}-${index}`}
                        className={cn(
                          "space-y-1.5 rounded-lg border bg-panel-2/40 p-3",
                          isCurrent ? "border-accent" : "border-line",
                        )}
                      >
                        <div className="flex flex-wrap items-start gap-2">
                          <p className="min-w-0 flex-1 whitespace-pre-wrap text-sm text-ink">
                            {memory.memory || "—"}
                          </p>
                          {isCurrent ? <Badge tone="accent">当前</Badge> : null}
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          {(memory.categories ?? []).map((category) => (
                            <Badge key={category} tone="accent">
                              {category}
                            </Badge>
                          ))}
                          {memory.event ? (
                            <Badge tone="outline">{memory.event}</Badge>
                          ) : null}
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-ink-faint">
                  没有找到由这次写入产生的记忆（可能已被删除，或该次写入未落库）
                </p>
              )}
            </section>
          </div>
        ) : null}

        {trace?.notes ? (
          <p className="border-t border-line px-3 py-2 text-xs leading-5 text-ink-faint">
            {trace.notes}
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function WritePairs({ onTrace }: { onTrace: (requestId: string) => void }) {
  const { user, isAdmin } = useSession();
  const { success, error: toastError } = useToast();
  const queryClient = useQueryClient();

  const [userId, setUserId] = useState("");
  const [limit, setLimit] = useState(20);
  const [checked, setChecked] = useState<Set<string>>(() => new Set());
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [compact, setCompact] = useState<boolean>(readCompactPreference);

  useEffect(() => {
    persistCompactPreference(compact);
  }, [compact]);

  const scope = user?.memory_scope ?? "";
  const effectiveUserId = isAdmin ? userId.trim() || undefined : undefined;

  const params = { user_id: effectiveUserId, limit };
  const query = useQuery({
    queryKey: debugKeys.writes(params),
    queryFn: ({ signal }) => fetchDebugWrites(params, signal),
  });

  const writes = query.data?.writes ?? [];
  const rows = useMemo(() => flattenRows(writes), [writes]);
  const allSelected =
    rows.length > 0 && rows.every((row) => checked.has(row.key));
  const selectedRow = rows.find((row) => row.key === selectedKey) ?? null;
  const bothDisabled =
    query.data !== undefined &&
    !query.data.enabled.source_messages &&
    !query.data.enabled.llm_calls;

  useEffect(() => {
    if (rows.length === 0) {
      if (selectedKey !== null) setSelectedKey(null);
      return;
    }
    if (!selectedKey || !rows.some((row) => row.key === selectedKey)) {
      setSelectedKey(rows[0]?.key ?? null);
    }
  }, [rows, selectedKey]);

  const clearSelection = () => {
    setChecked(new Set());
    setSelectedKey(null);
  };

  const handleUserChange = (value: string) => {
    setUserId(value);
    clearSelection();
  };

  const handleLimitChange = (value: number) => {
    setLimit(value);
    clearSelection();
  };

  const toggleOne = (key: string) => {
    setChecked((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleAll = () => {
    if (allSelected) setChecked(new Set());
    else setChecked(new Set(rows.map((row) => row.key)));
  };

  const exportMutation = useMutation({
    mutationFn: (requestIds: string[]) =>
      exportDebugWrites({ request_ids: requestIds, include_llm_calls: true }),
    onSuccess: (bundle) => {
      downloadJson(bundle, buildWritesExportFilename(bundle.counts.writes));
      success(summarizeWritesBundle(bundle));
    },
    onError: (error) => toastError(errorMessage(error, "导出失败")),
  });

  const handleExport = () => {
    if (checked.size === 0) return;
    const requestIds = [
      ...new Set(rows.filter((row) => checked.has(row.key)).map((row) => row.requestId)),
    ];
    exportMutation.mutate(requestIds);
  };

  return (
    <Card className="space-y-3 p-4">
      <div className="space-y-1">
        <p className="text-sm font-medium text-ink">写入对照</p>
        <p className="text-xs leading-5 text-ink-faint">
          左侧列出这次筛选范围内的记忆，点一条即可在右侧查看它被写进库的完整过程（输入消息 → 模型调用 → 落库结果）。勾选后可批量导出。
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <label className="flex min-w-[12rem] flex-1 flex-col gap-1 text-xs text-ink-faint">
          user_id
          <Input
            aria-label="按 user_id 过滤写入"
            className="h-8 text-xs"
            placeholder={isAdmin ? "留空表示所有用户" : undefined}
            value={isAdmin ? userId : scope}
            disabled={!isAdmin}
            onChange={(event) => handleUserChange(event.target.value)}
          />
        </label>
        <label className="flex flex-col gap-1 text-xs text-ink-faint">
          条数
          <Select
            aria-label="写入条数上限"
            className="h-8 w-24 text-xs"
            value={String(limit)}
            onChange={(event) => handleLimitChange(Number(event.target.value))}
          >
            {LIMIT_OPTIONS.map((value) => (
              <option key={value} value={value}>
                最近 {value} 条
              </option>
            ))}
          </Select>
        </label>
        <div className="flex items-center gap-1" role="group" aria-label="展示密度">
          <Button
            variant={compact ? "primary" : "secondary"}
            size="sm"
            aria-pressed={compact}
            onClick={() => setCompact(true)}
          >
            紧凑
          </Button>
          <Button
            variant={compact ? "secondary" : "primary"}
            size="sm"
            aria-pressed={!compact}
            onClick={() => setCompact(false)}
          >
            标准
          </Button>
        </div>
        <span className="text-xs text-ink-faint">已选 {checked.size} 条</span>
        <Button
          variant="secondary"
          size="sm"
          disabled={rows.length === 0}
          onClick={toggleAll}
        >
          {allSelected ? "取消全选" : "全选"}
        </Button>
        <Button
          variant="primary"
          size="sm"
          disabled={checked.size === 0}
          loading={exportMutation.isPending}
          onClick={handleExport}
        >
          <Download className="size-4" />
          导出所选
        </Button>
        <Button
          variant="secondary"
          size="sm"
          onClick={() =>
            void queryClient.invalidateQueries({ queryKey: ["debug", "writes"] })
          }
          loading={query.isFetching && !query.isLoading}
        >
          <RefreshCw className={cn("size-3.5", query.isFetching && "animate-spin")} />
          刷新
        </Button>
      </div>

      {bothDisabled ? (
        <p className="rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-xs leading-5 text-ink">
          两个调试开关都关闭了，这里只会显示历史记录；开启后才能记录新的写入。
        </p>
      ) : null}

      {query.isLoading ? (
        <p className="px-1 py-6 text-sm text-ink-soft">正在读取写入记录…</p>
      ) : query.isError ? (
        <p className="rounded-lg border border-danger/30 bg-danger-soft/40 px-3 py-2 text-xs leading-5 text-ink">
          写入记录查询失败：{errorMessage(query.error, "未知错误")}
        </p>
      ) : writes.length === 0 ? (
        <EmptyState
          title="暂无写入记录"
          description="开启上面的调试开关后，新的写入才会被记录。"
        />
      ) : (
        <div className="grid gap-3 md:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
          <div className="max-h-[70vh] divide-y divide-line overflow-auto rounded-lg border border-line">
            {rows.length > 0 ? (
              rows.map((row) => (
                <MemoryRowItem
                  key={row.key}
                  row={row}
                  active={row.key === selectedKey}
                  checked={checked.has(row.key)}
                  compact={compact}
                  onSelect={() => setSelectedKey(row.key)}
                  onToggleChecked={() => toggleOne(row.key)}
                />
              ))
            ) : (
              <p className="px-3 py-6 text-sm text-ink-faint">
                这次筛选范围内没有落库记忆。
              </p>
            )}
          </div>

          <SelectedTrace selectedRow={selectedRow} onTrace={onTrace} />
        </div>
      )}
    </Card>
  );
}
