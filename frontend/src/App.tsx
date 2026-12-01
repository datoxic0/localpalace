import { useCallback, useEffect, useRef, useState } from "react";
import { api, wsBaseUrl } from "./api/client";
import { ChatView } from "./components/ChatView";
import { ConversationsView } from "./components/ConversationsView";
import { HarnessView } from "./components/HarnessView";
import { Header } from "./components/Header";
import { PalaceView } from "./components/PalaceView";
import { SearchView } from "./components/SearchView";
import { SettingsView } from "./components/SettingsView";
import { Sidebar } from "./components/Sidebar";
import type {
  ChatMessage,
  ChatWSEvent,
  ModelTag,
  Theme,
  ViewName,
} from "./types/api";

const THEME_KEY = "localpalace-theme";

function getInitialTheme(): Theme {
  try {
    const stored = localStorage.getItem(THEME_KEY);
    if (stored === "light" || stored === "dark") return stored;
  } catch {
    // ignore
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
}

export function App() {
  const [activeView, setActiveView] = useState<ViewName>("chat");
  const [theme, setTheme] = useState<Theme>(getInitialTheme);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const [models, setModels] = useState<ModelTag[]>([]);
  const [selectedModel, setSelectedModel] = useState("");
  const [wing, setWing] = useState("default");
  const [agentMode, setAgentMode] = useState(true);
  const [ollamaOnline, setOllamaOnline] = useState<boolean | null>(null);
  const [ollamaStatusText, setOllamaStatusText] = useState("Checking Ollama…");

  const [conversationId, setConversationId] = useState<number | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streamingText, setStreamingText] = useState("");
  const [streamingModel, setStreamingModel] = useState("");
  const [sending, setSending] = useState(false);
  const [systemNotices, setSystemNotices] = useState<
    { id: number; text: string; isError: boolean }[]
  >([]);

  const wsRef = useRef<WebSocket | null>(null);
  const wsConvRef = useRef<number | null>(null);
  const streamingRef = useRef("");

  // Apply theme to <html>
  useEffect(() => {
    const root = document.documentElement;
    if (theme === "dark") {
      root.setAttribute("data-theme", "dark");
    } else {
      root.removeAttribute("data-theme");
    }
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      // ignore
    }
  }, [theme]);

  // Poll Ollama status + models
  const checkOllama = useCallback(async () => {
    try {
      const resp = await api.getOllamaTags();
      if (resp.online) {
        setModels(resp.models);
        if (resp.models.length > 0) {
          setOllamaOnline(true);
          setOllamaStatusText(`Ollama online · ${resp.models.length} model(s)`);
          setSelectedModel((prev) =>
            prev && resp.models.some((t) => t.name === prev)
              ? prev
              : resp.models[0].name
          );
        } else {
          setOllamaOnline(true);
          setOllamaStatusText("Ollama online · no models pulled");
          setSelectedModel("");
        }
      } else {
        setModels([]);
        setOllamaOnline(false);
        setOllamaStatusText(
          resp.error?.includes("Cannot reach")
            ? "Ollama not running — start Ollama first"
            : `Ollama offline: ${resp.error ?? "unknown error"}`
        );
        setSelectedModel("");
      }
    } catch {
      setModels([]);
      setOllamaOnline(false);
      setOllamaStatusText("Ollama unreachable");
    }
  }, []);

  useEffect(() => {
    void checkOllama();
    const id = window.setInterval(() => {
      void checkOllama();
    }, 15000);
    return () => window.clearInterval(id);
  }, [checkOllama]);

  const addNotice = useCallback((text: string, isError = false) => {
    setSystemNotices((prev) => [
      ...prev,
      { id: Date.now() + Math.random(), text, isError },
    ]);
  }, []);

  const disconnectWS = useCallback(() => {
    if (wsRef.current) {
      wsRef.current.onclose = null;
      wsRef.current.close();
      wsRef.current = null;
      wsConvRef.current = null;
    }
  }, []);

  useEffect(() => () => disconnectWS(), [disconnectWS]);

  const connectWS = useCallback(
    (convId: number): Promise<WebSocket | null> => {
      if (
        wsRef.current &&
        wsConvRef.current === convId &&
        wsRef.current.readyState === WebSocket.OPEN
      ) {
        return Promise.resolve(wsRef.current);
      }

      disconnectWS();

      return new Promise((resolve) => {
        const socket = new WebSocket(`${wsBaseUrl()}/api/stream/${convId}`);
        wsRef.current = socket;
        wsConvRef.current = convId;

        socket.onopen = () => resolve(socket);

        socket.onmessage = (event) => {
          const msg = JSON.parse(event.data) as ChatWSEvent;
          if (msg.type === "user_message") {
            setMessages((prev) => [
              ...prev,
              {
                id: msg.id,
                conversation_id: convId,
                role: "user",
                content: msg.content,
                created_at: Date.now() / 1000,
              },
            ]);
          } else if (msg.type === "token") {
            streamingRef.current += msg.content;
            setStreamingText(streamingRef.current);
            setStreamingModel(msg.model);
          } else if (msg.type === "done") {
            const finalContent = streamingRef.current || msg.content;
            streamingRef.current = "";
            setStreamingText("");
            setStreamingModel("");
            setSending(false);
            setMessages((prev) => [
              ...prev,
              {
                id: msg.id,
                conversation_id: convId,
                role: "assistant",
                content: finalContent,
                created_at: Date.now() / 1000,
                model: msg.model,
              },
            ]);
          } else if (msg.type === "error") {
            streamingRef.current = "";
            setStreamingText("");
            setSending(false);
            addNotice(msg.error, true);
          }
        };

        socket.onerror = () => {
          addNotice("WebSocket connection error.", true);
          setSending(false);
          resolve(null);
        };

        socket.onclose = () => {
          if (wsRef.current === socket) {
            wsRef.current = null;
            wsConvRef.current = null;
          }
          resolve(null);
        };
      });
    },
    [addNotice, disconnectWS]
  );

  const handleNewChat = async () => {
    setActiveView("chat");
    setMobileMenuOpen(false);
    const convo = await api.createConversation("New Chat");
    setConversationId(convo.id);
    setMessages([]);
    setSystemNotices([]);
    streamingRef.current = "";
    setStreamingText("");
    await connectWS(convo.id);
  };

  const handleOpenConversation = async (id: number) => {
    setActiveView("chat");
    setMobileMenuOpen(false);
    setConversationId(id);
    setSystemNotices([]);
    streamingRef.current = "";
    setStreamingText("");
    const msgs = await api.getMessages(id, 200);
    setMessages(msgs);
    await connectWS(id);
  };

  const handleSendMessage = async (text: string) => {
    let targetId = conversationId;
    if (!targetId) {
      const convo = await api.createConversation(text.slice(0, 50));
      targetId = convo.id;
      setConversationId(targetId);
      setMessages([]);
      setSystemNotices([]);
    }

    const socket = await connectWS(targetId);
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      addNotice("Could not connect to chat stream.", true);
      return;
    }

    setSending(true);
    socket.send(
      JSON.stringify({
        type: "chat",
        content: text,
        model: selectedModel || undefined,
        wing: wing.trim() || "default",
        mode: agentMode ? "agent" : "chat",
      })
    );
  };

  const handleDeletedActive = () => {
    disconnectWS();
    setConversationId(null);
    setMessages([]);
    setSystemNotices([]);
    streamingRef.current = "";
    setStreamingText("");
  };

  return (
    <>
      <Sidebar
        activeView={activeView}
        onSelectView={(v) => {
          setActiveView(v);
          setMobileMenuOpen(false);
        }}
        ollamaOnline={ollamaOnline}
        ollamaStatusText={ollamaStatusText}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
        mobileOpen={mobileMenuOpen}
        onCloseMobile={() => setMobileMenuOpen(false)}
      />

      <main className="main">
        <Header
          activeView={activeView}
          models={models}
          selectedModel={selectedModel}
          onSelectModel={setSelectedModel}
          wing={wing}
          onChangeWing={setWing}
          onNewChat={() => void handleNewChat()}
          onToggleMobileMenu={() => setMobileMenuOpen((o) => !o)}
        />

        <section
          className={`view${activeView === "chat" ? " active" : ""}`}
          id="view-chat"
        >
          {activeView === "chat" && (
            <ChatView
              conversationId={conversationId}
              messages={messages}
              streamingText={streamingText}
              streamingModel={streamingModel}
              sending={sending}
              systemNotices={systemNotices}
              models={models}
              wing={wing}
              agentMode={agentMode}
              onToggleAgentMode={() => setAgentMode((m) => !m)}
              onSendMessage={handleSendMessage}
            />
          )}
        </section>

        <section
          className={`view${activeView === "palace" ? " active" : ""}`}
          id="view-palace"
        >
          {activeView === "palace" && <PalaceView defaultWing={wing} />}
        </section>

        <section
          className={`view${activeView === "conversations" ? " active" : ""}`}
          id="view-conversations"
        >
          {activeView === "conversations" && (
            <ConversationsView
              activeConversationId={conversationId}
              defaultWing={wing}
              onOpenConversation={(id) => void handleOpenConversation(id)}
              onNewChat={() => void handleNewChat()}
              onDeletedActive={handleDeletedActive}
            />
          )}
        </section>

        <section
          className={`view${activeView === "search" ? " active" : ""}`}
          id="view-search"
        >
          {activeView === "search" && (
            <SearchView
              onOpenConversation={(id) => void handleOpenConversation(id)}
            />
          )}
        </section>

        <section
          className={`view${activeView === "harness" ? " active" : ""}`}
          id="view-harness"
        >
          {activeView === "harness" && (
            <HarnessView models={models} defaultModel={selectedModel} />
          )}
        </section>

        <section
          className={`view${activeView === "settings" ? " active" : ""}`}
          id="view-settings"
        >
          {activeView === "settings" && <SettingsView />}
        </section>
      </main>
    </>
  );
}

export default App;
