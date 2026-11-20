import { useState } from "react";
import type { ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Trash2 } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { useSession } from "@/lib/session";
import { errorMessage } from "@/lib/utils";
import { Badge, Button, Card, Checkbox, Field, Input } from "@/ui/primitives";
import { PageHeader } from "@/ui/feedback";
import { ConfirmDialog } from "@/ui/modal";
import { useToast } from "@/ui/toast";
import {
  clearLlmCalls,
  debugKeys,
  fetchDebugExport,
  fetchLlmCalls,
  fetchSourceSwitch,
  setLlmCallsSwitch,
  setSourceSwitch,
} from "./debug-api";
import { buildExportFilename, downloadJson, summarizeBundle } from "./export-file";
import { LlmCallList } from "./llm-call-list";
import { WritePairs } from "./write-pairs";
import { WriteTrace } from "./write-trace";
import type { DebugExportFilters } from "./types";

const EXPORT_DESCRIPTION =
  "导出的文件包含：记忆正文、原始消息快照、同一 request_id 的模型 prompt 与返回、以及非调试用的 metadata。可直接交给 AI 分析抽取是否出错。";

function SwitchCard({
  title,
  description,
  enabled,
  ready,
  isAdmin,
  pending,
  onToggle,
  error,
  children,
}: {
  title: string;
  description: string;
  enabled: boolean;
  ready: boolean;
  isAdmin: boolean;
  pending: boolean;
  onToggle: () => void;
  error?: string;
  children?: ReactNode;
}) {
  return (
    <Card className="space-y-3 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <p className="text-sm font-medium text-ink">{title}</p>
          <p className="text-xs leading-5 text-ink-faint">{description}</p>
        </div>
        <Badge tone={error ? "danger" : enabled ? "ok" : "neutral"}>
          {error ? "读取失败" : ready ? (enabled ? "已开启" : "已关闭") : "读取中…"}
        </Badge>
      </div>
      {error ? <p className="text-xs text-danger">{error}</p> : null}
      <div className="flex flex-wrap items-center gap-2">
        {isAdmin ? (
          <Button
            variant={enabled ? "secondary" : "primary"}
            size="sm"
            loading={pending}
            disabled={!ready}
            onClick={onToggle}
          >
            {enabled ? "关闭" : "开启"}
          </Button>
        ) : (
          <span className="text-xs text-ink-faint">仅管理员可修改</span>
        )}
        {children}
      </div>
    </Card>
  );
}

export function DebugPage() {
  const { user, isAdmin } = useSession();
  const { success, error: toastError } = useToast();
  const queryClient = useQueryClient();

  const [userId, setUserId] = useState("");
  const [agentId, setAgentId] = useState("");
  const [runId, setRunId] = useState("");
  const [topK, setTopK] = useState("200");
  const [includeLlmCalls, setIncludeLlmCalls] = useState(true);
  const [clearOpen, setClearOpen] = useState(false);

  const [searchParams, setSearchParams] = useSearchParams();
  const traceRequestId = searchParams.get("request_id") ?? "";
  const submitTrace = (id: string) => {
    const next = new URLSearchParams(searchParams);
    if (id) next.set("request_id", id);
    else next.delete("request_id");
    setSearchParams(next, { replace: true });
    document
      .getElementById("write-trace")
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const scope = user?.memory_scope ?? "";
  const effectiveUserId = isAdmin ? userId.trim() : scope;

  const sourceQuery = useQuery({
    queryKey: debugKeys.sourceSwitch,
    queryFn: ({ signal }) => fetchSourceSwitch(signal),
  });

  const llmSwitchQuery = useQuery({
    queryKey: debugKeys.llmSwitch,
    queryFn: async ({ signal }) => (await fetchLlmCalls({ limit: 1 }, signal)).enabled,
  });

  const sourceToggle = useMutation({
    mutationFn: (enabled: boolean) => setSourceSwitch(enabled),
    onSuccess: (data) => {
      queryClient.setQueryData(debugKeys.sourceSwitch, data);
      success(data.enabled ? "已开启原始消息快照" : "已关闭原始消息快照");
    },
    onError: (error) => toastError(errorMessage(error, "切换原始消息快照失败")),
  });

  const llmToggle = useMutation({
    mutationFn: (enabled: boolean) => setLlmCallsSwitch(enabled),
    onSuccess: (data) => {
      queryClient.setQueryData(debugKeys.llmSwitch, data.enabled);
      success(data.enabled ? "已开启 LLM 调用记录" : "已关闭 LLM 调用记录");
    },
    onError: (error) => toastError(errorMessage(error, "切换 LLM 调用记录失败")),
  });

  const clearMutation = useMutation({
    mutationFn: () => clearLlmCalls(),
    onSuccess: async (data) => {
      setClearOpen(false);
      await queryClient.invalidateQueries({ queryKey: ["debug", "llm-calls"] });
      success(`已清空 ${data.deleted} 条记录`);
    },
    onError: (error) => toastError(errorMessage(error, "清空记录失败")),
  });

  const exportMutation = useMutation({
    mutationFn: (filters: DebugExportFilters) => fetchDebugExport(filters),
    onSuccess: (bundle, filters) => {
      downloadJson(bundle, buildExportFilename(filters));
      success(summarizeBundle(bundle));
    },
    onError: (error) => toastError(errorMessage(error, "导出失败")),
  });

  const sourceEnabled = sourceQuery.data?.enabled ?? false;
  const llmEnabled = llmSwitchQuery.data ?? false;

  const handleExport = () => {
    const trimmedTopK = topK.trim();
    const parsedTopK = Number(trimmedTopK);
    const topKValue =
      trimmedTopK === "" || !Number.isFinite(parsedTopK)
        ? 200
        : Math.min(1000, Math.max(1, Math.trunc(parsedTopK)));
    exportMutation.mutate({
      user_id: effectiveUserId || undefined,
      agent_id: agentId.trim() || undefined,
      run_id: runId.trim() || undefined,
      top_k: topKValue,
      include_llm_calls: includeLlmCalls,
    });
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="排查工具"
        title="调试"
        description={
          <div className="space-y-1">
            <p>
              这里的数据仅用于排查记忆抽取问题。开启开关后，新写入的记忆会附带原始对话与模型调用记录；关闭后不再产生新记录。记录可能包含用户对话原文，请仅用于调试并及时清空。
            </p>
            {!isAdmin && !scope ? (
              <p className="text-danger">
                当前账号未分配记忆范围，所有调试数据都无法读取或导出；请联系管理员分配 memory_scope。
              </p>
            ) : null}
            {!isAdmin ? (
              <p className="text-ink-faint">
                开关只能由管理员修改，你只能查看与导出自己范围内的数据。
              </p>
            ) : null}
          </div>
        }
      />

      <div className="grid gap-3 md:grid-cols-2">
        <SwitchCard
          title="原始消息快照"
          description="开启后，新写入的记忆会把本轮请求的原始 messages 随每条抽取出的记忆一起写进 metadata，方便回看记忆是从哪段原文抽出来的。"
          enabled={sourceEnabled}
          ready={!sourceQuery.isLoading && !sourceQuery.isError}
          isAdmin={isAdmin}
          pending={sourceToggle.isPending}
          onToggle={() => sourceToggle.mutate(!sourceEnabled)}
          error={
            sourceQuery.isError
              ? errorMessage(sourceQuery.error, "无法读取开关状态")
              : undefined
          }
        />
        <SwitchCard
          title="LLM 调用记录"
          description="开启后，每次 LLM chat 调用会把 prompt 与原始返回写进独立的调试表；只对自动抽取（infer 不为 false）的写入生效。"
          enabled={llmEnabled}
          ready={!llmSwitchQuery.isLoading && !llmSwitchQuery.isError}
          isAdmin={isAdmin}
          pending={llmToggle.isPending}
          onToggle={() => llmToggle.mutate(!llmEnabled)}
          error={
            llmSwitchQuery.isError
              ? errorMessage(llmSwitchQuery.error, "无法读取开关状态")
              : undefined
          }
        >
          {isAdmin ? (
            <Button
              variant="ghost"
              size="sm"
              className="ml-auto text-danger hover:bg-danger-soft"
              onClick={() => setClearOpen(true)}
            >
              <Trash2 className="size-3.5" />
              清空记录
            </Button>
          ) : null}
        </SwitchCard>
      </div>

      <WritePairs onTrace={submitTrace} />

      <Card className="space-y-4 p-4">
        <div className="space-y-1">
          <p className="text-sm font-medium text-ink">导出调试数据</p>
          <p className="text-xs leading-5 text-ink-faint">
            按需筛选要导出的记忆范围；不填任何标识时导出全部，普通用户会自动限定在自己的范围。
          </p>
        </div>

        <div className="grid gap-3 md:grid-cols-3">
          <Field
            label="user_id"
            hint={
              !isAdmin && !scope
                ? "当前账号未分配记忆范围"
                : isAdmin
                  ? "留空表示不按用户过滤"
                  : undefined
            }
          >
            <Input
              value={isAdmin ? userId : scope}
              disabled={!isAdmin}
              placeholder="例如 hermes-user-2"
              onChange={(event) => setUserId(event.target.value)}
            />
          </Field>
          <Field label="agent_id" hint="留空表示不按 agent 过滤">
            <Input
              value={agentId}
              placeholder="例如 openclaw-main"
              onChange={(event) => setAgentId(event.target.value)}
            />
          </Field>
          <Field label="run_id" hint="留空表示不按 run 过滤">
            <Input
              value={runId}
              placeholder="例如 run-2026-11-a"
              onChange={(event) => setRunId(event.target.value)}
            />
          </Field>
        </div>

        <div className="flex flex-wrap items-end gap-4">
          <label className="flex items-center gap-2 text-sm text-ink">
            <Checkbox
              checked={includeLlmCalls}
              onChange={(event) => setIncludeLlmCalls(event.target.checked)}
            />
            同时导出 LLM 调用记录
          </label>
          <Field label="最多导出条数" className="w-32">
            <Input
              type="number"
              min={1}
              max={1000}
              aria-label="最多导出条数"
              value={topK}
              onChange={(event) => setTopK(event.target.value)}
            />
          </Field>
          <Button variant="primary" loading={exportMutation.isPending} onClick={handleExport}>
            <Download className="size-4" />
            导出 JSON
          </Button>
        </div>

        <p className="text-xs leading-5 text-ink-faint">{EXPORT_DESCRIPTION}</p>
      </Card>

      <div id="write-trace">
        <WriteTrace requestId={traceRequestId} onSubmit={submitTrace} />
      </div>

      <LlmCallList onTrace={submitTrace} />

      <ConfirmDialog
        open={clearOpen}
        onClose={() => setClearOpen(false)}
        onConfirm={() => clearMutation.mutate()}
        title="清空全部 LLM 调用记录？"
        description="清空后无法恢复；这些记录只用于调试排查，不会影响记忆本身。"
        confirmLabel="清空记录"
        loading={clearMutation.isPending}
      />
    </div>
  );
}
