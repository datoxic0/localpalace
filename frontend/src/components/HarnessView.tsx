import { useEffect, useRef, useState } from "react";
import { api, wsBaseUrl } from "../api/client";
import type { HarnessLine, HarnessWSEvent, ModelTag } from "../types/api";

interface HarnessViewProps {
  models: ModelTag[];
  defaultModel: string;
}

export function HarnessView({ models, defaultModel }: HarnessViewProps) {
  const [objective, setObjective] = useState("");
  const [model, setModel] = useState(defaultModel);
  const [numCtx, setNumCtx] = useState(0); // 0 = auto-tuned by System-Aware LLM Tuner
  const [running, setRunning] = useState(false);
  const [lines, setLines] = useState<HarnessLine[]>([]);
  const outputRef = useRef<HTMLDivElement | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    if (!model && defaultModel) {
      setModel(defaultModel);
    }
  }, [defaultModel, model]);

  useEffect(() => {
    if (outputRef.current) {
      outputRef.current.scrollTop = outputRef.current.scrollHeight;
    }
  }, [lines]);

  useEffect(() => {
    return () => {
      wsRef.current?.close();
    };
  }, []);

  const appendLine = (line: string, kind = "info") => {
    setLines((prev) => [...prev, { line, kind }]);
  };

  const handleListTools = async () => {
    try {
      const tools = await api.getHarnessTools();
      const summary = tools
        .map((t) => `• ${t.name}: ${t.description}`)
        .join("\n");
      appendLine(
        `Available harness tools:\n${summary}\n\nSafety: destructive commands denied; file access limited to home dir + cwd.`,
        "info"
      );
    } catch (e) {
      appendLine(
        `Error loading tools: ${e instanceof Error ? e.message : String(e)}`,
        "err"
      );
    }
  };

  const handleRun = async () => {
    const obj = objective.trim();
    if (!obj) {
      appendLine("Enter an objective first.", "err");
      return;
    }
    setRunning(true);
    setLines([]);
    try {
      const data = await api.runHarness({
        objective: obj,
        model: model || undefined,
        num_ctx: numCtx,
      });

      wsRef.current?.close();
      const socket = new WebSocket(
        `${wsBaseUrl()}/api/harness/stream/${data.task_id}`
      );
      wsRef.current = socket;

      socket.onmessage = (event) => {
        const msg = JSON.parse(event.data) as HarnessWSEvent;
        if (msg.type === "line") {
          appendLine(msg.line, msg.kind);
        } else if (msg.type === "done") {
          if (msg.status !== "completed") {
            appendLine(
              `Task failed: ${msg.error || "unknown error"}`,
              "err"
            );
          }
          setRunning(false);
          socket.close();
        } else if (msg.type === "error") {
          appendLine(msg.error, "err");
          setRunning(false);
        }
      };

      socket.onerror = () => {
        appendLine("WebSocket error", "err");
        setRunning(false);
      };
    } catch (e) {
      appendLine(
        `Error starting task: ${e instanceof Error ? e.message : String(e)}`,
        "err"
      );
      setRunning(false);
    }
  };

  return (
    <div className="view-inner">
      <div className="card harness-card">
        <div className="harness-header">
          <h2>Agent Harness</h2>
          <div className="palette">
            <button
              type="button"
              className="btn-outline"
              onClick={() => void handleListTools()}
            >
              List Tools
            </button>
            <button
              type="button"
              className="btn-outline"
              onClick={() => setLines([])}
            >
              Clear
            </button>
          </div>
        </div>

        <label className="form-label" htmlFor="harness-objective">
          Agent Objective
        </label>
        <textarea
          id="harness-objective"
          rows={3}
          value={objective}
          onChange={(e) => setObjective(e.target.value)}
          placeholder="e.g. list files in the current directory, then read README.md"
        />

        <div className="harness-options">
          <div className="field-group">
            <label className="form-label" htmlFor="harness-model">
              Model
            </label>
            <select
              id="harness-model"
              value={model}
              onChange={(e) => setModel(e.target.value)}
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
          </div>

          <div className="field-group">
            <label className="form-label" htmlFor="harness-num-ctx">
              Context (tokens)
            </label>
            <select
              id="harness-num-ctx"
              value={numCtx}
              onChange={(e) => setNumCtx(Number(e.target.value))}
            >
              <option value={0}>Auto (System-Aware Tuner)</option>
              <option value={4096}>4096</option>
              <option value={8192}>8192</option>
              <option value={16384}>16384</option>
            </select>
          </div>

          <div className="harness-actions">
            <button
              type="button"
              className="btn-primary"
              disabled={running}
              onClick={() => void handleRun()}
            >
              {running ? "Running…" : "Run Agent"}
            </button>
          </div>
        </div>

        <div className="harness-output" ref={outputRef}>
          {lines.map((entry, idx) => (
            <div key={idx} className={`line ${entry.kind}`}>
              {entry.line}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
