import { useEffect, useState } from "react";
import { api } from "../api/client";

export function SettingsView() {
  const [dbPath, setDbPath] = useState("");
  const [hwText, setHwText] = useState(
    'Click "Run Diagnostics" to inspect RAM, GPU/VRAM, and per-model context budgets.'
  );
  const [scanning, setScanning] = useState(false);

  useEffect(() => {
    void api
      .getSettings()
      .then((s) => setDbPath(s.db_path))
      .catch(() => {});
  }, []);

  const runDiagnostics = async () => {
    setScanning(true);
    setHwText("Inspecting machine hardware and Ollama models…");
    try {
      const data = await api.getHardware();
      setHwText(JSON.stringify(data, null, 2));
    } catch (e) {
      setHwText(
        `Failed to run hardware diagnostics: ${
          e instanceof Error ? e.message : String(e)
        }`
      );
    } finally {
      setScanning(false);
    }
  };

  return (
    <div className="view-inner">
      <div className="card settings-card">
        <h2>Settings & Diagnostics</h2>
        <label className="form-label" htmlFor="db-path">
          Database Path (LOCALPALACE_DB)
        </label>
        <input
          id="db-path"
          type="text"
          className="text-input"
          readOnly
          value={dbPath}
          placeholder="~/.localpalace/localpalace.db"
        />
        <p className="settings-hint">
          Restart the app with a different LOCALPALACE_DB environment variable to
          change the database path.
        </p>

        <div className="settings-divider" />

        <div className="harness-header">
          <h3>Hardware & Ollama Budget</h3>
          <button
            type="button"
            className="btn-outline"
            disabled={scanning}
            onClick={() => void runDiagnostics()}
          >
            {scanning ? "Scanning…" : "Run Diagnostics"}
          </button>
        </div>
        <pre className="hardware-output">{hwText}</pre>
      </div>
    </div>
  );
}
