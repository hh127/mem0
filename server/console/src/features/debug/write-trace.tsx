import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy } from "lucide-react";
import { errorMessage, formatDateTime } from "@/lib/utils";
import { Badge, Button, Card, Input } from "@/ui/primitives";
import { useToast } from "@/ui/toast";
import { debugKeys, fetchDebugTrace } from "./debug-api";
import { MessagesBlock } from "./llm-call-list";
import type { DebugTraceCall } from "./types";

function TraceStep({
  index,
  title,
  aside,
  children,
}: {
  index: number;
  title: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="relative pl-10">
      <span className="absolute left-0 top-0 flex size-7 items-center justify-center rounded-full bg-accent-soft text-xs font-medium text-accent">
        {index}
      </span>
      <span
        aria-hidden="true"
        className="absolute left-3.5 top-8 h-[calc(100%-2rem)] border-l border-line"
      />
      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-ink">{title}</h3>
          {aside}
        </div>
        {children}
      </div>
    </section>
  );
}

function TraceCall({ call }: { call: DebugTraceCall }) {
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
          {call.prompt_chars ?? 0} 字符（{call.response_chars ?? 0} 字符）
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

export function WriteTrace({
  requestId,
  onSubmit,
}: {
  requestId: string;
  onSubmit: (requestId: string) => void;
}) {
  const { success, error: toastError } = useToast();
  const [draft, setDraft] = useState(requestId);

  useEffect(() => {
    setDraft(requestId);
  }, [requestId]);

  const query = useQuery({
    queryKey: debugKeys.trace(requestId),
    queryFn: ({ signal }) => fetchDebugTrace(requestId, signal),
    enabled: Boolean(requestId),
  });

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = draft.trim();
    if (!trimmed) return;
    onSubmit(trimmed);
  };

  const trace = query.data;

  const copyTrace = async () => {
    if (!trace) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(trace, null, 2));
      success("已复制完整调试 JSON");
    } catch {
      toastError("复制失败，请检查浏览器剪贴板权限，或手动选择文本复制");
    }
  };

  return (
    <Card className="space-y-4 p-4">
      <div className="space-y-1">
        <p className="text-sm font-medium text-ink">写入过程</p>
        <p className="text-xs leading-5 text-ink-faint">
          输入 request_id，或从下方的调用记录点「查看过程」
        </p>
      </div>

      <form className="flex flex-wrap items-center gap-2" onSubmit={handleSubmit}>
        <Input
          aria-label="request_id"
          className="max-w-xs flex-1"
          placeholder="输入 request_id 追踪一次写入"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
        <Button type="submit" variant="primary" size="sm" disabled={!draft.trim()}>
          追踪
        </Button>
      </form>

      {!requestId ? (
        <p className="text-sm text-ink-faint">尚未选择 request_id</p>
      ) : query.isLoading ? (
        <p className="text-sm text-ink-soft">正在读取写入过程…</p>
      ) : query.isError ? (
        <p className="rounded-lg border border-danger/30 bg-danger-soft/40 px-3 py-2 text-xs leading-5 text-ink">
          {errorMessage(query.error, "读取写入过程失败")}
        </p>
      ) : trace && !trace.found ? (
        <p className="rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-sm leading-6 text-ink">
          没有找到 request_id 为 <code className="font-mono">{requestId}</code> 的记录。可能原因：写入时两个调试开关未开启，或记录已被清空。
        </p>
      ) : trace ? (
        <div className="space-y-6">
          <TraceStep
            index={1}
            title="原始对话"
            aside={
              <span className="text-[11px] text-ink-faint">
                {formatDateTime(trace.captured_at)}
              </span>
            }
          >
            {Array.isArray(trace.source_messages) && trace.source_messages.length > 0 ? (
              <div className="space-y-2">
                {trace.source_messages.map((message, index) => (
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
            ) : (
              <p className="text-xs text-ink-faint">
                未记录（写入时可能未开启「原始消息快照」）
              </p>
            )}
          </TraceStep>

          <TraceStep index={2} title={`LLM 调用（${trace.counts.llm_calls} 次）`}>
            {trace.llm_calls.length > 0 ? (
              <div className="space-y-2">
                {trace.llm_calls.map((call, index) => (
                  <TraceCall key={`${call.created_at ?? "call"}-${index}`} call={call} />
                ))}
              </div>
            ) : (
              <p className="text-xs text-ink-faint">这次写入没有记录到模型调用。</p>
            )}
          </TraceStep>

          <TraceStep index={3} title={`落库记忆（${trace.counts.memories} 条）`}>
            {trace.memories.length > 0 ? (
              <div className="space-y-2">
                {trace.memories.map((memory, index) => (
                  <div
                    key={memory.id ?? `${memory.hash ?? "memory"}-${index}`}
                    className="space-y-1.5 rounded-lg border border-line bg-panel-2/40 p-3"
                  >
                    <p className="whitespace-pre-wrap text-sm text-ink">
                      {memory.memory || "—"}
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      {(memory.categories ?? []).map((category) => (
                        <Badge key={category} tone="accent">
                          {category}
                        </Badge>
                      ))}
                      {memory.event ? <Badge tone="outline">{memory.event}</Badge> : null}
                      <span className="font-mono text-[11px] text-ink-faint">
                        {memory.id || "—"}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-ink-faint">
                没有找到由这次写入产生的记忆（可能已被删除，或该次写入未落库）
              </p>
            )}
          </TraceStep>
        </div>
      ) : null}

      {trace?.notes ? (
        <p className="text-xs leading-5 text-ink-faint">{trace.notes}</p>
      ) : null}

      {trace ? (
        <div className="flex justify-end">
          <Button variant="secondary" size="sm" onClick={() => void copyTrace()}>
            <Copy className="size-3.5" />
            复制完整 JSON
          </Button>
        </div>
      ) : null}
    </Card>
  );
}
