import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { PalaceWing } from "../types/api";

interface PalaceViewProps {
  defaultWing: string;
}

export function PalaceView({ defaultWing }: PalaceViewProps) {
  const [wings, setWings] = useState<PalaceWing[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getPalace();
      setWings(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleNewWing = async () => {
    const name = window.prompt("New wing name:");
    if (!name || !name.trim()) return;
    await api.createWing(name.trim());
    await load();
  };

  const handleNewRoom = async () => {
    const wing = window.prompt("Wing name:", defaultWing.trim() || "default");
    if (!wing || !wing.trim()) return;
    const room = window.prompt("New room name:");
    if (!room || !room.trim()) return;
    await api.createRoom(wing.trim(), room.trim());
    await load();
  };

  return (
    <div className="view-inner">
      <div className="section-header">
        <h2>Palace</h2>
        <div className="palette">
          <button type="button" className="btn-outline" onClick={() => void load()}>
            {loading ? "Refreshing…" : "Refresh"}
          </button>
          <button type="button" className="btn-outline" onClick={() => void handleNewWing()}>
            New Wing
          </button>
          <button type="button" className="btn-primary" onClick={() => void handleNewRoom()}>
            New Room
          </button>
        </div>
      </div>

      {error && <div className="empty-note">Error: {error}</div>}

      {!error && wings.length === 0 ? (
        <div className="empty-note">
          Palace is empty. Create a wing or send a chat message to file memories.
        </div>
      ) : (
        <div className="palace-tree">
          {wings.map((wing) => (
            <div key={wing.id} className="wing-card">
              <div className="wing-header">
                <span>🏛️ {wing.name}</span>
                <span className="room-count">{wing.rooms.length} room(s)</span>
              </div>
              {wing.rooms.length === 0 ? (
                <div className="room-count">No rooms yet.</div>
              ) : (
                wing.rooms.map((room) => (
                  <div key={room.id} className="room-card">
                    <div className="room-header">
                      <span>🚪 {room.name}</span>
                      <span className="room-count">{room.message_count} msg(s)</span>
                    </div>
                    {room.messages.map((m) => {
                      const preview = m.content.replace(/\s+/g, " ").slice(0, 100);
                      return (
                        <div key={m.id} className="palace-msg">
                          [{m.role}] {preview}
                          {m.content.length > 100 ? "…" : ""}
                        </div>
                      );
                    })}
                  </div>
                ))
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
