export interface DebugMessage {
  role?: string | null;
  content: string;
}

export interface DebugSnapshot {
  captured_at?: string | null;
  message_count?: number;
  truncated?: boolean;
  request_id?: string | null;
  messages?: DebugMessage[] | null;
}

export interface DebugLlmCall {
  id?: string;
  created_at?: string | null;
  request_id?: string | null;
  user_id?: string | null;
  operation?: string | null;
  model_name?: string | null;
  message_count?: number;
  truncated?: boolean;
  /** 后端解析失败时可能是原始字符串，UI 必须兼容两种形态。 */
  messages?: DebugMessage[] | string | null;
  response?: string | null;
}

export interface DebugLlmCallsResponse {
  enabled: boolean;
  count: number;
  results: DebugLlmCall[];
  /** 后端降级时的简短原因，正常情况不出现。 */
  error?: string;
}

export interface DebugSwitchState {
  enabled: boolean;
}

export interface DebugExportFilters {
  user_id?: string;
  agent_id?: string;
  run_id?: string;
  top_k?: number;
  include_llm_calls?: boolean;
}

export interface DebugExportMemory {
  id?: string | null;
  memory?: string | null;
  user_id?: string | null;
  agent_id?: string | null;
  run_id?: string | null;
  categories?: string[];
  hash?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  expiration_date?: string | null;
  debug_source?: DebugSnapshot | null;
  llm_calls: DebugLlmCall[];
  metadata?: Record<string, unknown>;
}

export interface DebugExportBundle {
  exported_at: string;
  source: string;
  notes: string;
  filters: { user_id: string | null; agent_id: string | null; run_id: string | null };
  counts: { memories: number; memories_with_snapshot: number; llm_calls: number };
  memories: DebugExportMemory[];
}

export interface DebugTraceCall {
  created_at?: string | null;
  operation?: string | null;
  model_name?: string | null;
  message_count?: number;
  prompt_chars?: number;
  response_chars?: number;
  truncated?: boolean;
  messages?: DebugMessage[] | string | null;
  response?: string | null;
}

export interface DebugTraceMemory {
  id?: string | null;
  memory?: string | null;
  categories?: string[];
  hash?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  event?: string | null;
}

export interface DebugTrace {
  request_id: string;
  found: boolean;
  user_id?: string | null;
  captured_at?: string | null;
  source_messages?: DebugMessage[] | null;
  counts: { llm_calls: number; memories: number };
  llm_calls: DebugTraceCall[];
  memories: DebugTraceMemory[];
  notes?: string;
}

export type DebugWriteSource = "snapshot" | "llm_call" | "both";

export interface DebugWrite {
  request_id: string;
  user_id: string | null;
  captured_at: string | null;
  source: DebugWriteSource;
  message_count: number;
  input_truncated: boolean;
  input_messages: DebugMessage[];
  llm_call_count: number;
  memories: DebugTraceMemory[];
}

export interface DebugWritesParams {
  user_id?: string;
  limit: number;
}

export interface DebugWritesResponse {
  enabled: { source_messages: boolean; llm_calls: boolean };
  filters: { user_id: string | null; limit: number };
  counts: { writes: number };
  writes: DebugWrite[];
  notes: string;
}

export interface DebugWriteExport extends DebugWrite {
  llm_calls: DebugTraceCall[];
}

export interface DebugWritesExportBundle {
  exported_at: string;
  source: string;
  notes: string;
  filters: { request_ids: string[] };
  counts: { writes: number; memories: number; llm_calls: number };
  writes: DebugWriteExport[];
}
