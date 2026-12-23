import React, { useEffect, useRef, useState } from "react";
import "./ai-panel.css";

type ToolStep = { name: string; ok?: boolean; error?: string };

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  thinking: string;
  tools: ToolStep[];
  interrupted?: boolean;
  error?: string;
  messageId?: string;
  feedback?: "up" | "down";
  streaming?: boolean;
};

const draftByPage = new Map<string, string>();
const sessionByPage = new Map<string, string>();
const messagesByPage = new Map<string, ChatMessage[]>();
let panelOpenGlobal = false;
const openListeners = new Set<(open: boolean) => void>();

function uid(): string {
  return `m_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
}

function syncBodyOpen(open: boolean): void {
  if (typeof document !== "undefined") {
    document.body.classList.toggle("ai-panel-open", open);
  }
}

function setPanelOpen(next: boolean): void {
  panelOpenGlobal = next;
  syncBodyOpen(next);
  openListeners.forEach((listener) => listener(next));
}

export function toggleAiPanel(): void {
  setPanelOpen(!panelOpenGlobal);
}

function parseFrame(frame: string, onEvent: (event: string, data: any) => void): void {
  let event = "message";
  const dataLines: string[] = [];
  for (const rawLine of frame.split(/\r?\n/)) {
    if (rawLine.startsWith("event:")) event = rawLine.slice(6).trim();
    else if (rawLine.startsWith("data:")) dataLines.push(rawLine.slice(5).trim());
  }
  if (!dataLines.length) return;
  const payload = dataLines.join("\n");
  let data: any = payload;
  try {
    data = JSON.parse(payload);
  } catch {
    data = payload;
  }
  onEvent(event, data);
}

export default function AiAssistantPanel({ pageId }: { pageId?: string }) {
  const pageKey = pageId || "global";
  const [open, setOpen] = useState(panelOpenGlobal);
  const [messages, setMessages] = useState<ChatMessage[]>(
    () => messagesByPage.get(pageKey) || [],
  );
  const [draft, setDraft] = useState<string>(
    () => draftByPage.get(pageKey) || "",
  );
  const [sessionId, setSessionId] = useState<string | undefined>(
    () => sessionByPage.get(pageKey),
  );
  const [thinkingLevel, setThinkingLevel] = useState<string>("high");
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const listener = (value: boolean) => setOpen(value);
    openListeners.add(listener);
    setOpen(panelOpenGlobal);
    syncBodyOpen(panelOpenGlobal);
    const toggleHandler = () => toggleAiPanel();
    window.addEventListener("docmost-ai-toggle", toggleHandler);
    return () => {
      openListeners.delete(listener);
      window.removeEventListener("docmost-ai-toggle", toggleHandler);
      window.setTimeout(() => {
        if (openListeners.size === 0) syncBodyOpen(false);
      }, 0);
    };
  }, []);

  useEffect(() => {
    setMessages(messagesByPage.get(pageKey) || []);
    setDraft(draftByPage.get(pageKey) || "");
    setSessionId(sessionByPage.get(pageKey));
  }, [pageKey]);

  const persistMessages = (next: ChatMessage[]) => {
    setMessages(next);
    messagesByPage.set(pageKey, next);
  };

  const updateAssistant = (
    id: string,
    updater: (message: ChatMessage) => ChatMessage,
  ) => {
    setMessages((previous) => {
      const next = previous.map((message) =>
        message.id === id ? updater(message) : message,
      );
      messagesByPage.set(pageKey, next);
      return next;
    });
  };

  const runChat = async (regenerate: boolean) => {
    if (busy) return;
    const question = regenerate ? "" : draft.trim();
    if (!regenerate && !question) return;
    const assistantId = uid();
    const baseMessages = regenerate
      ? messages.slice(0, messages.length - 1)
      : messages;
    const withUser = regenerate
      ? baseMessages
      : [
          ...baseMessages,
          { id: uid(), role: "user", content: question, thinking: "", tools: [] } as ChatMessage,
        ];
    const nextMessages: ChatMessage[] = [
      ...withUser,
      {
        id: assistantId,
        role: "assistant",
        content: "",
        thinking: "",
        tools: [],
        streaming: true,
      },
    ];
    persistMessages(nextMessages);
    if (!regenerate) {
      draftByPage.set(pageKey, "");
      setDraft("");
    }
    setBusy(true);
    abortRef.current = new AbortController();
    let terminal = false;
    const pendingThinking = { text: "", timer: 0 as number | 0 };

    const flushThinking = () => {
      if (!pendingThinking.text) return;
      const chunk = pendingThinking.text;
      pendingThinking.text = "";
      updateAssistant(assistantId, (message) => ({
        ...message,
        thinking: message.thinking + chunk,
      }));
    };

    const appendThinking = (chunk: string) => {
      pendingThinking.text += chunk;
      if (!pendingThinking.timer) {
        pendingThinking.timer = window.setTimeout(() => {
          pendingThinking.timer = 0;
          flushThinking();
        }, 60);
      }
    };

    const handleEvent = (event: string, data: any) => {
      if (event === "meta") {
        if (data.session_id) {
          setSessionId(data.session_id);
          sessionByPage.set(pageKey, data.session_id);
        }
      } else if (event === "thinking") {
        appendThinking(data.content || "");
      } else if (event === "text_delta") {
        updateAssistant(assistantId, (message) => ({
          ...message,
          content: message.content + (data.delta || ""),
        }));
      } else if (event === "tool_start") {
        updateAssistant(assistantId, (message) => ({
          ...message,
          tools: [...message.tools, { name: data.name }],
        }));
      } else if (event === "tool_result") {
        updateAssistant(assistantId, (message) => {
          const tools = [...message.tools];
          for (let i = tools.length - 1; i >= 0; i -= 1) {
            if (tools[i].name === data.name && tools[i].ok === undefined) {
              tools[i] = { ...tools[i], ok: data.ok, error: data.error };
              break;
            }
          }
          return { ...message, tools };
        });
      } else if (event === "done") {
        terminal = true;
        flushThinking();
        if (data.session_id) {
          setSessionId(data.session_id);
          sessionByPage.set(pageKey, data.session_id);
        }
        updateAssistant(assistantId, (message) => ({
          ...message,
          streaming: false,
          messageId: data.message_id,
        }));
      } else if (event === "error") {
        terminal = true;
        flushThinking();
        updateAssistant(assistantId, (message) => ({
          ...message,
          streaming: false,
          error: data.message || "生成失败",
        }));
      }
    };

    try {
      const response = await fetch("/ai/chat", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        signal: abortRef.current.signal,
        body: JSON.stringify({
          message: question,
          session_id: sessionId || null,
          thinking_level: thinkingLevel,
          page_id: pageId || null,
          regenerate,
        }),
      });
      if (!response.ok) {
        let detail = `请求失败 (${response.status})`;
        try {
          const body = await response.json();
          if (body?.detail) detail = String(body.detail);
        } catch {
          // keep default message
        }
        if (response.status === 409) {
          detail = "该会话正在生成回复，请等待当前回答结束。";
        }
        throw new Error(detail);
      }
      if (!response.body) {
        throw new Error("浏览器不支持流式响应");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const frame = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          if (frame.trim()) parseFrame(frame, handleEvent);
          boundary = buffer.indexOf("\n\n");
        }
      }
      if (buffer.trim()) parseFrame(buffer, handleEvent);
      if (!terminal) {
        flushThinking();
        updateAssistant(assistantId, (message) => ({
          ...message,
          streaming: false,
          interrupted: true,
        }));
      }
    } catch (error: any) {
      flushThinking();
      updateAssistant(assistantId, (message) => ({
        ...message,
        streaming: false,
        error: error?.message || "请求失败",
      }));
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  const submitFeedback = async (message: ChatMessage, value: "up" | "down") => {
    if (!sessionId || !message.messageId) return;
    try {
      const response = await fetch(`/ai/sessions/${sessionId}/feedback`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message_id: message.messageId, value }),
      });
      if (response.ok) {
        updateAssistant(message.id, (item) => ({ ...item, feedback: value }));
      }
    } catch {
      // feedback failure is non-blocking
    }
  };

  const canRegenerate =
    !busy &&
    messages.length > 0 &&
    messages[messages.length - 1]?.role === "assistant" &&
    Boolean(messages[messages.length - 1]?.interrupted);

  return (
    <>
      <button
        type="button"
        className="ai-panel-launcher"
        onClick={() => toggleAiPanel()}
        aria-label="AI 助教"
        aria-expanded={open}
      >
        AI 助教
      </button>
      <aside
        className="ai-panel-drawer"
        data-open={open ? "true" : "false"}
        aria-hidden={!open}
        aria-label="AI 助教"
      >
        <div className="ai-panel-header">
          <div>
            <div className="ai-panel-title">AI 助教</div>
            <div className="ai-panel-subtitle">
              先查团队文档再回答
            </div>
          </div>
          <button
            type="button"
            className="ai-panel-close"
            onClick={() => toggleAiPanel()}
            aria-label="关闭 AI 助教"
          >
            ×
          </button>
        </div>
        <div className="ai-panel-controls">
          <label>
            思考档位
            <select
              value={thinkingLevel}
              onChange={(event) => setThinkingLevel(event.target.value)}
              disabled={busy}
            >
              <option value="none">无</option>
              <option value="low">低</option>
              <option value="high">高（默认）</option>
              <option value="max">最高</option>
            </select>
          </label>
          <button
            type="button"
            className="ai-panel-new-session"
            disabled={busy}
            onClick={() => {
              setSessionId(undefined);
              sessionByPage.delete(pageKey);
              persistMessages([]);
            }}
          >
            新会话
          </button>
        </div>
        <div className="ai-panel-messages" role="log" aria-live="polite">
          {messages.length === 0 && (
            <div className="ai-panel-empty">
              围绕当前页面或团队文档提问，回答会附带可跳转的小节链接。
            </div>
          )}
          {messages.map((message) => (
            <div
              key={message.id}
              className={`ai-message ai-message-${message.role}`}
            >
              {message.role === "assistant" && message.thinking && (
                <details className="ai-message-thinking" open={message.streaming}>
                  <summary>思考过程</summary>
                  <pre>{message.thinking}</pre>
                </details>
              )}
              {message.role === "assistant" && message.tools.length > 0 && (
                <ul className="ai-tool-steps">
                  {message.tools.map((tool, index) => (
                    <li key={`${tool.name}-${index}`} data-state={tool.ok === undefined ? "running" : tool.ok ? "ok" : "error"}>
                      {tool.name}
                      {tool.ok === undefined ? " …" : tool.ok ? " ✓" : ` ✗ ${tool.error || ""}`}
                    </li>
                  ))}
                </ul>
              )}
              <div className="ai-message-content">
                {message.content || (message.streaming ? "正在思考…" : "")}
              </div>
              {message.error && (
                <div className="ai-message-error">{message.error}</div>
              )}
              {message.interrupted && (
                <div className="ai-message-interrupted">
                  回答已中断，可点击重新生成继续。
                </div>
              )}
              {message.role === "assistant" && message.messageId && (
                <div className="ai-message-actions">
                  <button
                    type="button"
                    className={message.feedback === "up" ? "active" : ""}
                    onClick={() => submitFeedback(message, "up")}
                    aria-label="赞"
                  >
                    👍
                  </button>
                  <button
                    type="button"
                    className={message.feedback === "down" ? "active" : ""}
                    onClick={() => submitFeedback(message, "down")}
                    aria-label="踩"
                  >
                    👎
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
        <div className="ai-panel-composer">
          <textarea
            value={draft}
            onChange={(event) => {
              const value = event.target.value;
              setDraft(value);
              draftByPage.set(pageKey, value);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                void runChat(false);
              }
            }}
            rows={3}
            placeholder="输入问题，Enter 发送，Shift+Enter 换行"
            disabled={busy}
          />
          <div className="ai-panel-actions">
            {canRegenerate && (
              <button
                type="button"
                onClick={() => void runChat(true)}
                disabled={busy}
              >
                重新生成
              </button>
            )}
            <button
              type="button"
              className="ai-panel-send"
              onClick={() => void runChat(false)}
              disabled={busy || !draft.trim()}
            >
              {busy ? "生成中…" : "发送"}
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
