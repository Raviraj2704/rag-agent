import { memo, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowUp,
  Calculator,
  Check,
  ChevronDown,
  Copy,
  FileText,
  Globe,
  LoaderCircle,
  RefreshCw,
  Search,
  Sparkles,
  Square,
  TriangleAlert,
  X,
} from "lucide-react";
import * as api from "./api.js";

let counter = 0;
const uid = () => `m${Date.now()}-${counter++}`;

const SUGGESTIONS = [
  "Summarize my documents in a few bullet points",
  "What are the key dates or deadlines mentioned?",
  "List the main topics covered, with page numbers",
];

const STEP_ICONS = { search_documents: Search, web_search: Globe, calculator: Calculator };

const safeUrl = (url) => (/^(https?:|mailto:|cite:)/i.test(url) ? url : "");

function domainOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

// ---------- source sheet (bottom sheet on phones, side panel on desktop) ----------
function SourceSheet({ source, onClose }) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const isWeb = source.type === "web";
  return (
    <div className="fixed inset-0 z-50" role="dialog" aria-modal="true" aria-label="Source">
      <button type="button" aria-label="Close source" className="fade absolute inset-0 bg-black/40" onClick={onClose} />
      <div className="sheet absolute inset-x-0 bottom-0 flex max-h-[78dvh] flex-col rounded-t-3xl border border-line bg-surface shadow-2xl md:inset-y-0 md:left-auto md:right-0 md:max-h-none md:w-[440px] md:rounded-none md:rounded-l-3xl">
        <div className="flex items-start gap-3 border-b border-line p-4">
          <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-soft text-primary">
            {isWeb ? <Globe className="size-5" /> : <FileText className="size-5" />}
          </div>
          <div className="min-w-0 flex-1">
            <p className="truncate font-display text-base font-semibold">
              {isWeb ? source.title : source.filename}
            </p>
            <p className="mt-0.5 text-sm text-muted">
              {isWeb ? domainOf(source.url) : `Page ${source.page}`}
              <span className="font-mono"> · source [{source.ref}]</span>
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="grid size-10 place-items-center rounded-lg text-muted hover:bg-bg hover:text-ink"
          >
            <X className="size-5" />
          </button>
        </div>
        <div className="thin-scroll flex-1 overflow-y-auto p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
          <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">Passage used for the answer</p>
          <blockquote className="whitespace-pre-wrap rounded-xl border-l-4 border-primary bg-soft px-4 py-3 text-[15px] leading-relaxed">
            {source.content}
          </blockquote>
          {isWeb && source.url && (
            <a
              href={source.url}
              target="_blank"
              rel="noopener noreferrer"
              className="mt-4 flex h-12 items-center justify-center rounded-xl bg-primary text-sm font-semibold text-white hover:bg-strong"
            >
              Open page
            </a>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------- one assistant answer ----------
const AssistantMessage = memo(function AssistantMessage({ message, onOpenSource }) {
  const [copied, setCopied] = useState(false);
  const sources = message.sources || [];
  const byRef = useMemo(() => new Map(sources.map((s) => [s.ref, s])), [sources]);

  const markdown = useMemo(
    () =>
      message.content.replace(/\[(\d+)\]/g, (full, n) =>
        message.pending || byRef.has(Number(n)) ? `[${n}](cite:${n})` : full
      ),
    [message.content, message.pending, byRef]
  );

  const components = useMemo(
    () => ({
      a({ href, children }) {
        if (href?.startsWith("cite:")) {
          const n = Number(href.slice(5));
          const source = byRef.get(n);
          return (
            <button
              type="button"
              disabled={!source}
              onClick={() => source && onOpenSource(source)}
              title={source ? (source.type === "web" ? source.title : `${source.filename}, page ${source.page}`) : undefined}
              aria-label={`Source ${n}`}
              className="mx-0.5 inline-grid h-[1.45rem] min-w-[1.45rem] -translate-y-px place-items-center rounded-md bg-soft px-1 font-mono text-[11px] font-medium text-strong align-baseline transition enabled:hover:bg-primary enabled:hover:text-white disabled:opacity-70"
            >
              {n}
            </button>
          );
        }
        return (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {children}
          </a>
        );
      },
    }),
    [byRef, onOpenSource]
  );

  const steps = (message.steps || []).filter((s, i, all) => s.step !== "thinking" || i === all.length - 1);
  const showSteps = message.pending ? steps.length > 0 : steps.some((s) => s.step !== "thinking");
  const cited = sources.filter((s) => s.cited);

  async function copy() {
    try {
      await navigator.clipboard.writeText(message.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard may be blocked */
    }
  }

  return (
    <div className="flex gap-3">
      <div className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-full bg-primary text-white">
        <Sparkles className="size-4" />
      </div>
      <div className="min-w-0 flex-1">
        {showSteps && (
          <ul className="mb-2 space-y-1 text-[13px] text-muted" aria-label="Agent steps">
            {steps.map((s, i) => {
              const active = message.pending && !message.content && i === steps.length - 1;
              const Icon = STEP_ICONS[s.tool];
              return (
                <li key={i} className="flex items-center gap-2">
                  {active ? (
                    <LoaderCircle className="size-3.5 shrink-0 animate-spin text-primary" />
                  ) : Icon ? (
                    <Icon className="size-3.5 shrink-0" />
                  ) : (
                    <Check className="size-3.5 shrink-0 text-ok" />
                  )}
                  <span className="min-w-0 truncate">
                    {s.label}
                    {s.query && <span className="font-mono"> “{s.query}”</span>}
                  </span>
                </li>
              );
            })}
          </ul>
        )}

        {message.content ? (
          <div className="md break-words text-[15px]">
            <ReactMarkdown remarkPlugins={[remarkGfm]} urlTransform={safeUrl} components={components}>
              {markdown}
            </ReactMarkdown>
            {message.pending && <span className="cursor" aria-hidden="true" />}
          </div>
        ) : (
          message.pending &&
          !showSteps && <span className="inline-flex gap-1 py-2" aria-label="Thinking"><span className="cursor" /></span>
        )}

        {cited.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2" aria-label="Sources">
            {cited.map((s) => (
              <button
                key={s.ref}
                type="button"
                onClick={() => onOpenSource(s)}
                className="flex max-w-full items-center gap-1.5 rounded-full border border-line bg-surface px-3 py-1.5 text-xs transition hover:border-primary hover:text-strong"
              >
                <span className="font-mono font-medium text-strong">{s.ref}</span>
                {s.type === "web" ? <Globe className="size-3.5 shrink-0" /> : <FileText className="size-3.5 shrink-0" />}
                <span className="truncate">
                  {s.type === "web" ? domainOf(s.url) : `${s.filename} · p.${s.page}`}
                </span>
              </button>
            ))}
          </div>
        )}

        {!message.pending && message.content && (
          <button
            type="button"
            onClick={copy}
            className="mt-2 inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-xs text-muted transition hover:bg-bg hover:text-ink"
          >
            {copied ? <Check className="size-3.5 text-ok" /> : <Copy className="size-3.5" />}
            {copied ? "Copied" : "Copy"}
          </button>
        )}
      </div>
    </div>
  );
});

// ---------- chat screen ----------
export default function Chat({ conversationId, documents, totalDocs, onCreated, onTitle, onDone, onOpenDocs }) {
  const [messages, setMessages] = useState([]);
  const [loading, setLoading] = useState(Boolean(conversationId));
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState([]);
  const [scopeOpen, setScopeOpen] = useState(false);
  const [sourceView, setSourceView] = useState(null);

  const cidRef = useRef(conversationId);
  const abortRef = useRef(null);
  const lastRef = useRef("");
  const scrollRef = useRef(null);
  const stickRef = useRef(true);
  const textareaRef = useRef(null);

  // Load an existing conversation once, when this screen opens.
  useEffect(() => {
    if (!conversationId) return undefined;
    let alive = true;
    api
      .getConversation(conversationId)
      .then((conv) => {
        if (!alive) return;
        setMessages(
          conv.messages.map((m) => ({ key: `s${m.id}`, id: m.id, role: m.role, content: m.content, sources: m.sources || [] }))
        );
      })
      .catch((err) => alive && setError(err.message))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Stop any running stream when this screen goes away.
  useEffect(() => () => abortRef.current?.abort(), []);

  // Keep the newest text in view unless the reader scrolled up.
  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [messages, streaming, error]);

  // Auto-grow the composer.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [input]);

  const activeScope = selected.filter((id) => documents.some((d) => d.id === id));

  function onScroll() {
    const el = scrollRef.current;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 140;
  }

  const patchLast = (fn) =>
    setMessages((list) => {
      if (!list.length) return list;
      const copy = list.slice();
      copy[copy.length - 1] = fn(copy[copy.length - 1]);
      return copy;
    });

  async function send(text, { retry = false } = {}) {
    const message = text.trim();
    if (!message || streaming) return;
    lastRef.current = message;
    setError("");
    setInput("");
    setScopeOpen(false);
    stickRef.current = true;

    setMessages((list) => {
      const base = retry && list.length && list[list.length - 1].role === "user" ? list.slice(0, -1) : list;
      return [
        ...base,
        { key: uid(), role: "user", content: message },
        { key: uid(), role: "assistant", content: "", sources: [], steps: [], pending: true },
      ];
    });
    setStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;
    let streamError = "";
    let finished = false;

    try {
      if (!cidRef.current) {
        const conv = await api.createConversation();
        cidRef.current = conv.id;
        onCreated?.(conv);
      }
      await api.streamMessage(cidRef.current, {
        message,
        documentIds: activeScope,
        signal: controller.signal,
        onEvent: (event, data) => {
          if (event === "meta") onTitle?.(data.conversation_id, data.title);
          else if (event === "status")
            patchLast((m) => ({
              ...m,
              steps: [...(m.steps || []).filter((s) => s.step !== "thinking"), { step: data.step, tool: data.tool, label: data.label, query: data.query }],
            }));
          else if (event === "token") patchLast((m) => ({ ...m, content: m.content + data.text }));
          else if (event === "sources") patchLast((m) => ({ ...m, sources: data.sources || [] }));
          else if (event === "done") {
            finished = true;
            patchLast((m) => ({ ...m, id: data.message_id ?? m.id, content: data.answer || m.content, pending: false }));
          } else if (event === "error") streamError = data.message || "Something went wrong.";
        },
      });
      if (!finished && !streamError) streamError = "The connection was interrupted. Please try again.";
    } catch (err) {
      if (err?.name !== "AbortError") streamError = err.message;
    } finally {
      // Settle the placeholder: keep partial text, drop it if nothing arrived.
      setMessages((list) => {
        const last = list[list.length - 1];
        if (!last || last.role !== "assistant" || !last.pending) return list;
        if (!last.content) return list.slice(0, -1);
        return [...list.slice(0, -1), { ...last, pending: false }];
      });
      if (streamError) setError(streamError);
      setStreaming(false);
      abortRef.current = null;
      onDone?.();
    }
  }

  function stop() {
    abortRef.current?.abort();
  }

  function onKeyDown(e) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      send(input);
    }
  }

  const empty = !loading && messages.length === 0;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div ref={scrollRef} onScroll={onScroll} className="thin-scroll min-h-0 flex-1 overflow-y-auto" role="log" aria-live="off">
        <div className="mx-auto w-full max-w-3xl space-y-6 px-4 py-6">
          {loading && (
            <div className="space-y-4" aria-label="Loading conversation">
              <div className="skeleton ml-auto h-12 w-2/3" />
              <div className="skeleton h-24 w-5/6" />
              <div className="skeleton ml-auto h-12 w-1/2" />
            </div>
          )}

          {empty && (
            <div className="fade pt-6 text-center md:pt-14">
              <div className="mx-auto mb-4 grid size-14 place-items-center rounded-2xl bg-primary text-white shadow-lg shadow-primary/30">
                <Sparkles className="size-7" />
              </div>
              <h2 className="font-display text-2xl font-bold tracking-tight">What would you like to know?</h2>
              <p className="mx-auto mt-2 max-w-md text-muted">
                Ask a question and I'll search your documents, then answer with citations you can tap to verify.
              </p>
              {totalDocs === 0 ? (
                <button
                  type="button"
                  onClick={onOpenDocs}
                  className="mt-6 h-12 rounded-xl bg-primary px-6 text-base font-semibold text-white shadow-lg shadow-primary/25 hover:bg-strong"
                >
                  Upload your first document
                </button>
              ) : (
                <div className="mx-auto mt-6 grid max-w-xl gap-2">
                  {SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => send(s)}
                      className="rounded-xl border border-line bg-surface px-4 py-3 text-left text-[15px] transition hover:border-primary hover:bg-soft"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {messages.map((m) =>
            m.role === "user" ? (
              <div key={m.key} className="flex justify-end">
                <p className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-primary px-4 py-3 text-[15px] leading-relaxed text-white">
                  {m.content}
                </p>
              </div>
            ) : (
              <AssistantMessage key={m.key} message={m} onOpenSource={setSourceView} />
            )
          )}

          {error && (
            <div role="alert" className="fade flex items-start gap-3 rounded-2xl bg-danger-soft p-4 text-sm text-danger">
              <TriangleAlert className="mt-0.5 size-5 shrink-0" />
              <p className="min-w-0 flex-1">{error}</p>
              {lastRef.current && !streaming && (
                <button
                  type="button"
                  onClick={() => send(lastRef.current, { retry: true })}
                  className="flex h-9 shrink-0 items-center gap-1.5 rounded-lg bg-danger px-3 font-semibold text-white"
                >
                  <RefreshCw className="size-4" /> Retry
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="px-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-2">
        <div className="relative mx-auto w-full max-w-3xl">
          {scopeOpen && (
            <div className="fade thin-scroll absolute inset-x-0 bottom-full z-10 mb-2 max-h-64 overflow-y-auto rounded-2xl border border-line bg-surface p-2 shadow-xl">
              <button
                type="button"
                onClick={() => setSelected([])}
                className="flex h-12 w-full items-center justify-between rounded-xl px-3 text-left text-sm font-medium hover:bg-bg"
              >
                All documents {activeScope.length === 0 && <Check className="size-4 text-primary" />}
              </button>
              {documents.map((d) => {
                const on = activeScope.includes(d.id);
                return (
                  <button
                    key={d.id}
                    type="button"
                    onClick={() => setSelected(on ? activeScope.filter((id) => id !== d.id) : [...activeScope, d.id])}
                    className="flex h-12 w-full items-center gap-3 rounded-xl px-3 text-left text-sm hover:bg-bg"
                  >
                    <FileText className="size-4 shrink-0 text-muted" />
                    <span className="min-w-0 flex-1 truncate">{d.filename}</span>
                    {on && <Check className="size-4 shrink-0 text-primary" />}
                  </button>
                );
              })}
            </div>
          )}

          <form
            onSubmit={(e) => {
              e.preventDefault();
              send(input);
            }}
            className="rounded-2xl border border-line bg-surface shadow-lg shadow-black/5 transition focus-within:border-primary focus-within:ring-4 focus-within:ring-primary/15"
          >
            <textarea
              ref={textareaRef}
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              maxLength={2000}
              placeholder="Ask about your documents…"
              aria-label="Message"
              className="block min-h-14 w-full resize-none bg-transparent px-4 py-4 text-base leading-6 outline-none placeholder:text-muted/70"
            />
            <div className="flex items-center justify-between gap-2 px-2 pb-2">
              {documents.length > 0 ? (
                <button
                  type="button"
                  onClick={() => setScopeOpen((o) => !o)}
                  aria-expanded={scopeOpen}
                  className="flex h-10 max-w-[70%] items-center gap-1.5 rounded-lg px-2.5 text-sm text-muted transition hover:bg-bg hover:text-ink"
                >
                  <FileText className="size-4 shrink-0" />
                  <span className="truncate">
                    {activeScope.length === 0 ? "All documents" : `${activeScope.length} selected`}
                  </span>
                  <ChevronDown className={`size-4 shrink-0 transition ${scopeOpen ? "rotate-180" : ""}`} />
                </button>
              ) : (
                <span />
              )}
              {streaming ? (
                <button
                  type="button"
                  onClick={stop}
                  aria-label="Stop generating"
                  className="grid size-11 place-items-center rounded-xl bg-ink text-bg transition active:scale-95"
                >
                  <Square className="size-4 fill-current" />
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!input.trim()}
                  aria-label="Send message"
                  className="grid size-11 place-items-center rounded-xl bg-primary text-white shadow-md shadow-primary/30 transition enabled:hover:bg-strong enabled:active:scale-95 disabled:opacity-40"
                >
                  <ArrowUp className="size-5" />
                </button>
              )}
            </div>
          </form>
          <p className="mt-2 text-center text-xs text-muted">Answers come from your documents. Check the cited sources.</p>
        </div>
      </div>

      {sourceView && <SourceSheet source={sourceView} onClose={() => setSourceView(null)} />}
    </div>
  );
}
