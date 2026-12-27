import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/client";
import type { IntakeResponse, OperationsCase, OperationsMetrics } from "../types";
import { EmptyState, ErrorState, formatDate, LoadingState, PageHeader, StatusPill } from "../components/Ui";

type DashboardData = {
  intake?: IntakeResponse;
  cases?: OperationsCase[];
  metrics?: OperationsMetrics;
  intakeError?: string;
  caseError?: string;
  metricsError?: string;
};

function Metric({ label, value, note, accent }: { label: string; value: string; note: string; accent: string }) {
  return (
    <article className="rounded-xl border border-line bg-white p-5 shadow-panel">
      <div className={`mb-4 h-1 w-9 rounded-full ${accent}`} />
      <p className="text-sm font-medium text-muted">{label}</p>
      <p className="mt-1 text-3xl font-semibold tracking-tight text-ink">{value}</p>
      <p className="mt-2 text-xs leading-5 text-muted">{note}</p>
    </article>
  );
}

export default function DashboardPage() {
  const { token, disconnect } = useAuth();
  const [data, setData] = useState<DashboardData>({});
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    const [intakeResult, caseResult, metricsResult] = await Promise.allSettled([
      api.get<IntakeResponse>("/api/ops/ndr-intake?limit=500", token, disconnect),
      api.get<{ cases: OperationsCase[] }>("/api/ops/cases?status=pending,assigned,in_progress,resolved&limit=500", token, disconnect),
      api.get<OperationsMetrics>("/api/ops/metrics", token, disconnect),
    ]);
    setData({
      ...(intakeResult.status === "fulfilled" ? { intake: intakeResult.value } : { intakeError: intakeResult.reason instanceof Error ? intakeResult.reason.message : "Unable to load NDR intake." }),
      ...(caseResult.status === "fulfilled" ? { cases: caseResult.value.cases } : { caseError: caseResult.reason instanceof Error ? caseResult.reason.message : "Unable to load operations cases." }),
      ...(metricsResult.status === "fulfilled" ? { metrics: metricsResult.value } : { metricsError: metricsResult.reason instanceof Error ? metricsResult.reason.message : "Unable to load tenant metrics." }),
    });
    setLoading(false);
  }, [token, disconnect]);

  useEffect(() => { void load(); }, [load]);
  const cases = data.cases ?? [];
  const openCases = cases.filter((item) => ["pending", "assigned", "in_progress"].includes(item.status));
  const pendingEvents = data.intake?.events.filter((event) => event.status === "pending").length ?? 0;
  const processedEvents = data.intake?.events.filter((event) => event.status === "processed").length ?? 0;
  const totalOpenCases = data.metrics
    ? data.metrics.case_counts.pending + data.metrics.case_counts.assigned + data.metrics.case_counts.in_progress
    : null;
  const avgResolution = data.metrics?.average_case_resolution_seconds;

  return (
    <>
      <PageHeader title="Operations overview" description="A live view of NDR intake and the human operations queue." action={
        <button onClick={() => void load()} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Refresh data</button>
      } />
      {loading && !data.intake && !data.cases && !data.metrics ? <LoadingState label="Loading operational data..." /> : (
        <>
          {(data.intakeError || data.caseError || data.metricsError) && (
            <div className="mb-5 grid gap-3 md:grid-cols-3">
              {data.intakeError && <ErrorState message={data.intakeError} retry={() => void load()} />}
              {data.caseError && <ErrorState message={data.caseError} retry={() => void load()} />}
              {data.metricsError && <ErrorState message={data.metricsError} retry={() => void load()} />}
            </div>
          )}
          <div className="mb-5 rounded-xl border border-blue-100 bg-blue-50/70 px-4 py-3 text-xs leading-5 text-blue-900">
            Metrics are tenant-wide aggregates. The recent intake list is limited to the latest 500 events; its filters and pagination do not imply that the full event history is displayed.
          </div>
          <section aria-label="Operational metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
            <Metric label="NDR intake events" value={data.metrics ? String(data.metrics.ndr_event_count) : "—"} note={data.intake ? `${pendingEvents} pending · ${processedEvents} processed in the latest ${data.intake.events.length} events` : "Aggregate metric is unavailable"} accent="bg-brand" />
            <Metric label="Active conversations" value={data.metrics ? String(data.metrics.active_conversation_count) : "—"} note={data.metrics ? `${data.metrics.conversation_count} total conversations for this tenant` : "Aggregate metric is unavailable"} accent="bg-sky-500" />
            <Metric label="Confirmed contacts" value={data.metrics ? String(data.metrics.confirmed_contact_count) : "—"} note="Unique conversations with a provider-confirmed outbound message" accent="bg-violet-500" />
            <Metric label="Open operations cases" value={totalOpenCases === null ? "—" : String(totalOpenCases)} note="All pending, assigned, and in-progress cases for this tenant" accent="bg-amber-400" />
            <Metric label="Resolved operations cases" value={data.metrics ? String(data.metrics.case_counts.resolved) : "—"} note="Operator case resolution is not a delivery confirmation" accent="bg-emerald-500" />
          </section>

          <section className="mt-7 grid gap-5 xl:grid-cols-[1.4fr_1fr]">
            <div className="rounded-xl border border-line bg-white p-5 shadow-panel">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="font-semibold text-ink">Latest NDR intake</h2>
                  <p className="mt-1 text-xs text-muted">Recent events returned by the authenticated intake API.</p>
                </div>
                <Link to="/ndrs" className="text-sm font-semibold text-brand hover:text-brand-dark">View events <span aria-hidden="true">→</span></Link>
              </div>
              {data.intake && (
                <div role="status" className="mt-4 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs leading-5 text-slate-700">
                  {data.intake.checkpoint ? (
                    <>
                      <p>
                        Intake poll: <StatusPill value={data.intake.checkpoint.status} />
                        {" · "}started {formatDate(data.intake.checkpoint.last_started_at)}
                        {" · "}events seen in last scan: {data.intake.checkpoint.events_seen}
                      </p>
                      {data.intake.checkpoint.last_error && (
                        <p className="mt-1 text-amber-800">Last poll error: {data.intake.checkpoint.last_error}</p>
                      )}
                    </>
                  ) : (
                    <p>No intake checkpoint exists for this tenant; no poll has been recorded.</p>
                  )}
                </div>
              )}
              {data.intake?.events.length ? (
                <div className="mt-4 divide-y divide-line">
                  {data.intake.events.slice(0, 5).map((event) => (
                    <Link key={event.event_id} to={`/ndrs/${encodeURIComponent(event.event_id)}`} className="flex items-center justify-between gap-4 py-3 hover:bg-slate-50">
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium text-ink">{event.awb ?? "AWB unavailable"}</div>
                        <div className="mt-1 truncate text-xs text-muted">{event.reason_code ?? "Reason unavailable"} · {formatDate(event.discovered_at)}</div>
                      </div>
                      <StatusPill value={event.status} />
                    </Link>
                  ))}
                </div>
              ) : data.intakeError ? null : <div className="mt-4"><EmptyState title="No intake events available" message="Events will appear here after the backend records an NDR intake scan." /></div>}
            </div>
            <div className="rounded-xl border border-line bg-white p-5 shadow-panel">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="font-semibold text-ink">Human operations</h2>
                  <p className="mt-1 text-xs text-muted">Cases needing operator attention.</p>
                </div>
                <Link to="/queue" className="text-sm font-semibold text-brand hover:text-brand-dark">Open queue <span aria-hidden="true">→</span></Link>
              </div>
              {openCases.length ? (
                <div className="mt-4 divide-y divide-line">
                  {openCases.slice(0, 5).map((item) => (
                    <Link key={item.case_id} to={`/cases/${encodeURIComponent(item.case_id)}`} className="flex items-center justify-between gap-3 py-3 hover:bg-slate-50">
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium text-ink">{item.awb ?? "AWB unavailable"} <span className="font-normal text-muted">· {item.escalation_reason.replaceAll("_", " ")}</span></div>
                        <div className="mt-1 text-xs text-muted">{item.priority} priority</div>
                      </div>
                      <StatusPill value={item.status} />
                    </Link>
                  ))}
                </div>
              ) : data.caseError ? null : <div className="mt-4"><EmptyState title="No open human cases" message="There are no pending, assigned, or in-progress cases in the current API response." /></div>}
            </div>
          </section>

          <section className="mt-5 rounded-xl border border-line bg-white p-5 shadow-panel">
            <h2 className="font-semibold text-ink">Outcome reporting</h2>
            <p className="mt-1 max-w-3xl text-sm leading-6 text-muted">
              Delivery rescue rate: {data.metrics?.delivery_rescue_rate_percent === null || data.metrics?.delivery_rescue_rate_percent === undefined ? "unavailable" : `${data.metrics.delivery_rescue_rate_percent.toFixed(1)}%`}. {data.metrics?.delivery_rescue_rate_note ?? "Verified delivery outcomes are unavailable."}
            </p>
            <p className="mt-2 text-xs text-muted">
              Average time to resolve an operator case: {avgResolution === null || avgResolution === undefined ? "unavailable" : `${Math.round(avgResolution / 60)} minutes`}. Case resolution and simulated TMS writes are not delivery outcomes.
            </p>
          </section>
        </>
      )}
    </>
  );
}
