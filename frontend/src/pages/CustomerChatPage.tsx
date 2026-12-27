import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { EmptyState, ErrorState, LoadingState, PageHeader, StatusPill } from "../components/Ui";
import type {
  EvalCreateConversationResponse,
  EvalSendMessageResponse,
  IntakeEvent,
  IntakeResponse,
} from "../types";

type ChatTurn = {
  id: string;
  role: "agent" | "customer" | "system";
  text: string;
};

export default function CustomerChatPage() {
  const { token, disconnect } = useAuth();
  const [events, setEvents] = useState<IntakeEvent[]>([]);
  const [loadingEvents, setLoadingEvents] = useState(true);
  const [loadError, setLoadError] = useState("");

  const [selectedAwb, setSelectedAwb] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [activeEvent, setActiveEvent] = useState<IntakeEvent | null>(null);
  const [transcript, setTranscript] = useState<ChatTurn[]>([]);

  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);
  const [chatError, setChatError] = useState("");
  const [draft, setDraft] = useState("");

  const awbOptions = useMemo(() => {
    const seen = new Set<string>();
    const list: IntakeEvent[] = [];
    for (const item of events) {
      if (item.awb && !seen.has(item.awb)) {
        seen.add(item.awb);
        list.push(item);
      }
    }
    return list;
  }, [events]);

  const loadEvents = useCallback(async () => {
    if (!token) return;
    setLoadingEvents(true);
    setLoadError("");
    try {
      const res = await api.get<IntakeResponse>("/api/ops/ndr-intake?limit=500", token, disconnect);
      setEvents(res.events);
      const firstAwb = res.events.find((e) => e.awb)?.awb ?? "";
      setSelectedAwb((prev) => prev || firstAwb);
    } catch (cause) {
      setLoadError(cause instanceof Error ? cause.message : "Unable to load synthetic NDR shipments.");
    } finally {
      setLoadingEvents(false);
    }
  }, [token, disconnect]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  async function startConversation() {
    if (!token || !selectedAwb) return;
    setStarting(true);
    setChatError("");
    try {
      const res = await api.post<EvalCreateConversationResponse>(
        "/api/eval/conversations",
        token,
        { awb: selectedAwb },
        disconnect,
      );
      const chosen = awbOptions.find((e) => e.awb === selectedAwb) ?? null;
      setActiveEvent(chosen);
      setConversationId(res.conversation_id);
      setTranscript(
        res.messages.map((m, idx) => ({
          id: `open-${idx}-${Date.now()}`,
          role: "agent",
          text: m.text,
        })),
      );
      setDraft("");
    } catch (cause) {
      setChatError(cause instanceof Error ? cause.message : "Could not start conversation.");
    } finally {
      setStarting(false);
    }
  }

  async function sendMessage(event: FormEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!token || !conversationId || !text || sending) return;
    setSending(true);
    setChatError("");
    const customerTurn: ChatTurn = {
      id: `cust-${Date.now()}-${Math.random()}`,
      role: "customer",
      text,
    };
    setTranscript((prev) => [...prev, customerTurn]);
    setDraft("");

    try {
      const res = await api.post<EvalSendMessageResponse>(
        `/api/eval/conversations/${encodeURIComponent(conversationId)}/messages`,
        token,
        { text },
        disconnect,
      );
      if (res.messages.length === 0) {
        setTranscript((prev) => [
          ...prev,
          {
            id: `sys-${Date.now()}`,
            role: "system",
            text: "No automated reply returned (conversation is opted out or closed).",
          },
        ]);
      } else {
        setTranscript((prev) => [
          ...prev,
          ...res.messages.map((m, idx) => ({
            id: `agent-${Date.now()}-${idx}`,
            role: "agent" as const,
            text: m.text,
          })),
        ]);
      }
    } catch (cause) {
      setChatError(cause instanceof Error ? cause.message : "Could not send message.");
    } finally {
      setSending(false);
    }
  }

  function resetChat() {
    setConversationId(null);
    setActiveEvent(null);
    setTranscript([]);
    setChatError("");
    setDraft("");
  }

  return (
    <>
      <PageHeader
        title="Customer demo chat"
        description="Simulate a customer NDR conversation against the live AI agent and mock TMS."
        action={
          <button
            type="button"
            onClick={() => void loadEvents()}
            className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Refresh AWBs
          </button>
        }
      />

      <div className="mb-5 rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-xs leading-5 text-amber-900">
        <strong>Synthetic Demo Mode:</strong> All shipments below are fictional synthetic records. Interactions use the simulated mock TMS only — no real shipments are modified and no real customer messages are sent.
      </div>

      {loadingEvents && events.length === 0 ? (
        <LoadingState label="Loading synthetic NDR shipments..." />
      ) : loadError ? (
        <ErrorState message={loadError} retry={() => void loadEvents()} />
      ) : awbOptions.length === 0 ? (
        <EmptyState
          title="No synthetic NDR shipments available"
          message="No tenant-scoped NDR events were found for this token. Confirm MOCK_TMS_MODE=true and that your JWT tenant matches MOCK_TMS_TENANT_ID."
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[340px_1fr]">
          <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
            <h2 className="font-semibold text-ink">Select synthetic AWB</h2>
            <p className="mt-1 text-xs text-muted">
              Choose a shipment to start an interactive customer conversation.
            </p>
            <label className="mt-4 block">
              <span className="mb-1.5 block text-xs font-semibold text-slate-600">Shipment AWB</span>
              <select
                aria-label="Select synthetic AWB"
                value={selectedAwb}
                onChange={(e) => setSelectedAwb(e.target.value)}
                disabled={starting}
                className="field-control"
              >
                {awbOptions.map((item) => (
                  <option key={item.awb ?? item.event_id} value={item.awb ?? ""}>
                    {item.awb} · {item.reason_code ?? "UNKNOWN"}
                  </option>
                ))}
              </select>
            </label>

            <div className="mt-4 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void startConversation()}
                disabled={starting || !selectedAwb}
                className="rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-white hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-50"
              >
                {starting ? "Starting..." : conversationId ? "Start new conversation" : "Start conversation"}
              </button>
              {conversationId && (
                <button
                  type="button"
                  onClick={resetChat}
                  className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
                >
                  Clear
                </button>
              )}
            </div>

            {conversationId && (
              <div className="mt-5 rounded-lg border border-slate-200 bg-slate-50 p-3.5 text-xs">
                <div className="font-semibold text-ink">Active session</div>
                <div className="mt-1 break-all font-mono text-[11px] text-slate-600">
                  ID: {conversationId}
                </div>
                {activeEvent?.reason_code && (
                  <div className="mt-2 flex items-center gap-2">
                    <span className="text-muted">Reason:</span>
                    <StatusPill value={activeEvent.reason_code} />
                  </div>
                )}
                <div className="mt-3">
                  <Link
                    to={`/conversations/${conversationId}`}
                    className="font-semibold text-brand hover:text-brand-dark"
                  >
                    Inspect in Operations <span aria-hidden="true">→</span>
                  </Link>
                </div>
              </div>
            )}
          </section>

          <section className="flex min-h-[460px] flex-col rounded-xl border border-line bg-white shadow-panel">
            <div className="border-b border-line px-5 py-4">
              <h2 className="font-semibold text-ink">Customer conversation</h2>
              <p className="mt-0.5 text-xs text-muted">
                {conversationId
                  ? `Chatting as customer for ${activeEvent?.awb ?? selectedAwb}`
                  : "Select an AWB and click Start conversation to begin."}
              </p>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto p-5">
              {!conversationId ? (
                <div className="py-12 text-center text-sm text-muted">
                  No active conversation yet. Pick a synthetic AWB on the left and start a conversation.
                </div>
              ) : (
                transcript.map((turn) => (
                  <div
                    key={turn.id}
                    className={`flex ${
                      turn.role === "customer"
                        ? "justify-end"
                        : turn.role === "system"
                          ? "justify-center"
                          : "justify-start"
                    }`}
                  >
                    <div
                      className={`max-w-[80%] rounded-xl px-4 py-2.5 text-sm leading-6 ${
                        turn.role === "customer"
                          ? "bg-brand text-white"
                          : turn.role === "system"
                            ? "border border-slate-200 bg-slate-50 text-xs text-muted"
                            : "border border-slate-200 bg-slate-50 text-ink"
                      }`}
                    >
                      <div className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider opacity-75">
                        {turn.role === "customer" ? "Customer" : turn.role === "system" ? "System" : "AI Agent"}
                      </div>
                      <div className="whitespace-pre-wrap">{turn.text}</div>
                    </div>
                  </div>
                ))
              )}
            </div>

            {chatError && (
              <div role="alert" className="mx-5 mb-3 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2 text-xs text-red-800">
                {chatError}
              </div>
            )}

            <form onSubmit={(e) => void sendMessage(e)} className="flex gap-2 border-t border-line p-4">
              <input
                aria-label="Customer message"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                disabled={!conversationId || sending}
                placeholder={
                  conversationId
                    ? "Enter customer reply (e.g. Tomorrow evening, Yes, or I never ordered this)"
                    : "Start a conversation first..."
                }
                className="field-control flex-1"
              />
              <button
                type="submit"
                disabled={!conversationId || sending || !draft.trim()}
                className="rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-white hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-50"
              >
                {sending ? "Sending..." : "Send"}
              </button>
            </form>
          </section>
        </div>
      )}
    </>
  );
}
