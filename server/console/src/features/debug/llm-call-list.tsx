import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, RefreshCw } from "lucide-react";
import { cn, errorMessage, formatDateTime } from "@/lib/utils";
import { Badge, Button, Card, Input, Select } from "@/ui/primitives";
import { EmptyState } from "@/ui/feedback";
import { useToast } from "@/ui/toast";
import { debugKeys, fetchLlmCalls } from "./debug-api";
import type { DebugLlmCall } from "./types";

const OPERATION_OPTIONS = [
  { value: "", label: "全部操作" },
  { value: "add", label: "add" },
  { value: "search", label: "search" },
  { value: "update", label: "update" },
];

const LIMIT_OPTIONS = [20, 50, 100, 200];

export function MessagesBlock({ messages }: { messages: DebugLlmCall["messages"] }) {
  if (typeof messages === "string") {
    if (!messages) return <p className="text-xs text-ink-faint">无消息</p>;
    return (
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-panel-2/60 p-3 font-mono text-xs leading-5 text-ink-soft">
        {messages}
      </pre>
    );
  }
  if (!Array.isArray(messages) || messages.length === 0) {
    return <p className="text-xs text-ink-faint">无消息</p>;
  }
  return (
    <div className="space-y-2">
      {messages.map((message, index) => (
        <div key={index} className="space-y-1">
          <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">
            {message.role || "unknown"}
          </p>
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-panel-2/60 p-3 font-mono text-xs leading-5 text-ink-soft">
            {message.content}
          </pre>
        </div>
      ))}
    </div>
  );
}

function CallItem({
  call,
  onTrace,
}: {
  call: DebugLlmCall;
  onTrace?: (requestId: string) => void;
}) {
  const { success, error: toastError } = useToast();
  const requestId = call.request_id;

  const copyCall = async () => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(call, null, 2));
      success("已复制该条调用的 JSON");
    } catch {
      toastError("复制失败，请检查浏览器剪贴板权限，或手动选择文本复制");
    }
  };

  return (
    <div className="flex items-start gap-3 p-3">
      <details className="min-w-0 flex-1">
        <summary className="cursor-pointer select-none space-y-1 text-xs text-ink-soft marker:text-ink-faint">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink">{formatDateTime(call.created_at)}</span>
            <Badge tone="outline">{call.operation || "—"}</Badge>
            <span className="font-mono">{call.model_name || "—"}</span>
            {call.truncated ? <Badge tone="warn">已截断</Badge> : null}
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-ink-faint">
            <span>request_id：{call.request_id || "—"}</span>
            <span>user_id：{call.user_id || "—"}</span>
            <span>消息数：{call.message_count ?? 0}</span>
          </div>
        </summary>
        <div className="mt-3 space-y-4 border-t border-line pt-3">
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
      <div className="flex items-center gap-1">
        {requestId && onTrace ? (
          <Button variant="secondary" size="sm" onClick={() => onTrace(requestId)}>
            查看过程
          </Button>
        ) : null}
        <Button variant="ghost" size="sm" onClick={() => void copyCall()}>
          <Copy className="size-3.5" />
          复制 JSON
        </Button>
      </div>
    </div>
  );
}

export function LlmCallList({ onTrace }: { onTrace?: (requestId: string) => void }) {
  const [requestId, setRequestId] = useState("");
  const [operation, setOperation] = useState("");
  const [limit, setLimit] = useState(20);

  const params = {
    request_id: requestId.trim() || undefined,
    operation: operation || undefined,
    limit,
  };

  const query = useQuery({
    queryKey: debugKeys.llmCalls(params),
    queryFn: ({ signal }) => fetchLlmCalls(params, signal),
  });

  const calls = query.data?.results ?? [];
  const degradedError = query.data?.error;

  return (
    <Card className="space-y-3 p-4">
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex min-w-[12rem] flex-1 flex-col gap-1 text-xs text-ink-faint">
          request_id
          <Input
            aria-label="按 request_id 过滤"
            className="h-8 text-xs"
            placeholder="按 request_id 精确过滤"
            value={requestId}
            onChange={(event) => setRequestId(event.target.value)}
          />
        </label>
        <label className="flex flex-col gap-1 text-xs text-ink-faint">
          操作
          <Select
            aria-label="按操作过滤"
            className="h-8 w-32 text-xs"
            value={operation}
            onChange={(event) => setOperation(event.target.value)}
          >
            {OPERATION_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </Select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-ink-faint">
          条数
          <Select
            aria-label="条数上限"
            className="h-8 w-24 text-xs"
            value={String(limit)}
            onChange={(event) => setLimit(Number(event.target.value))}
          >
            {LIMIT_OPTIONS.map((value) => (
              <option key={value} value={value}>
                最近 {value} 条
              </option>
            ))}
          </Select>
        </label>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void query.refetch()}
          loading={query.isFetching && !query.isLoading}
        >
          <RefreshCw className={cn("size-3.5", query.isFetching && "animate-spin")} />
          刷新
        </Button>
      </div>

      {degradedError ? (
        <p className="rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-xs leading-5 text-ink">
          记录查询失败：{degradedError}
        </p>
      ) : null}

      {query.isLoading ? (
        <p className="px-1 py-6 text-sm text-ink-soft">正在读取调用记录…</p>
      ) : query.isError ? (
        <p className="rounded-lg border border-danger/30 bg-danger-soft/40 px-3 py-2 text-xs leading-5 text-ink">
          记录查询失败：{errorMessage(query.error, "未知错误")}
        </p>
      ) : calls.length === 0 ? (
        <EmptyState
          title="暂无调用记录"
          description="开启上面的「LLM 调用记录」开关后，新的模型调用才会被记录。"
        />
      ) : (
        <div className="divide-y divide-line rounded-lg border border-line">
          {calls.map((call, index) => (
            <CallItem
              key={call.id ?? `${call.request_id ?? "call"}-${index}`}
              call={call}
              onTrace={onTrace}
            />
          ))}
        </div>
      )}
    </Card>
  );
}
