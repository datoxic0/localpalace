import { useState } from "react";
import { api } from "../api/client";
import type { SearchResult } from "../types/api";

interface SearchViewProps {
  onOpenConversation: (id: number) => void;
}

export function SearchView({ onOpenConversation }: SearchViewProps) {
  const [query, setQuery] = useState("");
  const [wing, setWing] = useState("");
  const [room, setRoom] = useState("");
  const [semantic, setSemantic] = useState(true);
  const [results, setResults] = useState<SearchResult[] | null>(null);
  const [searching, setSearching] = useState(false);

  const doSearch = async () => {
    const q = query.trim();
    if (!q) return;
    setSearching(true);
    try {
      const data = await api.searchPalace({
        query: q,
        wing: wing.trim() || undefined,
        room: room.trim() || undefined,
        limit: 20,
        semantic,
      });
      setResults(data);
    } finally {
      setSearching(false);
    }
  };

  return (
    <div className="view-inner">
      <div className="card search-card">
        <h2>Search Palace</h2>
        <div className="search-bar-row">
          <input
            type="text"
            id="search-query"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void doSearch();
            }}
            placeholder="Search conversations and filed memories…"
          />
          <button
            type="button"
            className="btn-primary"
            disabled={searching}
            onClick={() => void doSearch()}
          >
            {searching ? "Searching…" : "Search"}
          </button>
        </div>

        <div className="search-filters">
          <label className="filter-chip">
            <input
              type="checkbox"
              checked={semantic}
              onChange={(e) => setSemantic(e.target.checked)}
            />
            Semantic
          </label>
          <label>
            Wing:
            <input
              type="text"
              value={wing}
              onChange={(e) => setWing(e.target.value)}
              placeholder="optional"
            />
          </label>
          <label>
            Room:
            <input
              type="text"
              value={room}
              onChange={(e) => setRoom(e.target.value)}
              placeholder="optional"
            />
          </label>
        </div>

        <div className="search-results">
          {results !== null && results.length === 0 ? (
            <div className="empty-note">No matching memories found.</div>
          ) : (
            results?.map((r) => {
              const locs =
                r.locations.map(([w, rm]) => `${w}/${rm}`).join("; ") ||
                "unfiled";
              return (
                <div
                  key={r.id}
                  className="search-result"
                  onClick={() => onOpenConversation(r.conversation_id)}
                >
                  <div className="search-result-preview">
                    {r.content.slice(0, 220)}
                    {r.content.length > 220 ? "…" : ""}
                  </div>
                  <div className="search-result-meta">
                    score {(r.score || 0).toFixed(2)} · {locs} · conv #
                    {r.conversation_id}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
