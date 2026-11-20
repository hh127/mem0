import { api } from "@/lib/api";
import type {
  DebugExportBundle,
  DebugExportFilters,
  DebugLlmCallsResponse,
  DebugSwitchState,
  DebugTrace,
  DebugWritesExportBundle,
  DebugWritesParams,
  DebugWritesResponse,
} from "./types";

export const debugKeys = {
  sourceSwitch: ["debug", "source-messages"] as const,
  llmSwitch: ["debug", "llm-calls", "switch"] as const,
  llmCalls: (params: { request_id?: string; operation?: string; limit?: number }) =>
    [
      "debug",
      "llm-calls",
      "list",
      params.request_id ?? "",
      params.operation ?? "",
      params.limit ?? 20,
    ] as const,
  trace: (requestId: string) => ["debug", "trace", requestId] as const,
  writes: (params: DebugWritesParams) =>
    ["debug", "writes", params.user_id ?? "", params.limit] as const,
};

export function fetchSourceSwitch(signal?: AbortSignal): Promise<DebugSwitchState> {
  return api.get<DebugSwitchState>("/debug/source-messages", undefined, signal);
}

export function setSourceSwitch(enabled: boolean): Promise<DebugSwitchState> {
  return api.post<DebugSwitchState>("/debug/source-messages", { enabled });
}

export function fetchLlmCalls(
  params: { request_id?: string; operation?: string; limit?: number },
  signal?: AbortSignal,
): Promise<DebugLlmCallsResponse> {
  return api.get<DebugLlmCallsResponse>(
    "/debug/llm-calls",
    {
      request_id: params.request_id,
      operation: params.operation,
      limit: params.limit,
    },
    signal,
  );
}

export function setLlmCallsSwitch(enabled: boolean): Promise<DebugSwitchState> {
  return api.post<DebugSwitchState>("/debug/llm-calls", { enabled });
}

export function clearLlmCalls(): Promise<{ deleted: number }> {
  return api.delete<{ deleted: number }>("/debug/llm-calls");
}

export function fetchDebugExport(
  filters: DebugExportFilters,
  signal?: AbortSignal,
): Promise<DebugExportBundle> {
  return api.get<DebugExportBundle>("/debug/export", { ...filters }, signal);
}

export function fetchDebugTrace(requestId: string, signal?: AbortSignal): Promise<DebugTrace> {
  return api.get<DebugTrace>("/debug/trace", { request_id: requestId }, signal);
}

export function fetchDebugWrites(
  params: DebugWritesParams,
  signal?: AbortSignal,
): Promise<DebugWritesResponse> {
  return api.get<DebugWritesResponse>(
    "/debug/writes",
    { user_id: params.user_id, limit: params.limit },
    signal,
  );
}

export function exportDebugWrites(body: {
  request_ids: string[];
  include_llm_calls: boolean;
}): Promise<DebugWritesExportBundle> {
  return api.post<DebugWritesExportBundle>("/debug/writes/export", body);
}
