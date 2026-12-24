import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ActionIcon, Button, Loader, Select, Textarea, Tooltip } from "@mantine/core";
import {
  IconCheck,
  IconCopy,
  IconLoader2,
  IconPlayerStop,
  IconRefresh,
  IconShare,
  IconThumbDown,
  IconThumbUp,
  IconVolume,
  IconVolumeOff,
  IconX,
} from "@tabler/icons-react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import "./ai-panel.css";
import "./ai-i18n";
import AiAssistantEntry from "@/features/ai-assistant/ai-entry.tsx";
import {
  isInternalAssistantLink,
  markdownToPlainText,
  renderAssistantMarkdown,
} from "./ai-markdown";

type ToolStep = { name: string; ok?: boolean; error?: string };

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  thinking: string;
  tools: ToolStep[];
  interrupted?: boolean;
  stopped?: boolean;
  error?: string;
  messageId?: string;
  feedback?: "up" | "down";
  streaming?: boolean;
};

type SessionSummary = {
  id: string;
  title?: string;
  updated_at?: number;
};

const draftByPage = new Map<string, string>();
const sessionByPage = new Map<string, string>();
const messagesByPage = new Map<string, ChatMessage[]>();
let panelOpenGlobal = false;
const openListeners = new Set<(open: boolean) => void>();

const SPEECH_EVENT = "ai-panel-speech-change";
let activeSpeechId: string | null = null;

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

function stopSpeech(): void {
  if (typeof window !== "undefined" && "speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
  activeSpeechId = null;
}

function emitSpeechChange(id: string | null): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(SPEECH_EVENT, { detail: id }));
  }
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to legacy path
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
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

type MessageActionsProps = {
  messageRefId: string;
  text: string;
  messageId?: string;
  feedback?: "up" | "down";
  onFeedback?: (messageId: string, value: "up" | "down") => void;
};

function MessageActions({
  messageRefId,
  text,
  messageId,
  feedback,
  onFeedback,
}: MessageActionsProps) {
  const { t, i18n } = useTranslation("aiAssistant");
  const [copied, setCopied] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const copyTimer = useRef<number | null>(null);

  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<string | null>).detail;
      setSpeaking(detail === messageRefId);
    };
    window.addEventListener(SPEECH_EVENT, handler);
    return () => window.removeEventListener(SPEECH_EVENT, handler);
  }, [messageRefId]);

  useEffect(
    () => () => {
      if (copyTimer.current) window.clearTimeout(copyTimer.current);
    },
    [],
  );

  const canRead =
    typeof window !== "undefined" &&
    "speechSynthesis" in window &&
    typeof SpeechSynthesisUtterance !== "undefined";
  const canShare =
    typeof navigator !== "undefined" &&
    (typeof navigator.share === "function" || !!navigator.clipboard);

  const flashCopied = () => {
    setCopied(true);
    if (copyTimer.current) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopied(false), 1500);
  };

  const handleCopy = async () => {
    if (await copyText(text)) flashCopied();
  };

  const handleRead = () => {
    if (!canRead) return;
    if (speaking) {
      stopSpeech();
      emitSpeechChange(null);
      return;
    }
    stopSpeech();
    const plain = markdownToPlainText(text);
    if (!plain.trim()) return;
    const utterance = new SpeechSynthesisUtterance(plain);
    utterance.lang = i18n.resolvedLanguage || i18n.language || "zh-CN";
    const finish = () => {
      if (activeSpeechId === messageRefId) {
        activeSpeechId = null;
        emitSpeechChange(null);
      }
    };
    utterance.onend = finish;
    utterance.onerror = finish;
    activeSpeechId = messageRefId;
    window.speechSynthesis.speak(utterance);
    emitSpeechChange(messageRefId);
  };

  const handleShare = async () => {
    const plain = markdownToPlainText(text);
    const url = typeof window !== "undefined" ? window.location.href : "";
    try {
      if (typeof navigator.share === "function") {
        await navigator.share({ title: t("aiAssistant.title"), text: plain, url });
        return;
      }
    } catch (error: any) {
      if (error?.name === "AbortError") return;
    }
    if (navigator.clipboard && (await copyText(`${plain}\n\n${url}`))) {
      flashCopied();
    }
  };

  return (
    <div className="ai-message-actions">
      <Tooltip label={copied ? t("aiAssistant.actions.copied") : t("aiAssistant.actions.copy")} withArrow>
        <ActionIcon
          variant="subtle"
          color="gray"
          size="sm"
          aria-label={t("aiAssistant.actions.copy")}
          onClick={() => void handleCopy()}
        >
          {copied ? <IconCheck size={16} stroke={1.75} /> : <IconCopy size={16} stroke={1.75} />}
        </ActionIcon>
      </Tooltip>
      {messageId && onFeedback && (
        <>
          <Tooltip label={t("aiAssistant.actions.like")} withArrow>
            <ActionIcon
              variant={feedback === "up" ? "light" : "subtle"}
              color="blue"
              size="sm"
              aria-label={t("aiAssistant.actions.like")}
              aria-pressed={feedback === "up"}
              onClick={() => onFeedback(messageId, "up")}
            >
              <IconThumbUp size={16} stroke={1.75} />
            </ActionIcon>
          </Tooltip>
          <Tooltip label={t("aiAssistant.actions.dislike")} withArrow>
            <ActionIcon
              variant={feedback === "down" ? "light" : "subtle"}
              color="blue"
              size="sm"
              aria-label={t("aiAssistant.actions.dislike")}
              aria-pressed={feedback === "down"}
              onClick={() => onFeedback(messageId, "down")}
            >
              <IconThumbDown size={16} stroke={1.75} />
            </ActionIcon>
          </Tooltip>
        </>
      )}
      {canRead && (
        <Tooltip
          label={speaking ? t("aiAssistant.actions.stopRead") : t("aiAssistant.actions.read")}
          withArrow
        >
          <ActionIcon
            variant={speaking ? "light" : "subtle"}
            color="blue"
            size="sm"
            aria-label={speaking ? t("aiAssistant.actions.stopRead") : t("aiAssistant.actions.read")}
            aria-pressed={speaking}
            onClick={handleRead}
          >
            {speaking ? <IconVolumeOff size={16} stroke={1.75} /> : <IconVolume size={16} stroke={1.75} />}
          </ActionIcon>
        </Tooltip>
      )}
      {canShare && (
        <Tooltip label={t("aiAssistant.actions.share")} withArrow>
          <ActionIcon
            variant="subtle"
            color="gray"
            size="sm"
            aria-label={t("aiAssistant.actions.share")}
            onClick={() => void handleShare()}
          >
            <IconShare size={16} stroke={1.75} />
          </ActionIcon>
        </Tooltip>
      )}
    </div>
  );
}

function WelcomeMessage() {
  const { t } = useTranslation("aiAssistant");
  const text = t("aiAssistant.welcome");
  return (
    <div className="ai-message ai-message-assistant ai-welcome-message">
      <div className="ai-welcome-text">{text}</div>
      <MessageActions messageRefId="welcome" text={text} />
    </div>
  );
}

type AssistantMessageProps = {
  message: ChatMessage;
  isLast: boolean;
  busy: boolean;
  onFeedback: (messageId: string, value: "up" | "down") => void;
  onRegenerate: () => void;
  onMarkdownClick: (event: React.MouseEvent<HTMLDivElement>) => void;
};

function AssistantMessage({
  message,
  isLast,
  busy,
  onFeedback,
  onRegenerate,
  onMarkdownClick,
}: AssistantMessageProps) {
  const { t } = useTranslation("aiAssistant");
  const html = useMemo(() => renderAssistantMarkdown(message.content), [message.content]);
  const showRegenerate =
    isLast && !busy && !message.streaming && (message.interrupted || message.stopped || Boolean(message.error));

  return (
    <div className="ai-message ai-message-assistant">
      {message.thinking && (
        <details className="ai-message-thinking" open={Boolean(message.streaming)}>
          <summary>{t("aiAssistant.status.thinking")}</summary>
          <pre>{message.thinking}</pre>
        </details>
      )}
      {message.tools.length > 0 && (
        <ul className="ai-tool-steps">
          {message.tools.map((tool, index) => {
            const state = tool.ok === undefined ? "running" : tool.ok ? "ok" : "error";
            return (
              <li key={`${tool.name}-${index}`} className="ai-tool-step" data-state={state}>
                {state === "running" && <IconLoader2 size={13} className="ai-spin" />}
                {state === "ok" && <IconCheck size={13} />}
                {state === "error" && <IconX size={13} />}
                <span className="ai-tool-name">{tool.name}</span>
                {state === "error" && tool.error && (
                  <span className="ai-tool-error">{tool.error}</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {message.content ? (
        <div
          className="ai-markdown"
          data-streaming={message.streaming ? "true" : "false"}
          onClick={onMarkdownClick}
          dangerouslySetInnerHTML={{ __html: html }}
        />
      ) : message.streaming ? (
        <div className="ai-panel-pending">
          <IconLoader2 size={15} className="ai-spin" />
          <span>{t("aiAssistant.status.thinkingPending")}</span>
        </div>
      ) : null}
      {message.error && <div className="ai-message-error">{message.error}</div>}
      {message.interrupted && (
        <div className="ai-message-interrupted">{t("aiAssistant.status.interrupted")}</div>
      )}
      {message.stopped && (
        <div className="ai-message-interrupted">{t("aiAssistant.status.stopped")}</div>
      )}
      {!message.streaming && message.content && (
        <MessageActions
          messageRefId={message.id}
          text={message.content}
          messageId={message.messageId}
          feedback={message.feedback}
          onFeedback={onFeedback}
        />
      )}
      {showRegenerate && (
        <div className="ai-message-regenerate">
          <Button
            variant="light"
            size="xs"
            leftSection={<IconRefresh size={14} />}
            onClick={onRegenerate}
          >
            {t("aiAssistant.actions.regenerate")}
          </Button>
        </div>
      )}
    </div>
  );
}

export default function AiAssistantPanel({ pageId }: { pageId?: string }) {
  const pageKey = pageId || "global";
  const { t } = useTranslation("aiAssistant");
  const navigate = useNavigate();
  const [open, setOpen] = useState(panelOpenGlobal);
  const [messages, setMessages] = useState<ChatMessage[]>(
    () => messagesByPage.get(pageKey) || [],
  );
  const [draft, setDraft] = useState<string>(() => draftByPage.get(pageKey) || "");
  const [sessionId, setSessionId] = useState<string | undefined>(() =>
    sessionByPage.get(pageKey),
  );
  const [thinkingLevel, setThinkingLevel] = useState<string>("high");
  const [busy, setBusy] = useState(false);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [sessionNotice, setSessionNotice] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const messagesRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const stickToBottomRef = useRef(true);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const prevOpenRef = useRef(open);

  const scrollToBottom = useCallback(() => {
    const element = messagesRef.current;
    if (!element) return;
    element.scrollTop = element.scrollHeight;
  }, []);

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
    setSessionNotice("");
    stickToBottomRef.current = true;
  }, [pageKey]);

  useEffect(() => {
    if (open && !prevOpenRef.current) {
      previousFocusRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      window.setTimeout(() => textareaRef.current?.focus(), 20);
    } else if (!open && prevOpenRef.current) {
      stopSpeech();
      emitSpeechChange(null);
      previousFocusRef.current?.focus?.();
    }
    prevOpenRef.current = open;
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setPanelOpen(false);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open]);

  useEffect(
    () => () => {
      stopSpeech();
      emitSpeechChange(null);
    },
    [],
  );

  const loadSessions = useCallback(async () => {
    try {
      const response = await fetch("/ai/sessions", { credentials: "include" });
      if (!response.ok) throw new Error();
      const body = await response.json();
      setSessions(Array.isArray(body?.sessions) ? body.sessions : []);
      setSessionNotice("");
    } catch {
      setSessionNotice(t("aiAssistant.session.loadFailed"));
    }
  }, [t]);

  useEffect(() => {
    if (open) void loadSessions();
  }, [open, pageKey, loadSessions]);

  useEffect(() => {
    if (!open || !stickToBottomRef.current) return;
    scrollToBottom();
  }, [messages, open, scrollToBottom]);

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

  const resetConversation = () => {
    stopSpeech();
    emitSpeechChange(null);
    setSessionId(undefined);
    sessionByPage.delete(pageKey);
    persistMessages([]);
    setSessionNotice("");
    stickToBottomRef.current = true;
  };

  const loadHistory = async (id: string) => {
    setHistoryLoading(true);
    setSessionNotice("");
    stopSpeech();
    emitSpeechChange(null);
    try {
      const response = await fetch(`/ai/sessions/${id}/messages`, {
        credentials: "include",
      });
      if (!response.ok) throw new Error();
      const body = await response.json();
      const raw = Array.isArray(body?.messages) ? body.messages : [];
      const mapped: ChatMessage[] = raw
        .filter(
          (item: any) =>
            item?.role === "user" ||
            (item?.role === "assistant" && (item?.content || item?.reasoning_content)),
        )
        .map((item: any, index: number) => ({
          id: `hist_${id}_${index}_${item?.id || ""}`,
          role: item.role === "user" ? "user" : "assistant",
          content: typeof item.content === "string" ? item.content : "",
          thinking:
            typeof item.reasoning_content === "string" ? item.reasoning_content : "",
          tools: Array.isArray(item.tool_calls)
            ? item.tool_calls.map((call: any) => ({
                name: call?.name || call?.function?.name || "tool",
                ok: true,
              }))
            : [],
          messageId: typeof item.id === "string" ? item.id : undefined,
          feedback:
            item.feedback === "up" || item.feedback === "down"
              ? item.feedback
              : undefined,
        }));
      persistMessages(mapped);
      setSessionId(id);
      sessionByPage.set(pageKey, id);
      stickToBottomRef.current = true;
      window.requestAnimationFrame(scrollToBottom);
    } catch {
      setSessionNotice(t("aiAssistant.session.messagesFailed"));
    } finally {
      setHistoryLoading(false);
    }
  };

  const handleSessionChange = (value: string | null) => {
    if (!value || busy) return;
    if (value === "__new__") {
      resetConversation();
      return;
    }
    if (value === "__current__") return;
    if (value === sessionId) return;
    void loadHistory(value);
  };

  const runChat = async (regenerate: boolean) => {
    if (busy) return;
    const question = regenerate ? "" : draft.trim();
    if (!regenerate && !question) return;
    stopSpeech();
    emitSpeechChange(null);
    stickToBottomRef.current = true;
    setSessionNotice("");
    const assistantId = uid();
    const baseMessages = regenerate ? messages.slice(0, messages.length - 1) : messages;
    const withUser = regenerate
      ? baseMessages
      : [
          ...baseMessages,
          {
            id: uid(),
            role: "user",
            content: question,
            thinking: "",
            tools: [],
          } as ChatMessage,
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
    const pendingThinking = { text: "", timer: 0 as number };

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
        void loadSessions();
      } else if (event === "error") {
        terminal = true;
        flushThinking();
        updateAssistant(assistantId, (message) => ({
          ...message,
          streaming: false,
          error: data.message || t("aiAssistant.status.error"),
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
        let detail = t("aiAssistant.status.requestFailed", { status: response.status });
        try {
          const body = await response.json();
          if (body?.detail) detail = String(body.detail);
        } catch {
          // keep default message
        }
        if (response.status === 409) {
          detail = t("aiAssistant.status.conflict");
        }
        throw new Error(detail);
      }
      if (!response.body) {
        throw new Error(t("aiAssistant.status.streamUnsupported"));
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
      if (error?.name === "AbortError") {
        updateAssistant(assistantId, (message) => ({
          ...message,
          streaming: false,
          stopped: true,
        }));
      } else {
        updateAssistant(assistantId, (message) => ({
          ...message,
          streaming: false,
          error: error?.message || t("aiAssistant.status.loadFailed"),
        }));
      }
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  const stopGeneration = () => {
    abortRef.current?.abort();
  };

  const submitFeedback = async (messageId: string, value: "up" | "down") => {
    if (!sessionId) return;
    try {
      const response = await fetch(`/ai/sessions/${sessionId}/feedback`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message_id: messageId, value }),
      });
      if (response.ok) {
        setMessages((previous) => {
          const next = previous.map((message) =>
            message.messageId === messageId ? { ...message, feedback: value } : message,
          );
          messagesByPage.set(pageKey, next);
          return next;
        });
      }
    } catch {
      // feedback failure is non-blocking
    }
  };

  const handleMarkdownClick = (event: React.MouseEvent<HTMLDivElement>) => {
    const anchor = (event.target as HTMLElement).closest("a");
    if (!anchor) return;
    const href = anchor.getAttribute("href") || "";
    if (isInternalAssistantLink(href)) {
      event.preventDefault();
      navigate(href);
    }
  };

  const sessionOptions = useMemo(() => {
    const options: { value: string; label: string }[] = [];
    if (!sessionId) {
      options.push({ value: "__current__", label: t("aiAssistant.session.current") });
    }
    const hasCurrent = Boolean(sessionId && sessions.some((item) => item.id === sessionId));
    if (sessionId && !hasCurrent) {
      const firstQuestion = messages.find((message) => message.role === "user")?.content.trim();
      options.push({
        value: sessionId,
        label: firstQuestion ? firstQuestion.slice(0, 40) : t("aiAssistant.session.current"),
      });
    }
    for (const item of sessions) {
      const title = (item.title || "").trim().slice(0, 40);
      options.push({
        value: item.id,
        label: title || t("aiAssistant.session.current"),
      });
    }
    options.push({ value: "__new__", label: `＋ ${t("aiAssistant.session.new")}` });
    return options;
  }, [sessionId, sessions, messages, t]);

  const thinkingOptions = useMemo(
    () => [
      { value: "none", label: t("aiAssistant.thinking.none") },
      { value: "low", label: t("aiAssistant.thinking.low") },
      { value: "high", label: t("aiAssistant.thinking.high") },
      { value: "max", label: t("aiAssistant.thinking.max") },
    ],
    [t],
  );

  const handleMessagesScroll = () => {
    const element = messagesRef.current;
    if (!element) return;
    stickToBottomRef.current =
      element.scrollHeight - element.scrollTop - element.clientHeight <= 80;
  };

  return (
    <>
      <AiAssistantEntry variant="floating" />
      <aside
        className="ai-panel-drawer"
        data-open={open ? "true" : "false"}
        aria-hidden={!open}
        role="dialog"
        aria-modal={open ? "true" : undefined}
        aria-label={t("aiAssistant.title")}
      >
        <header className="ai-panel-header">
          <div className="ai-panel-title">{t("aiAssistant.title")}</div>
          <Tooltip label={t("aiAssistant.close")} withArrow>
            <ActionIcon
              variant="subtle"
              color="blue"
              size="md"
              className="ai-panel-close"
              onClick={() => setPanelOpen(false)}
              aria-label={t("aiAssistant.close")}
            >
              <IconX size={20} stroke={2} />
            </ActionIcon>
          </Tooltip>
        </header>
        <div
          ref={messagesRef}
          className="ai-panel-messages"
          role="log"
          aria-live="polite"
          onScroll={handleMessagesScroll}
        >
          {messages.length === 0 && !historyLoading && <WelcomeMessage />}
          {historyLoading && (
            <div className="ai-panel-loading">
              <Loader size="sm" aria-label={t("aiAssistant.session.label")} />
            </div>
          )}
          {messages.map((message, index) =>
            message.role === "user" ? (
              <div key={message.id} className="ai-message ai-message-user">
                {message.content}
              </div>
            ) : (
              <AssistantMessage
                key={message.id}
                message={message}
                isLast={index === messages.length - 1}
                busy={busy}
                onFeedback={(messageId, value) => void submitFeedback(messageId, value)}
                onRegenerate={() => void runChat(true)}
                onMarkdownClick={handleMarkdownClick}
              />
            ),
          )}
        </div>
        <div className="ai-panel-composer-area">
          <div className="ai-panel-controls">
            <div className="ai-panel-control">
              <span className="ai-panel-control-label">{t("aiAssistant.session.label")}</span>
              <Select
                className="ai-panel-select-session"
                size="xs"
                radius="md"
                value={sessionId || "__current__"}
                data={sessionOptions}
                onChange={handleSessionChange}
                disabled={busy || historyLoading}
                allowDeselect={false}
                comboboxProps={{ withinPortal: false }}
                aria-label={t("aiAssistant.session.label")}
              />
            </div>
            <div className="ai-panel-control">
              <span className="ai-panel-control-label">{t("aiAssistant.thinking.label")}</span>
              <Select
                className="ai-panel-select-thinking"
                size="xs"
                radius="md"
                value={thinkingLevel}
                data={thinkingOptions}
                onChange={(value) => {
                  if (value) setThinkingLevel(value);
                }}
                disabled={busy}
                allowDeselect={false}
                comboboxProps={{ withinPortal: false }}
                aria-label={t("aiAssistant.thinking.label")}
              />
            </div>
          </div>
          {sessionNotice && (
            <div className="ai-panel-notice" role="status">
              {sessionNotice}
            </div>
          )}
          <div className="ai-panel-composer-row">
            <Textarea
              ref={textareaRef}
              className="ai-panel-textarea"
              value={draft}
              onChange={(event) => {
                const value = event.target.value;
                setDraft(value);
                draftByPage.set(pageKey, value);
              }}
              onKeyDown={(event) => {
                if (
                  event.key === "Enter" &&
                  !event.shiftKey &&
                  !event.nativeEvent.isComposing &&
                  event.keyCode !== 229
                ) {
                  event.preventDefault();
                  void runChat(false);
                }
              }}
              autosize
              minRows={1}
              maxRows={6}
              placeholder={t("aiAssistant.composer.placeholder")}
              disabled={busy || historyLoading}
              aria-label={t("aiAssistant.composer.placeholder")}
            />
            {busy ? (
              <Button
                variant="default"
                size="sm"
                radius="md"
                className="ai-panel-stop"
                leftSection={<IconPlayerStop size={15} />}
                onClick={stopGeneration}
              >
                {t("aiAssistant.actions.stop")}
              </Button>
            ) : (
              <Button
                variant="filled"
                color="blue"
                size="sm"
                radius="md"
                className="ai-panel-send"
                onClick={() => void runChat(false)}
                disabled={!draft.trim() || historyLoading}
              >
                {t("aiAssistant.actions.send")}
              </Button>
            )}
          </div>
        </div>
      </aside>
    </>
  );
}
