import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { EmptyState, ErrorState, formatDate, LoadingState, PageHeader, StatusPill } from "../components/Ui";
import type { CaseDetail, IntakeResponse, OperationsCase } from "../types";

type TimelineEntry = {
  id: string;
  at: string;
  label: string;
  description: string;
  status?: string | null;
};

export default function CaseDetailPage() {
  const { caseId = "" } = useParams();
  const { token, disconnect } = useAuth();
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [intakeEvents, setIntakeEvents] = useState<IntakeResponse["events"]>([]);
  const [contextError, setContextError] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [working, setWorking] = useState(false);
  const [assigneeId, setAssigneeId] = useState("");
  const [noteText, setNoteText] = useState("");
  const [resolutionOutcome, setResolutionOutcome] = useState("customer_guidance_provided");

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      const result = await api.get<CaseDetail>(`/api/ops/cases/${encodeURIComponent(caseId)}`, token, disconnect);
      setDetail(result);
      setContextError("");
      try {
        const intake = await api.get<IntakeResponse>("/api/ops/ndr-intake?limit=500", token, disconnect);
        setIntakeEvents(intake.events.filter((event) => event.conversation_id === result.conversation.conversation_id));
      } catch (cause) {
        setIntakeEvents([]);
        setContextError(cause instanceof ApiError && cause.status === 404
          ? "NDR intake data is unavailable in this environment."
          : cause instanceof Error ? `NDR intake events could not be loaded: ${cause.message}` : "NDR intake events could not be loaded.");
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load this operations case.");
    } finally {
      setLoading(false);
    }
  }, [token, disconnect, caseId]);

  useEffect(() => { void load(); }, [load]);

  const timeline = useMemo(() => {
    if (!detail) return [];
    const entries: TimelineEntry[] = detail.conversation.messages.map((message, index) => ({
      id: `message-${index}`,
      at: message.created_at,
      label: message.role === "agent" && message.delivery_status === "confirmed"
        ? "Customer contacted (delivery confirmed)"
        : message.role === "operator" && message.delivery_status === "confirmed"
          ? "Operator message (delivery confirmed)"
          : {
              customer: "Customer response",
              operator: "Operator message attempt",
              agent: "AI message attempt",
              system: "Conversation event",
            }[message.role],
      description: message.text,
      status: message.delivery_status,
    }));
    entries.push({
      id: `case-created-${detail.case.case_id}`,
      at: detail.case.created_at,
      label: "Escalation created",
      description: `${detail.case.escalation_reason.replaceAll("_", " ")} · ${detail.case.priority} priority`,
    });
    if (detail.case.claimed_at) {
      entries.push({
        id: `case-claimed-${detail.case.case_id}`,
        at: detail.case.claimed_at,
        label: "Operator claimed case",
        description: detail.case.assigned_operator_id
          ? `Owned by operator ${detail.case.assigned_operator_id}`
          : "Case claim recorded",
      });
    }
    if (detail.case.released_at) {
      entries.push({
        id: `case-released-${detail.case.case_id}`,
        at: detail.case.released_at,
        label: "Operator released case",
        description: "Release timestamp recorded; automation resumes only when explicitly requested.",
      });
    }
    if (detail.case.resolved_at) {
      entries.push({
        id: `case-resolved-${detail.case.case_id}`,
        at: detail.case.resolved_at,
        label: "Case resolved",
        description: "Resolution timestamp recorded by the operations API.",
      });
    }
    for (const event of intakeEvents) {
      entries.push({
        id: `ndr-${event.event_id}`,
        at: event.discovered_at,
        label: "NDR intake recorded",
        description: `${event.reason_code ?? "Reason unavailable"} · status ${event.status}`,
      });
    }
    return entries.sort((a, b) => new Date(a.at).getTime() - new Date(b.at).getTime());
  }, [detail, intakeEvents]);

  async function mutate(action: "claim" | "release" | "status" | "assign" | "note", body: unknown = {}) {
    if (!token) return;
    setWorking(true);
    setActionError("");
    try {
      const encodedId = encodeURIComponent(caseId);
      if (action === "claim") await api.post(`/api/ops/cases/${encodedId}/claim`, token, {}, disconnect);
      else if (action === "release") await api.post(`/api/ops/cases/${encodedId}/release`, token, { resume_automation: false }, disconnect);
      else if (action === "assign") await api.post(`/api/ops/cases/${encodedId}/assign`, token, body, disconnect);
      else if (action === "note") await api.post(`/api/ops/cases/${encodedId}/notes`, token, body, disconnect);
      else await api.patch(`/api/ops/cases/${encodedId}/status`, token, body, disconnect);
      if (action === "note") setNoteText("");
      await load();
    } catch (cause) {
      setActionError(cause instanceof ApiError && cause.status === 403
        ? "The backend denied this action. Confirm that your token has the operator role and that this case is assigned to you."
        : cause instanceof Error ? cause.message : "The action could not be completed.");
    } finally {
      setWorking(false);
    }
  }

  if (loading && !detail) return <LoadingState label="Loading conversation and case..." />;
  if (error && !detail) return <><PageHeader title="Operations case" description="Case and conversation details." /><ErrorState message={error} retry={() => void load()} /></>;
  if (!detail) return <EmptyState title="Case not found" message="This case is not available in the current tenant." />;

  const item: OperationsCase = detail.case;
  const isOwned = item.status === "assigned" || item.status === "in_progress";
  const canResolve = isOwned;
  const ownerDescription = item.status === "pending"
    ? "Human review requested · awaiting an operator claim"
    : item.status === "resolved"
      ? "Case resolved"
      : item.status === "cancelled"
        ? "Case cancelled"
        : `Owned by operator ${item.assigned_operator_id ?? "unknown"}`;

  return (
    <>
      <PageHeader title="Conversation & case" description={`${item.escalation_reason.replaceAll("_", " ")} · ${item.priority} priority`} action={<Link to="/queue" className="text-sm font-semibold text-brand hover:underline">← Back to queue</Link>} />
      {actionError && <div role="alert" className="mb-5"><ErrorState message={actionError} /></div>}
      {error && <div className="mb-5"><ErrorState message={error} retry={() => void load()} /></div>}
      {contextError && <div className="mb-5"><ErrorState message={contextError} /></div>}
      <section className="mb-5 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-brand/20 bg-brand-soft p-4 sm:px-5">
        <div>
          <div className="flex flex-wrap items-center gap-2"><h2 className="font-semibold text-brand-dark">Human ownership</h2><StatusPill value={item.status} /></div>
          <p className="mt-1 text-sm text-brand-dark">{ownerDescription}</p>
          {(isOwned || item.status === "pending") && <p className="mt-1 text-xs text-muted">Automated responses are paused during human review. Releasing the case does not resume automation.</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          {item.status === "pending" && <button disabled={working} onClick={() => void mutate("claim")} className="rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-white hover:bg-brand-dark disabled:opacity-60">{working ? "Working..." : "Claim & take over"}</button>}
          {item.status === "pending" && <form className="flex flex-wrap gap-2" onSubmit={(event) => {
            event.preventDefault();
            void mutate("assign", { operator_id: assigneeId.trim() });
          }}>
            <label className="sr-only" htmlFor="case-assignee">Assign to operator ID</label>
            <input id="case-assignee" value={assigneeId} onChange={(event) => setAssigneeId(event.target.value)} placeholder="Operator ID" required maxLength={200} className="w-40 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm" />
            <button type="submit" disabled={working || !assigneeId.trim()} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 disabled:opacity-60">Assign</button>
          </form>}
          {item.status === "assigned" && <button disabled={working} onClick={() => void mutate("status", { status: "in_progress" })} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 disabled:opacity-60">Start work</button>}
          {isOwned && <button disabled={working} onClick={() => void mutate("release")} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-60">Release case</button>}
          {canResolve && <form className="flex flex-wrap gap-2" onSubmit={(event) => {
            event.preventDefault();
            void mutate("status", { status: "resolved", resolution_outcome: resolutionOutcome });
          }}>
            <label className="sr-only" htmlFor="resolution-outcome">Resolution outcome</label>
            <select id="resolution-outcome" value={resolutionOutcome} onChange={(event) => setResolutionOutcome(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">
              <option value="customer_guidance_provided">Customer guidance provided</option>
              <option value="follow_up_scheduled">Follow-up scheduled</option>
              <option value="issue_resolved">Issue resolved</option>
              <option value="no_action_required">No action required</option>
              <option value="duplicate_case">Duplicate case</option>
            </select>
            <button type="submit" disabled={working} className="rounded-lg bg-emerald-700 px-3.5 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:opacity-60">Resolve with outcome</button>
          </form>}
        </div>
      </section>

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.55fr)_minmax(300px,.8fr)]">
        <section className="rounded-xl border border-line bg-white shadow-panel">
          <div className="border-b border-line px-5 py-4">
            <h2 className="font-semibold text-ink">Conversation history</h2>
            <p className="mt-1 text-xs text-muted">Customer-authored text is returned masked by the backend. Message delivery is reported only when confirmed.</p>
          </div>
          {detail.conversation.messages.length ? (
            <ol className="divide-y divide-line">
              {detail.conversation.messages.map((message, index) => (
                <li key={`${message.created_at}-${index}`} className="flex gap-3 px-5 py-4">
                  <span aria-hidden="true" className={`mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${message.role === "customer" ? "bg-slate-100 text-slate-600" : message.role === "operator" ? "bg-blue-50 text-blue-700" : "bg-brand-soft text-brand-dark"}`}>
                    {message.role === "customer" ? "C" : message.role === "operator" ? "O" : message.role === "system" ? "•" : "AI"}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-semibold capitalize text-ink">{message.role === "agent" ? "AI assistant" : message.role}</span>
                      <time className="text-xs text-muted">{formatDate(message.created_at)}</time>
                    </div>
                    <p className="mt-1 whitespace-pre-wrap break-words text-sm leading-6 text-slate-700">{message.text}</p>
                    {message.role !== "customer" && <div className="mt-2 text-xs">
                      {message.delivery_status ? <span>Delivery: <StatusPill value={message.delivery_status} /></span> : <span className="text-muted">Delivery not confirmed</span>}
                    </div>}
                  </div>
                </li>
              ))}
            </ol>
          ) : <div className="p-5"><EmptyState title="No messages recorded" message="No conversation messages are available for this case." /></div>}
        </section>

        <div className="space-y-5">
          {canResolve && <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
            <h2 className="font-semibold text-ink">Internal operator note</h2>
            <p className="mt-1 text-xs text-muted">Private to authorized operations users; this does not send a customer message.</p>
            <form className="mt-3 space-y-3" onSubmit={(event) => {
              event.preventDefault();
              void mutate("note", { text: noteText });
            }}>
              <label className="sr-only" htmlFor="operator-note">Internal note</label>
              <textarea id="operator-note" value={noteText} onChange={(event) => setNoteText(event.target.value)} required maxLength={2000} rows={3} className="w-full rounded-lg border border-line px-3 py-2 text-sm" placeholder="Add an internal note..." />
              <button type="submit" disabled={working || !noteText.trim()} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 disabled:opacity-60">Save internal note</button>
            </form>
          </section>}
          <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
            <h2 className="font-semibold text-ink">Shipment & NDR context</h2>
            <dl className="mt-4 space-y-4">
              <div><dt className="text-xs font-medium text-muted">AWB</dt><dd className="mt-1 break-all text-sm font-semibold text-ink">{detail.conversation.awb}</dd></div>
              <div><dt className="text-xs font-medium text-muted">NDR ID</dt><dd className="mt-1 text-sm text-ink">{detail.conversation.ndr_id ?? "Not provided"}</dd></div>
              <div><dt className="text-xs font-medium text-muted">Reason code</dt><dd className="mt-1 text-sm text-ink">{detail.conversation.reason_code}</dd></div>
              <div><dt className="text-xs font-medium text-muted">Conversation state</dt><dd className="mt-1"><StatusPill value={detail.conversation.state.toLowerCase()} /></dd></div>
              <div><dt className="text-xs font-medium text-muted">Case priority / reason</dt><dd className="mt-1 text-sm capitalize text-ink">{item.priority} · {item.escalation_reason.replaceAll("_", " ")}</dd></div>
            </dl>
          </section>
          <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
            <h2 className="font-semibold text-ink">Case audit trail</h2>
            <p className="mt-1 text-xs leading-5 text-muted">Recorded case actions include the actor and timestamp. Notes are internal and are not customer messages.</p>
            {detail.audit_events?.length ? (
              <ol className="mt-5 space-y-3">
                {detail.audit_events.map((event, index) => {
                  const note = typeof event.details.note === "string" ? event.details.note : null;
                  const outcome = typeof event.details.resolution_outcome === "string" ? event.details.resolution_outcome : null;
                  const assignee = typeof event.details.assigned_operator_id === "string" ? event.details.assigned_operator_id : null;
                  return <li key={`${event.event_type}-${event.created_at}-${index}`} className="rounded-lg border border-line bg-slate-50 p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-sm font-medium capitalize text-ink">{event.event_type.replaceAll("_", " ")}</p>
                      <time className="text-xs text-muted">{formatDate(event.created_at)}</time>
                    </div>
                    <p className="mt-1 text-xs text-muted">Actor: {event.actor_id ?? "System"}</p>
                    {assignee && <p className="mt-1 text-xs text-slate-700">Assigned to: {assignee}</p>}
                    {outcome && <p className="mt-1 text-xs text-slate-700">Outcome: {outcome.replaceAll("_", " ")}</p>}
                    {note && <p className="mt-2 whitespace-pre-wrap text-sm text-slate-700">{note}</p>}
                  </li>;
                })}
              </ol>
            ) : <div className="mt-4"><EmptyState title="No audit events available" message="Case actions will appear here as they are recorded." /></div>}
          </section>
          <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
            <h2 className="font-semibold text-ink">Application activity timeline</h2>
            <p className="mt-1 text-xs leading-5 text-muted">Intake and conversation activity only; carrier scan history is not available from the verified API contract. Message delivery appears only when a provider confirms it; local-demo messaging remains recording-only.</p>
            {timeline.length ? (
              <ol className="mt-5 space-y-0">
                {timeline.map((event, index) => (
                  <li key={event.id} className="relative flex gap-3 pb-5 last:pb-0">
                    {index < timeline.length - 1 && <span aria-hidden="true" className="absolute left-[5px] top-3 h-full w-px bg-line" />}
                    <span aria-hidden="true" className="relative mt-1.5 h-3 w-3 shrink-0 rounded-full border-2 border-brand bg-white" />
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-ink">{event.label}</p>
                      <time className="mt-0.5 block text-[11px] text-muted">{formatDate(event.at)}</time>
                      <p className="mt-1 break-words text-xs leading-5 text-slate-600">{event.description}</p>
                      {event.status && <div className="mt-1"><StatusPill value={event.status} /></div>}
                    </div>
                  </li>
                ))}
              </ol>
            ) : <div className="mt-4"><EmptyState title="No timeline events available" message="The APIs returned no intake or message events for this case." /></div>}
          </section>
        </div>
      </div>
    </>
  );
}
