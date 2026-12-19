import React, { useEffect, useRef, useState } from "react";
import "./AskRaahi.css";

/**
 * Ask RAAHI: a floating mini chat (round button, bottom-right) that opens a small chat window on
 * top of the current page; it never navigates away. Contract: docs/ASSISTANT.md.
 *
 * Self-contained (own request code and styles). Mount it ONCE at the app root, after <main>:
 *   <AskRaahi tripId={trip?.trip_id ?? null} isOffline={isOffline} />
 * Mounted at the root, the conversation survives switching between Mode A and Mode B.
 * Answers come only from POST /api/assistant, which reads the given trip's own stored data.
 */

export const MAX_QUESTION_CHARS = 500;
const DEFAULT_ASSISTANT_API_BASE_URL = "https://81h8j3f795.execute-api.ap-southeast-2.amazonaws.com";
const REQUEST_TIMEOUT_MS = 12000;
const UNAVAILABLE = "The helper is unavailable right now. Please try again in a moment.";

export interface AssistantResponse {
  answer: string;
  summary: string;
  details: string[];
  intent: string;
  is_simulated: boolean;
  is_what_if: boolean;
  notice: string | null;
  facts_used: { name: string; value: unknown; source: string }[];
  suggestions: string[];
  context: { last_intent: string | null };
  trip_id: string | null;
  engine: string;
}

interface ChatMessage {
  id: number;
  role: "user" | "helper";
  summary: string;
  details: string[];
  isSimulated?: boolean;
  isWhatIf?: boolean;
  isError?: boolean;
}

export interface AskRaahiProps {
  tripId?: string | null;
  isOffline?: boolean;
  /** Override the API base URL (tests, local preview). */
  baseUrl?: string;
}

const START_WITH_TRIP = [
  "Will I make my connection?",
  "Summarise my trip",
  "What should I do if I miss it?",
  "What if it gets 30 min later?",
];
const START_NO_TRIP = ["How do I track a journey?", "How does Mode B work?", "What do the colours mean?"];

export function getAssistantApiBaseUrl(): string {
  const env = import.meta.env as Record<string, string | undefined>;
  const configured = env.VITE_ASSISTANT_API_BASE_URL?.trim() || env.VITE_RISK_API_BASE_URL?.trim();
  return (configured || DEFAULT_ASSISTANT_API_BASE_URL).replace(/\/+$/, "");
}

async function askAssistant(
  baseUrl: string,
  question: string,
  tripId: string | null | undefined,
  lastIntent: string | null,
): Promise<AssistantResponse> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const body: Record<string, unknown> = { question };
    if (tripId) body.trip_id = tripId;
    if (lastIntent) body.context = { last_intent: lastIntent };
    const res = await fetch(`${baseUrl}/api/assistant`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return (await res.json()) as AssistantResponse;
  } finally {
    clearTimeout(timer);
  }
}

export const AskRaahi: React.FC<AskRaahiProps> = ({ tripId, isOffline = false, baseUrl }) => {
  const [open, setOpen] = useState(false);
  const [unread, setUnread] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [lastIntent, setLastIntent] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<string[]>(tripId ? START_WITH_TRIP : START_NO_TRIP);
  const nextId = useRef(1);
  const logRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const openRef = useRef(open);
  openRef.current = open;

  // A different trip starts a new conversation: no answer about one trip is shown for another.
  useEffect(() => {
    setMessages([]);
    setLastIntent(null);
    setSuggestions(tripId ? START_WITH_TRIP : START_NO_TRIP);
  }, [tripId]);

  // The sidebar's "Ask RAAHI" item and the Ask page's "Open the chat" button dispatch this event.
  useEffect(() => {
    const onOpen = () => setOpen(true);
    window.addEventListener("raahi:open-assistant", onOpen);
    return () => window.removeEventListener("raahi:open-assistant", onOpen);
  }, []);

  useEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [messages, loading, open]);

  useEffect(() => {
    if (!open) return;
    setUnread(false);
    inputRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  function close() {
    setOpen(false);
    launcherRef.current?.focus();
  }

  const add = (m: Omit<ChatMessage, "id">) => setMessages((prev) => [...prev, { ...m, id: nextId.current++ }]);

  async function send(raw: string) {
    const question = raw.trim().slice(0, MAX_QUESTION_CHARS);
    if (!question || loading || isOffline) return;
    add({ role: "user", summary: question, details: [] });
    setInput("");
    setLoading(true);
    try {
      const res = await askAssistant(baseUrl ?? getAssistantApiBaseUrl(), question, tripId, lastIntent);
      add({
        role: "helper",
        summary: res.summary,
        details: res.details ?? [],
        isSimulated: res.is_simulated,
        isWhatIf: res.is_what_if,
      });
      setLastIntent(res.context?.last_intent ?? null);
      if (!openRef.current) setUnread(true);
      if (res.suggestions?.length) setSuggestions(res.suggestions);
    } catch {
      add({ role: "helper", summary: UNAVAILABLE, details: [], isError: true });
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="ask-raahi">
      {open && (
        <section className="ask-raahi-window" role="dialog" aria-label="Ask RAAHI">
          <header className="ask-raahi-head">
            <div className="ask-raahi-avatar" aria-hidden="true">R</div>
            <div className="ask-raahi-title">
              <strong>Ask RAAHI</strong>
              <span>{tripId ? "About your current journey" : "Help with using RAAHI"}</span>
            </div>
            <button type="button" className="ask-raahi-icon" aria-label="Minimise chat" onClick={close}>
              <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>
            </button>
          </header>

          <div className="ask-raahi-log" ref={logRef} role="log" aria-live="polite" aria-label="Conversation">
            {messages.length === 0 && !loading && (
              <div className="ask-raahi-row">
                <div className="ask-raahi-bubble ask-raahi-helper">
                  <p className="ask-raahi-summary">Hi! I'm RAAHI's helper.</p>
                  <p className="ask-raahi-hello">
                    {tripId
                      ? "Ask me if you'll make your connection, why, or what to do if you miss it. English or Hinglish is fine."
                      : "Track a journey and I can tell you if you'll make your connection. Until then, ask me how the app works."}
                  </p>
                </div>
              </div>
            )}
            {messages.map((m) =>
              m.role === "user" ? (
                <div key={m.id} className="ask-raahi-row ask-raahi-row-user">
                  <div className="ask-raahi-bubble ask-raahi-user">{m.summary}</div>
                </div>
              ) : (
                <div key={m.id} className="ask-raahi-row">
                  <div
                    className={`ask-raahi-bubble ask-raahi-helper${m.isError ? " ask-raahi-error" : ""}`}
                    data-testid="ask-raahi-answer"
                  >
                    {(m.isSimulated || m.isWhatIf) && (
                      <div className="ask-raahi-tags">
                        {m.isSimulated && (
                          <span className="badge badge-sim" title="Simulated train positions (demo), not live data">
                            Simulated data
                          </span>
                        )}
                        {m.isWhatIf && (
                          <span className="badge badge-neutral" title="A scenario, not a prediction">
                            What-if
                          </span>
                        )}
                      </div>
                    )}
                    <p className="ask-raahi-summary">{m.summary}</p>
                    {m.details.length > 0 && (
                      <ul className="ask-raahi-details">
                        {m.details.map((d, i) => (
                          <li key={i}>{d.replace(/^•\s*/, "")}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              ),
            )}
            {loading && (
              <div className="ask-raahi-row">
                <div className="ask-raahi-bubble ask-raahi-helper ask-raahi-typing" aria-label="RAAHI is answering">
                  <span />
                  <span />
                  <span />
                </div>
              </div>
            )}
          </div>

          {suggestions.length > 0 && (
            <div className="ask-raahi-chips" aria-label="Suggested questions">
              {suggestions.map((s) => (
                <button key={s} type="button" className="ask-raahi-chip" disabled={loading || isOffline} onClick={() => send(s)}>
                  {s}
                </button>
              ))}
            </div>
          )}

          <form
            className="ask-raahi-form"
            onSubmit={(e) => {
              e.preventDefault();
              void send(input);
            }}
          >
            <input
              ref={inputRef}
              type="text"
              aria-label="Your question"
              placeholder={isOffline ? "You're offline. The helper needs a connection." : "Type your question…"}
              value={input}
              maxLength={MAX_QUESTION_CHARS}
              disabled={isOffline}
              onChange={(e) => setInput(e.target.value)}
            />
            <button type="submit" className="ask-raahi-send" aria-label="Ask" disabled={loading || isOffline || !input.trim()}>
              <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M4 12l16-8-6 16-2.5-6.5L4 12z" fill="currentColor" /></svg>
            </button>
          </form>
          {input.length > MAX_QUESTION_CHARS - 50 && (
            <p className="ask-raahi-count">
              {input.length}/{MAX_QUESTION_CHARS}
            </p>
          )}
        </section>
      )}

      <button
        ref={launcherRef}
        type="button"
        className={`ask-raahi-launcher${open ? " is-open" : ""}`}
        aria-label={open ? "Close Ask RAAHI" : "Open Ask RAAHI"}
        aria-expanded={open}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {open ? (
          <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" /></svg>
        ) : (
          <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true"><path d="M4 5h16v11H9l-5 4V5z" fill="currentColor" /></svg>
        )}
        {unread && !open && <span className="ask-raahi-dot" aria-label="New answer" />}
      </button>
    </div>
  );
};

export default AskRaahi;
