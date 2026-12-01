import type { Theme, ViewName } from "../types/api";

interface SidebarProps {
  activeView: ViewName;
  onSelectView: (view: ViewName) => void;
  ollamaOnline: boolean | null;
  ollamaStatusText: string;
  theme: Theme;
  onToggleTheme: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

const NAV_ITEMS: { id: ViewName; label: string; icon: string }[] = [
  { id: "chat", label: "Chat", icon: "💬" },
  { id: "palace", label: "Palace", icon: "🏛️" },
  { id: "conversations", label: "Conversations", icon: "🗂️" },
  { id: "search", label: "Search", icon: "🔍" },
  { id: "harness", label: "Harness", icon: "⚡" },
];

export function Sidebar({
  activeView,
  onSelectView,
  ollamaOnline,
  ollamaStatusText,
  theme,
  onToggleTheme,
  mobileOpen,
  onCloseMobile,
}: SidebarProps) {
  const dotClass =
    ollamaOnline === true
      ? "status-dot online"
      : ollamaOnline === false
      ? "status-dot offline"
      : "status-dot";

  return (
    <>
      <aside className={`sidebar${mobileOpen ? " open" : ""}`}>
        <div className="sidebar-brand">
          <div className="brand-mark" aria-hidden="true">
            <svg
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M12 2L2 7l10 5 10-5-10-5z" />
              <path d="M2 17l10 5 10-5" />
              <path d="M2 12l10 5 10-5" />
            </svg>
          </div>
          <div className="brand-text">
            <div className="brand-name">LocalPalace</div>
            <div className="brand-sub">Local AI Memory</div>
          </div>
        </div>

        <nav className="sidebar-nav" aria-label="Main navigation">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item${activeView === item.id ? " active" : ""}`}
              onClick={() => onSelectView(item.id)}
            >
              <span className="nav-icon" aria-hidden="true">
                {item.icon}
              </span>
              <span className="nav-label">{item.label}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="ollama-status">
            <span className={dotClass} />
            <span className="status-text">{ollamaStatusText}</span>
          </div>
          <button
            type="button"
            className="nav-item"
            onClick={onToggleTheme}
            title="Toggle light/dark theme"
          >
            <span className="nav-icon" aria-hidden="true">
              {theme === "dark" ? "🌙" : "☀️"}
            </span>
            <span className="nav-label">
              {theme === "dark" ? "Dark Theme" : "Light Theme"}
            </span>
          </button>
          <button
            type="button"
            className={`nav-item${activeView === "settings" ? " active" : ""}`}
            onClick={() => onSelectView("settings")}
          >
            <span className="nav-icon" aria-hidden="true">
              ⚙️
            </span>
            <span className="nav-label">Settings</span>
          </button>
        </div>
      </aside>

      <div
        className={`sidebar-backdrop${mobileOpen ? " open" : ""}`}
        onClick={onCloseMobile}
      />
    </>
  );
}
