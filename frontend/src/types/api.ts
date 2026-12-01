export type ViewName =
  | "chat"
  | "palace"
  | "conversations"
  | "search"
  | "harness"
  | "settings";

export type Theme = "light" | "dark";

export interface ModelTag {
  name: string;
  size_gb: number;
  modified_at?: string | null;
}

export interface OllamaTagsResponse {
  online: boolean;
  models: ModelTag[];
  error: string | null;
}

export interface OllamaStatusResponse {
  online: boolean;
  models: ModelTag[];
  loaded: Record<string, unknown>[];
  error: string | null;
}

export interface Conversation {
  id: number;
  title: string;
  created_at: number;
  updated_at: number;
  message_count?: number;
}

export interface ChatMessage {
  id: number;
  conversation_id: number;
  role: "user" | "assistant" | "system";
  content: string;
  created_at: number;
  model?: string | null;
}

export interface PalaceMessagePreview {
  id: number;
  role: string;
  content: string;
  created_at: number;
}

export interface PalaceRoom {
  id: number;
  name: string;
  wing_id: number;
  message_count: number;
  messages: PalaceMessagePreview[];
}

export interface PalaceWing {
  id: number;
  name: string;
  rooms: PalaceRoom[];
}

export interface SearchResult {
  id: number;
  role: string;
  content: string;
  conversation_id: number;
  score: number;
  locations: [string, string][];
}

export interface HarnessTool {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

export interface HarnessLine {
  kind: "info" | "ok" | "err" | string;
  line: string;
}

export interface MineResponse {
  filed: number;
  skipped: number;
  duplicates: number;
  wings: string[];
  rooms: string[];
}

export interface SettingsResponse {
  db_path: string;
}

export type ChatWSEvent =
  | { type: "user_message"; id: number; content: string; role: "user" }
  | { type: "token"; content: string; model: string }
  | {
      type: "done";
      id: number;
      content: string;
      model: string;
      used_llm: boolean;
      filed: boolean;
      room: string | null;
    }
  | { type: "error"; error: string }
  | { type: "pong" };

export type HarnessWSEvent =
  | { type: "line"; kind: string; line: string }
  | {
      type: "done";
      status: string;
      result: string | null;
      error: string | null;
    }
  | { type: "error"; error: string };
