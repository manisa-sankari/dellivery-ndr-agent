import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import {
  EmptyState,
  ErrorState,
  formatDate,
  LoadingState,
  PageHeader,
  StatusPill,
} from "../components/Ui";
import type { ConversationDetail } from "../types";

export default function ConversationDetailPage() {
  const { conversationId = "" } = useParams();
  const { token, disconnect } = useAuth();
  const [conversation, setConversation] = useState<ConversationDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      setConversation(
        await api.get<ConversationDetail>(
          `/api/ops/conversations/${encodeURIComponent(conversationId)}`,
          token,
          disconnect,
        ),
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load this conversation.");
      setConversation(null);
    } finally {
      setLoading(false);
    }
  }, [token, disconnect, conversationId]);

  useEffect(() => { void load(); }, [load]);

  if (loading) return <LoadingState label="Loading conversation..." />;
  if (error) {
    return (
      <>
        <PageHeader title="Conversation" description="Conversation details and recorded message history." />
        <ErrorState message={error} retry={() => void load()} />
      </>
    );
  }
  if (!conversation) {
    return <EmptyState title="Conversation not found" message="This conversation is not available to your tenant." />;
  }

  const workflow = conversation.workflow_state;
  return (
    <>
      <PageHeader
        title="Conversation details"
        description={conversation.conversation_id}
        action={<Link to="/conversations" className="text-sm font-semibold text-brand hover:underline">← Back to conversations</Link>}
      />
      <div className="grid gap-5 xl:grid-cols-[1.4fr_1fr]">
        <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-muted">Shipment reference</p>
              <h2 className="mt-1 text-xl font-semibold text-ink">{conversation.awb}</h2>
              <p className="mt-1 text-sm text-muted">NDR ID: {conversation.ndr_id ?? "Not provided"}</p>
            </div>
            <StatusPill value={conversation.status.toLowerCase()} />
          </div>
          <dl className="grid gap-5 pt-5 sm:grid-cols-2">
            <div><dt className="text-xs font-medium text-muted">Reason code</dt><dd className="mt-1 text-sm font-semibold text-ink">{conversation.reason_code}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Created</dt><dd className="mt-1 text-sm text-ink">{formatDate(conversation.created_at)}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Last updated</dt><dd className="mt-1 text-sm text-ink">{formatDate(conversation.updated_at)}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Waiting generation</dt><dd className="mt-1 text-sm text-ink">{workflow.waiting_generation}</dd></div>
          </dl>
        </section>
        <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
          <h2 className="font-semibold text-ink">Workflow state</h2>
          <dl className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-1">
            <div><dt className="text-xs font-medium text-muted">State</dt><dd className="mt-1"><StatusPill value={workflow.state.toLowerCase()} /></dd></div>
            <div><dt className="text-xs font-medium text-muted">Pending action</dt><dd className="mt-1 text-sm text-ink">{workflow.pending_action ?? "None"}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Escalation reason</dt><dd className="mt-1 text-sm text-ink">{workflow.escalation_reason?.replaceAll("_", " ") ?? "None"}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Automation</dt><dd className="mt-1 text-sm text-ink">{workflow.automation_paused ? "Paused" : "Active"}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Human owner</dt><dd className="mt-1 text-sm text-ink">{workflow.human_owner_id ?? "Unassigned"}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Resume state</dt><dd className="mt-1 text-sm text-ink">{workflow.resume_state ?? "None"}</dd></div>
            {Object.entries(workflow.write_actions).map(([action, status]) => (
              <div key={action}>
                <dt className="text-xs font-medium capitalize text-muted">{action.replaceAll("_", " ")} write</dt>
                <dd className="mt-1"><StatusPill value={status} /></dd>
              </div>
            ))}
          </dl>
          {workflow.operator_instruction && (
            <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
              <p className="font-semibold">Operator instructions</p>
              <p className="mt-1">{workflow.operator_instruction}</p>
            </div>
          )}
        </section>
      </div>

      <section className="mt-5 overflow-hidden rounded-xl border border-line bg-white shadow-panel">
        <div className="border-b border-line px-5 py-4">
          <h2 className="font-semibold text-ink">Message history</h2>
          <p className="mt-1 text-xs text-muted">{conversation.messages.length} recorded message{conversation.messages.length === 1 ? "" : "s"}</p>
        </div>
        {conversation.messages.length ? (
          <ol className="divide-y divide-line">
            {conversation.messages.map((message, index) => (
              <li key={`${message.created_at}-${index}`} className="px-5 py-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold capitalize text-ink">{message.role}</span>
                    {message.delivery_status && <StatusPill value={message.delivery_status} />}
                  </div>
                  <time className="text-xs text-muted">{formatDate(message.created_at)}</time>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-slate-700">{message.text}</p>
              </li>
            ))}
          </ol>
        ) : (
          <div className="p-5">
            <EmptyState title="No messages recorded" message="This conversation has no recorded message history." />
          </div>
        )}
      </section>
    </>
  );
}
