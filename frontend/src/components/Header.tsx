import type { ModelTag, ViewName } from "../types/api";

interface HeaderProps {
  activeView: ViewName;
  models: ModelTag[];
  selectedModel: string;
  onSelectModel: (model: string) => void;
  wing: string;
  onChangeWing: (wing: string) => void;
  onNewChat: () => void;
  onToggleMobileMenu: () => void;
}

const VIEW_TITLES: Record<ViewName, { title: string; subtitle: string }> = {
  chat: { title: "Chat", subtitle: "Your local AI memory palace" },
  palace: { title: "Palace", subtitle: "Wings → Rooms → Messages" },
  conversations: {
    title: "Conversations",
    subtitle: "Browse, rename, mine, or delete history",
  },
  search: {
    title: "Search",
    subtitle: "Semantic + FTS5 search across the palace",
  },
  harness: {
    title: "Agent Harness",
    subtitle: "Run tasks with real local tool execution",
  },
  settings: {
    title: "Settings",
    subtitle: "Database configuration & hardware diagnostics",
  },
};

export function Header({
  activeView,
  models,
  selectedModel,
  onSelectModel,
  wing,
  onChangeWing,
  onNewChat,
  onToggleMobileMenu,
}: HeaderProps) {
  const meta = VIEW_TITLES[activeView];

  return (
    <header className="main-header">
      <div className="header-left">
        <button
          type="button"
          className="menu-toggle"
          aria-label="Toggle sidebar"
          onClick={onToggleMobileMenu}
        >
          ☰
        </button>
        <div className="header-center">
          <h1 className="view-title">{meta.title}</h1>
          <p className="view-subtitle">{meta.subtitle}</p>
        </div>
      </div>

      <div className="header-actions">
        <input
          type="text"
          className="wing-input"
          value={wing}
          onChange={(e) => onChangeWing(e.target.value)}
          placeholder="Wing"
          aria-label="Memory wing"
          title="Memory wing for filing messages"
        />
        <select
          className="model-select"
          aria-label="Ollama model"
          value={selectedModel}
          onChange={(e) => onSelectModel(e.target.value)}
        >
          {models.length === 0 ? (
            <option value="">No models</option>
          ) : (
            models.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name} ({m.size_gb} GB)
              </option>
            ))
          )}
        </select>
        <button type="button" className="btn-primary" onClick={onNewChat}>
          New Chat
        </button>
      </div>
    </header>
  );
}
