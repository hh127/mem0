import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, RefreshCw } from "lucide-react";
import { useSession } from "@/lib/session";
import { cn, errorMessage, formatDateTime } from "@/lib/utils";
import { Badge, Button, Card, Checkbox, Input, Select } from "@/ui/primitives";
import { EmptyState } from "@/ui/feedback";
import { useToast } from "@/ui/toast";
import { debugKeys, exportDebugWrites, fetchDebugWrites } from "./debug-api";
import {
  buildWritesExportFilename,
  downloadJson,
  summarizeWritesBundle,
} from "./export-file";
import { MessagesBlock } from "./llm-call-list";
import type { DebugWrite } from "./types";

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

function SourceBadge({ source }: { source: DebugWrite["source"] }) {
  if (source === "snapshot") return <Badge tone="accent">快照</Badge>;
  if (source === "llm_call") return <Badge tone="outline">调用记录</Badge>;
  return <Badge tone="ok">两者</Badge>;
}

function WritePairItem({
  write,
  selected,
  compact,
  expanded,
  onToggle,
  onToggleExpanded,
  onTrace,
}: {
  write: DebugWrite;
  selected: boolean;
  compact: boolean;
  expanded: boolean;
  onToggle: () => void;
  onToggleExpanded: () => void;
  onTrace: (requestId: string) => void;
}) {
  const collapsed = compact && !expanded;

  return (
    <details open className="group px-3 py-2">
      <summary className="cursor-pointer select-none space-y-1 text-xs text-ink-soft marker:text-ink-faint">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex" onClick={(event) => event.stopPropagation()}>
            <Checkbox
              aria-label={`选择 ${write.request_id}`}
              checked={selected}
              onChange={() => onToggle()}
            />
          </span>
          <span className="font-mono text-ink">{write.request_id}</span>
          <span className="text-ink-faint">{formatDateTime(write.captured_at)}</span>
          <SourceBadge source={write.source} />
          <span className="text-ink-faint">记忆 {write.memories.length} 条</span>
          <span className="text-ink-faint">调用 {write.llm_call_count} 次</span>
          {write.input_truncated ? <Badge tone="warn">输入已截断</Badge> : null}
          <Button
            variant="secondary"
            size="sm"
            onClick={(event) => {
              event.preventDefault();
              event.stopPropagation();
              onTrace(write.request_id);
            }}
          >
            查看时间线
          </Button>
          {compact ? (
            <Button
              variant="secondary"
              size="sm"
              aria-expanded={expanded}
              onClick={(event) => {
                event.preventDefault();
                event.stopPropagation();
                onToggleExpanded();
              }}
            >
              {expanded ? "收起" : "展开全文"}
            </Button>
          ) : null}
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-ink-faint">
          <span>user_id：{write.user_id || "—"}</span>
          <span>消息数：{write.message_count}</span>
        </div>
      </summary>

      <div className="mt-3 grid gap-3 border-t border-line pt-3 md:grid-cols-2">
        <section className="space-y-1.5">
          <p className="text-xs font-medium text-ink">
            输入消息（{write.message_count} 条）
          </p>
          {write.input_messages.length > 0 ? (
            collapsed ? (
              <div className="space-y-2">
                {write.input_messages.map((message, index) => (
                  <div key={index} className="space-y-1">
                    <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">
                      {message.role || "unknown"}
                    </p>
                    <p className="line-clamp-6 whitespace-pre-wrap break-words rounded-lg border border-line bg-panel-2/60 p-3 font-mono text-xs leading-5 text-ink-soft">
                      {message.content}
                    </p>
                  </div>
                ))}
              </div>
            ) : (
              <div className="max-h-80 overflow-auto pr-1">
                <MessagesBlock messages={write.input_messages} />
              </div>
            )
          ) : (
            <p className="text-xs text-ink-faint">未记录输入消息</p>
          )}
        </section>

        <section className="space-y-1.5">
          <p className="text-xs font-medium text-ink">
            输出记忆（{write.memories.length} 条）
          </p>
          {write.memories.length > 0 ? (
            <div className="space-y-2">
              {write.memories.map((memory, index) => (
                <div
                  key={memory.id ?? `${memory.hash ?? "memory"}-${index}`}
                  className="space-y-1.5 rounded-lg border border-line bg-panel-2/40 p-3"
                >
                  <p
                    className={cn(
                      "whitespace-pre-wrap text-sm text-ink",
                      collapsed && "line-clamp-3",
                    )}
                  >
                    {memory.memory || "—"}
                  </p>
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
              ))}
            </div>
          ) : (
            <p className="text-xs text-ink-faint">这次写入没有落库记忆</p>
          )}
        </section>
      </div>
    </details>
  );
}

export function WritePairs({ onTrace }: { onTrace: (requestId: string) => void }) {
  const { user, isAdmin } = useSession();
  const { success, error: toastError } = useToast();
  const queryClient = useQueryClient();

  const [userId, setUserId] = useState("");
  const [limit, setLimit] = useState(20);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [compact, setCompact] = useState<boolean>(readCompactPreference);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());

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
  const allSelected =
    writes.length > 0 && writes.every((write) => selected.has(write.request_id));
  const bothDisabled =
    query.data !== undefined &&
    !query.data.enabled.source_messages &&
    !query.data.enabled.llm_calls;

  const clearSelection = () => setSelected(new Set());

  const handleUserChange = (value: string) => {
    setUserId(value);
    clearSelection();
  };

  const handleLimitChange = (value: number) => {
    setLimit(value);
    clearSelection();
  };

  const toggleOne = (requestId: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(requestId)) next.delete(requestId);
      else next.add(requestId);
      return next;
    });
  };

  const toggleAll = () => {
    if (allSelected) clearSelection();
    else setSelected(new Set(writes.map((write) => write.request_id)));
  };

  const toggleExpanded = (requestId: string) => {
    setExpandedIds((current) => {
      const next = new Set(current);
      if (next.has(requestId)) next.delete(requestId);
      else next.add(requestId);
      return next;
    });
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
    if (selected.size === 0) return;
    exportMutation.mutate([...selected]);
  };

  return (
    <Card className="space-y-3 p-4">
      <div className="space-y-1">
        <p className="text-sm font-medium text-ink">写入对照</p>
        <p className="text-xs leading-5 text-ink-faint">
          按 request_id 把每次写入聚合成「输入消息 → 输出记忆」。只开快照、只开调用记录都能列出；两者都有时标记为「两者」。每条默认展开，点标题可收起；紧凑模式下长内容折叠为几行，可展开全文。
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
        <span className="text-xs text-ink-faint">已选 {selected.size} 条</span>
        <Button
          variant="secondary"
          size="sm"
          disabled={writes.length === 0}
          onClick={toggleAll}
        >
          {allSelected ? "取消全选" : "全选"}
        </Button>
        <Button
          variant="primary"
          size="sm"
          disabled={selected.size === 0}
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
        <div className="divide-y divide-line rounded-lg border border-line">
          {writes.map((write) => (
            <WritePairItem
              key={write.request_id}
              write={write}
              selected={selected.has(write.request_id)}
              compact={compact}
              expanded={expandedIds.has(write.request_id)}
              onToggle={() => toggleOne(write.request_id)}
              onToggleExpanded={() => toggleExpanded(write.request_id)}
              onTrace={onTrace}
            />
          ))}
        </div>
      )}
    </Card>
  );
}
