import { useEffect, useRef, useState } from "react";
import type { ChatMessage, ModelTag } from "../types/api";

interface ChatViewProps {
  conversationId: number | null;
  messages: ChatMessage[];
  streamingText: string;
  streamingModel: string;
  sending: boolean;
  systemNotices: { id: number; text: string; isError: boolean }[];
  models: ModelTag[];
  wing: string;
  agentMode: boolean;
  onToggleAgentMode: () => void;
  onSendMessage: (text: string) => Promise<void>;
}

export function ChatView({
  conversationId,
  messages,
  streamingText,
  streamingModel,
  sending,
  systemNotices,
  models,
  wing,
  agentMode,
  onToggleAgentMode,
  onSendMessage,
}: ChatViewProps) {
  const [draft, setDraft] = useState("");
  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  const hasContent =
    messages.length > 0 || streamingText.length > 0 || systemNotices.length > 0;

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streamingText, systemNotices]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = draft.trim();
    if (!text || sending) return;
    setDraft("");
    if (inputRef.current) inputRef.current.style.height = "auto";
    await onSendMessage(text);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void handleSubmit(e);
    }
  };

  const handleInput = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setDraft(e.target.value);
    const el = e.target;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
  };

  const modelHint =
    models.length > 0
      ? `Available models: ${models
          .slice(0, 4)
          .map((m) => m.name)
          .join(", ")}${models.length > 4 ? "…" : ""}`
      : "No local models detected. Start Ollama or pull a model.";

  return (
    <div className="chat-container">
      {!hasContent ? (
        <div className="chat-hero">
          <div className="hero-content">
            <div className="hero-icon" aria-hidden="true">
              <svg
                width="30"
                height="30"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M12 2L2 7l10 5 10-5-10-5z" />
                <path d="M2 17l10 5 10-5" />
                <path d="M2 12l10 5 10-5" />
              </svg>
            </div>
            <h2>LocalPalace</h2>
            <p>
              Your local AI memory palace — 100% offline, zero external APIs
              required.
            </p>
            <div className="hero-actions">
              <button
                type="button"
                className="btn-primary"
                onClick={() => inputRef.current?.focus()}
              >
                Start Chatting
              </button>
            </div>
            <div className="hero-hint">{modelHint}</div>
          </div>
        </div>
      ) : (
        <div className="messages">
          {messages.map((m) => (
            <div
              key={m.id}
              className={`message ${m.role === "user" ? "user" : "bot"}`}
            >
              <div className="message-avatar" aria-hidden="true">
                {m.role === "user" ? "👤" : "🤖"}
              </div>
              <div className="message-body">
                <div className="message-content">
                  <p>{m.content}</p>
                </div>
                <div className="message-meta">
                  {m.role}
                  {m.model ? ` · ${m.model}` : ""}
                </div>
              </div>
            </div>
          ))}

          {streamingText && (
            <div className="message bot">
              <div className="message-avatar" aria-hidden="true">
                🤖
              </div>
              <div className="message-body">
                <div className="message-content">
                  <p>
                    {streamingText}
                    <span className="typing-cursor" />
                  </p>
                </div>
                <div className="message-meta">
                  assistant · {streamingModel || "streaming"}
                </div>
              </div>
            </div>
          )}

          {systemNotices.map((n) => (
            <div
              key={n.id}
              className={`message system${n.isError ? " error" : ""}`}
            >
              <span className="system-pill">{n.text}</span>
            </div>
          ))}

          <div ref={messagesEndRef} />
        </div>
      )}

      <div className="chat-input-area">
        <form className="chat-form" onSubmit={handleSubmit}>
          <textarea
            ref={inputRef}
            id="message-input"
            rows={1}
            value={draft}
            onChange={handleInput}
            onKeyDown={handleKeyDown}
            placeholder="Say something… (Enter to send, Shift+Enter for newline)"
            spellCheck={false}
          />
          <button
            type="button"
            className={agentMode ? "btn-primary" : "btn-outline"}
            onClick={onToggleAgentMode}
            title="Toggle Agent Mode (real OS tools: shell, read/write/edit/search files)"
            style={{ padding: "8px 12px", fontSize: "12px", whiteSpace: "nowrap" }}
          >
            {agentMode ? "⚡ Agent (Tools)" : "💬 Chat Only"}
          </button>
          <button type="submit" className="btn-send" disabled={sending}>
            {sending ? "Sending…" : "Send"}
          </button>
        </form>
        <div className="input-hint">
          {conversationId
            ? `Conversation #${conversationId} · Wing: ${wing.trim() || "default"} · ${agentMode ? "Agent Mode (real tools enabled)" : "Chat Mode"}`
            : `New conversation will be created when you send a message. · ${agentMode ? "Agent Mode (real tools enabled)" : "Chat Mode"}`}
        </div>
      </div>
    </div>
  );
}
