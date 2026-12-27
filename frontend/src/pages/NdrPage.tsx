import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { EmptyState, ErrorState, formatDate, LoadingState, PageHeader, StatusPill } from "../components/Ui";
import type { IntakeResponse } from "../types";

const pageSize = 10;

export default function NdrPage() {
  const { token, disconnect } = useAuth();
  const [data, setData] = useState<IntakeResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [reason, setReason] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      setData(await api.get<IntakeResponse>("/api/ops/ndr-intake?limit=500", token, disconnect));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load NDR events.");
    } finally {
      setLoading(false);
    }
  }, [token, disconnect]);

  useEffect(() => { void load(); }, [load]);
  const reasons = useMemo(() => [...new Set((data?.events ?? []).flatMap((event) => event.reason_code ? [event.reason_code] : []))].sort(), [data]);
  const filtered = useMemo(() => (data?.events ?? []).filter((event) => {
    const needle = search.trim().toLowerCase();
    return (!needle || (event.awb ?? "").toLowerCase().includes(needle) || (event.ndr_id ?? "").toLowerCase().includes(needle))
      && (!reason || event.reason_code === reason)
      && (!status || event.status === status);
  }), [data, search, reason, status]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize));
  const visible = filtered.slice((page - 1) * pageSize, page * pageSize);

  function resetFilters() {
    setSearch("");
    setReason("");
    setStatus("");
    setPage(1);
  }

  return (
    <>
      <PageHeader title="NDR events" description="Browse recent events recorded by tenant-scoped NDR intake." action={
        <button onClick={() => void load()} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Refresh</button>
      } />
      {loading && !data ? <LoadingState label="Loading NDR events..." /> : error ? <ErrorState message={error} retry={() => void load()} /> : (
        <>
          <div className="mb-4 rounded-xl border border-blue-100 bg-blue-50/70 px-4 py-3 text-xs leading-5 text-blue-900">
            The intake endpoint returns at most 500 recent events and has no pagination or language field. Filters and page navigation apply to this response only.
          </div>
          <section aria-label="NDR event filters" className="mb-4 grid gap-3 rounded-xl border border-line bg-white p-4 shadow-panel sm:grid-cols-2 xl:grid-cols-[minmax(240px,1.5fr)_minmax(180px,1fr)_minmax(160px,.8fr)_minmax(190px,1fr)]">
            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-slate-600">Search AWB or NDR ID</span>
              <input value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} placeholder="Enter AWB or NDR ID" className="field-control" />
            </label>
            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-slate-600">Reason code</span>
              <select value={reason} onChange={(event) => { setReason(event.target.value); setPage(1); }} className="field-control">
                <option value="">All reasons</option>
                {reasons.map((item) => <option key={item} value={item}>{item}</option>)}
              </select>
            </label>
            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-slate-600">Intake status</span>
              <select value={status} onChange={(event) => { setStatus(event.target.value); setPage(1); }} className="field-control">
                <option value="">All statuses</option>
                {["pending", "processing", "processed", "failed", "invalid"].map((item) => <option key={item}>{item}</option>)}
              </select>
            </label>
            <div className="flex items-end">
              <div className="w-full">
                <span className="mb-1.5 block text-xs font-semibold text-slate-600">Language</span>
                <select disabled aria-label="Language filter unavailable" className="field-control cursor-not-allowed bg-slate-50 text-slate-400">
                  <option>Language not provided by API</option>
                </select>
              </div>
            </div>
          </section>

          <section className="overflow-hidden rounded-xl border border-line bg-white shadow-panel">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-4">
              <div>
                <h2 className="font-semibold text-ink">Intake records</h2>
                <p className="mt-1 text-xs text-muted">{filtered.length} matching event{filtered.length === 1 ? "" : "s"} · latest response only</p>
              </div>
              {(search || reason || status) && <button onClick={resetFilters} className="text-sm font-medium text-brand hover:text-brand-dark">Clear filters</button>}
            </div>
            {visible.length ? (
              <>
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[760px] text-left text-sm">
                    <thead className="bg-slate-50 text-xs font-semibold uppercase tracking-wide text-slate-500">
                      <tr><th className="px-5 py-3">AWB / NDR ID</th><th className="px-5 py-3">Reason</th><th className="px-5 py-3">Intake status</th><th className="px-5 py-3">Recorded</th><th className="px-5 py-3"><span className="sr-only">Details</span></th></tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {visible.map((event) => (
                        <tr key={event.event_id} className="hover:bg-slate-50/70">
                          <td className="px-5 py-4">
                            <Link to={`/ndrs/${encodeURIComponent(event.event_id)}`} className="font-semibold text-brand hover:underline">{event.awb ?? "AWB unavailable"}</Link>
                            <div className="mt-1 text-xs text-muted">NDR {event.ndr_id ?? "ID unavailable"}</div>
                          </td>
                          <td className="px-5 py-4 text-slate-700">{event.reason_code ?? "Not provided"}</td>
                          <td className="px-5 py-4"><StatusPill value={event.status} /></td>
                          <td className="px-5 py-4 text-xs text-muted">{formatDate(event.discovered_at)}</td>
                          <td className="px-5 py-4 text-right"><Link aria-label={`View NDR event ${event.ndr_id ?? event.event_id}`} to={`/ndrs/${encodeURIComponent(event.event_id)}`} className="font-medium text-brand hover:underline">Details →</Link></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="flex items-center justify-between border-t border-line px-5 py-3 text-sm">
                  <span className="text-xs text-muted">Page {page} of {pageCount}</span>
                  <div className="flex gap-2">
                    <button disabled={page <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))} className="rounded-md border border-line px-3 py-1.5 text-xs font-medium disabled:opacity-40">Previous</button>
                    <button disabled={page >= pageCount} onClick={() => setPage((current) => Math.min(pageCount, current + 1))} className="rounded-md border border-line px-3 py-1.5 text-xs font-medium disabled:opacity-40">Next</button>
                  </div>
                </div>
              </>
            ) : <div className="p-5"><EmptyState title={data?.events.length ? "No matching events" : "No NDR events recorded"} message={data?.events.length ? "Try changing the search text or filters." : "NDR events will appear after the authenticated intake poller records them."} /></div>}
          </section>
        </>
      )}
    </>
  );
}
