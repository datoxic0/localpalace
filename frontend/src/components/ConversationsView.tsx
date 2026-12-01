import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Conversation } from "../types/api";

interface ConversationsViewProps {
  activeConversationId: number | null;
  defaultWing: string;
  onOpenConversation: (id: number) => void;
  onNewChat: () => void;
  onDeletedActive: () => void;
}

export function ConversationsView({
  activeConversationId,
  defaultWing,
  onOpenConversation,
  onNewChat,
  onDeletedActive,
}: ConversationsViewProps) {
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [loading, setLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      setConvs(await api.listConversations(50));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleMine = async (c: Conversation) => {
    const wing = window.prompt(
      "File conversation into wing:",
      defaultWing.trim() || "default"
    );
    if (wing === null) return;
    const targetWing = wing.trim() || "default";
    const res = await api.mineConversation(c.id, targetWing);
    window.alert(
      `Mined ${res.filed} messages (${res.duplicates} duplicates, ${res.skipped} skipped) into '${targetWing}'.`
    );
  };

  const handleRename = async (c: Conversation) => {
    const title = window.prompt("New conversation title:", c.title || "");
    if (title === null) return;
    await api.renameConversation(c.id, title);
    await load();
  };

  const handleDelete = async (c: Conversation) => {
    if (
      !window.confirm(
        `Delete conversation #${c.id} (${c.title || "untitled"})?`
      )
    ) {
      return;
    }
    await api.deleteConversation(c.id);
    if (activeConversationId === c.id) {
      onDeletedActive();
    }
    await load();
  };

  return (
    <div className="view-inner">
      <div className="section-header">
        <h2>Conversations</h2>
        <div className="palette">
          <button
            type="button"
            className="btn-outline"
            onClick={() => void load()}
          >
            {loading ? "Refreshing…" : "Refresh"}
          </button>
          <button type="button" className="btn-primary" onClick={onNewChat}>
            New Conversation
          </button>
        </div>
      </div>

      {convs.length === 0 ? (
        <div className="empty-note">
          No conversations yet. Start a chat to create one.
        </div>
      ) : (
        <div className="conversation-list">
          {convs.map((c) => {
            const date = new Date(c.updated_at * 1000).toLocaleString();
            const count =
              typeof c.message_count === "number"
                ? `${c.message_count} msgs · `
                : "";
            return (
              <div
                key={c.id}
                className={`conversation-item${
                  c.id === activeConversationId ? " active" : ""
                }`}
              >
                <div
                  className="conversation-main"
                  onClick={() => onOpenConversation(c.id)}
                >
                  <div className="conversation-item-title">
                    {c.title || "(untitled)"}
                  </div>
                  <div className="conversation-item-meta">
                    {count}
                    {date} · id {c.id}
                  </div>
                </div>
                <div className="conversation-actions">
                  <button
                    type="button"
                    className="btn-outline btn-sm"
                    onClick={() => void handleMine(c)}
                  >
                    Mine
                  </button>
                  <button
                    type="button"
                    className="btn-outline btn-sm"
                    onClick={() => void handleRename(c)}
                  >
                    Rename
                  </button>
                  <button
                    type="button"
                    className="btn-outline btn-sm btn-danger"
                    onClick={() => void handleDelete(c)}
                  >
                    Delete
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
