import type {
  ChatMessage,
  Conversation,
  HarnessTool,
  MineResponse,
  OllamaStatusResponse,
  OllamaTagsResponse,
  PalaceWing,
  SearchResult,
  SettingsResponse,
} from "../types/api";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

export function wsBaseUrl(): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}`;
}

export const api = {
  getOllamaTags: () => requestJson<OllamaTagsResponse>("/api/ollama/tags"),

  getOllamaStatus: () => requestJson<OllamaStatusResponse>("/api/ollama/status"),

  listConversations: (limit = 50) =>
    requestJson<Conversation[]>(`/api/conversations?limit=${limit}`),

  createConversation: (title: string) =>
    requestJson<Conversation>("/api/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),

  renameConversation: (id: number, title: string) =>
    requestJson<Conversation>(`/api/conversations/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),

  deleteConversation: (id: number) =>
    requestJson<{ deleted: boolean; id: number }>(`/api/conversations/${id}`, {
      method: "DELETE",
    }),

  mineConversation: (id: number, wing: string) =>
    requestJson<MineResponse>(`/api/conversations/${id}/mine`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ wing }),
    }),

  getMessages: (conversationId: number, limit = 200) =>
    requestJson<ChatMessage[]>(
      `/api/conversations/${conversationId}/messages?limit=${limit}`
    ),

  getPalace: () => requestJson<PalaceWing[]>("/api/palace"),

  createWing: (name: string) =>
    requestJson<{ id: number; name: string }>("/api/palace/wings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    }),

  createRoom: (wing: string, name: string) =>
    requestJson<{ id: number; name: string }>("/api/palace/rooms", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ wing, name }),
    }),

  searchPalace: (params: {
    query: string;
    wing?: string;
    room?: string;
    limit?: number;
    semantic?: boolean;
  }) =>
    requestJson<SearchResult[]>("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    }),

  getHarnessTools: () => requestJson<HarnessTool[]>("/api/harness/tools"),

  runHarness: (params: { objective: string; model?: string; num_ctx: number }) =>
    requestJson<{ task_id: string; status: string; objective: string }>(
      "/api/harness/run",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
      }
    ),

  getSettings: () => requestJson<SettingsResponse>("/api/settings"),

  getHardware: () => requestJson<Record<string, unknown>>("/api/hardware"),
};
