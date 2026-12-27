import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { EmptyState, ErrorState, formatDate, LoadingState, PageHeader, StatusPill } from "../components/Ui";
import type { IntakeResponse, OperationsCase } from "../types";

export default function NdrDetailPage() {
  const { eventId = "" } = useParams();
  const { token, disconnect } = useAuth();
  const [event, setEvent] = useState<IntakeResponse["events"][number] | null>(null);
  const [relatedCase, setRelatedCase] = useState<OperationsCase | null>(null);
  const [caseLookupNotice, setCaseLookupNotice] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      const response = await api.get<IntakeResponse>("/api/ops/ndr-intake?limit=500", token, disconnect);
      const found = response.events.find((item) => item.event_id === eventId);
      if (!found) {
        setEvent(null);
        setError("This event is not in the latest 500 records returned by the API.");
        return;
      }
      setEvent(found);
      setRelatedCase(null);
      setCaseLookupNotice("");
      if (found.conversation_id) {
        try {
          const cases = await api.get<{ cases: OperationsCase[] }>(
            "/api/ops/cases?status=pending,assigned,in_progress,resolved,cancelled&limit=500",
            token,
            disconnect,
          );
          setRelatedCase(cases.cases.find((item) => item.conversation_id === found.conversation_id) ?? null);
        } catch (cause) {
          setCaseLookupNotice(cause instanceof ApiError && cause.status === 403
            ? "Your token does not have the operator role required to look up linked cases."
            : cause instanceof ApiError && cause.status === 404
              ? "Operator case APIs are unavailable in this environment."
              : cause instanceof Error ? `Could not check for a linked case: ${cause.message}` : "Could not check for a linked case.");
        }
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load this NDR event.");
    } finally {
      setLoading(false);
    }
  }, [token, disconnect, eventId]);

  useEffect(() => { void load(); }, [load]);
  if (loading) return <LoadingState label="Loading NDR event..." />;
  if (error && !event) return <><PageHeader title="NDR event" description="Intake record details." /><ErrorState message={error} retry={() => void load()} /></>;
  if (!event) return <EmptyState title="NDR event not found" message="This event is not present in the current intake response." />;

  return (
    <>
      <PageHeader title="NDR event details" description={`Intake event ${event.event_id}`} action={<Link to="/ndrs" className="text-sm font-semibold text-brand hover:underline">← Back to NDR events</Link>} />
      <div className="grid gap-5 lg:grid-cols-[1.4fr_1fr]">
        <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-muted">Shipment reference</p>
              <h2 className="mt-1 text-xl font-semibold text-ink">{event.awb ?? "AWB unavailable"}</h2>
              <p className="mt-1 text-sm text-muted">NDR ID: {event.ndr_id ?? "Not provided"}</p>
            </div>
            <StatusPill value={event.status} />
          </div>
          <dl className="grid gap-5 pt-5 sm:grid-cols-2">
            <div><dt className="text-xs font-medium text-muted">Reason code</dt><dd className="mt-1 text-sm font-semibold text-ink">{event.reason_code ?? "Not provided"}</dd></div>
            <div><dt className="text-xs font-medium text-muted">First recorded by intake</dt><dd className="mt-1 text-sm text-ink">{formatDate(event.discovered_at)}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Last updated</dt><dd className="mt-1 text-sm text-ink">{formatDate(event.updated_at)}</dd></div>
            <div><dt className="text-xs font-medium text-muted">Processing attempts</dt><dd className="mt-1 text-sm text-ink">{event.attempts}</dd></div>
          </dl>
          {event.last_error && <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">Processing note: {event.last_error}</div>}
        </section>
        <section className="rounded-xl border border-line bg-white p-5 shadow-panel">
          <h2 className="font-semibold text-ink">Linked operations case</h2>
          <p className="mt-1 text-sm leading-6 text-muted">Conversation messages and operator controls are available only when an operations case is linked and your token has the operator role.</p>
          {caseLookupNotice && <div role="alert" className="mt-4"><ErrorState message={caseLookupNotice} /></div>}
          {relatedCase ? (
            <div className="mt-4 rounded-lg border border-line bg-slate-50 p-4">
              <div className="flex items-center justify-between gap-3"><span className="text-sm font-semibold text-ink">{relatedCase.escalation_reason.replaceAll("_", " ")}</span><StatusPill value={relatedCase.status} /></div>
              <p className="mt-2 text-xs text-muted">{relatedCase.priority} priority · created {formatDate(relatedCase.created_at)}</p>
              <Link to={`/cases/${encodeURIComponent(relatedCase.case_id)}`} className="mt-4 inline-flex rounded-lg bg-brand px-3 py-2 text-sm font-semibold text-white hover:bg-brand-dark">Open conversation & case</Link>
            </div>
          ) : event.conversation_id ? (
            caseLookupNotice
              ? <p className="mt-4 text-sm text-muted">A conversation is linked, but its case details could not be loaded.</p>
              : <div className="mt-4"><EmptyState title="No linked operations case" message="The linked conversation does not have a visible operations case in the current API response." /></div>
          ) : <div className="mt-4"><EmptyState title="No conversation linked" message="This intake event does not include a conversation identifier yet." /></div>}
          <div className="mt-5 border-t border-line pt-4 text-xs leading-5 text-muted">
            Shipment scans, customer delivery receipts, reminder audit events, and TMS writeback details are not exposed by the current detail APIs.
          </div>
        </section>
      </div>
    </>
  );
}
