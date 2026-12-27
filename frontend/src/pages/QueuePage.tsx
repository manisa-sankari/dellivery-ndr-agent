import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import type { OperationsCase, OperationsCasePage } from "../types";
import { EmptyState, ErrorState, formatDate, LoadingState, PageHeader, StatusPill } from "../components/Ui";

const tabs = [
  { value: "pending", label: "Pending" },
  { value: "assigned", label: "Assigned" },
  { value: "in_progress", label: "In progress" },
  { value: "resolved", label: "Resolved" },
];
const pageSize = 50;

export default function QueuePage() {
  const { token, disconnect } = useAuth();
  const [status, setStatus] = useState("pending");
  const [offset, setOffset] = useState(0);
  const [searchText, setSearchText] = useState("");
  const [search, setSearch] = useState("");
  const [cases, setCases] = useState<OperationsCase[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [workingCase, setWorkingCase] = useState("");

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({
        status,
        limit: String(pageSize),
        offset: String(offset),
      });
      if (search) params.set("search", search);
      const result = await api.get<OperationsCasePage>(
        `/api/ops/cases?${params.toString()}`,
        token,
        disconnect,
      );
      setCases(result.cases);
      setTotal(result.total ?? result.cases.length);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load the human operations queue.");
    } finally {
      setLoading(false);
    }
  }, [token, disconnect, status, offset, search]);

  useEffect(() => { void load(); }, [load]);

  async function claim(item: OperationsCase) {
    if (!token) return;
    setWorkingCase(item.case_id);
    setActionError("");
    try {
      await api.post(`/api/ops/cases/${encodeURIComponent(item.case_id)}/claim`, token, {}, disconnect);
      setOffset(0);
      setStatus("assigned");
    } catch (cause) {
      setActionError(cause instanceof ApiError && cause.status === 403
        ? "Your account cannot claim this case. Confirm that your token has the operator role."
        : cause instanceof Error ? cause.message : "Unable to claim this case.");
    } finally {
      setWorkingCase("");
    }
  }

  return (
    <>
      <PageHeader title="Human operations queue" description="Review escalated cases and take ownership using your authenticated operator identity." action={
        <button onClick={() => void load()} className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Refresh queue</button>
      } />
      <div role="tablist" aria-label="Case status" className="mb-4 flex flex-wrap gap-2">
      {tabs.map((tab) => (
        <button key={tab.value} role="tab" aria-selected={status === tab.value} onClick={() => { setStatus(tab.value); setOffset(0); setActionError(""); }} className={`rounded-lg px-4 py-2 text-sm font-medium transition ${status === tab.value ? "bg-brand text-white shadow-sm" : "border border-line bg-white text-slate-600 hover:bg-slate-50"}`}>
          {tab.label}
        </button>
      ))}
      </div>
      <form className="mb-4 flex flex-wrap gap-2" onSubmit={(event) => {
      event.preventDefault();
      setOffset(0);
      setSearch(searchText.trim());
      }}>
      <label className="sr-only" htmlFor="case-search">Search AWB or NDR ID</label>
      <input id="case-search" value={searchText} onChange={(event) => setSearchText(event.target.value)} placeholder="Search AWB or NDR ID" className="min-w-[220px] flex-1 rounded-lg border border-line bg-white px-3 py-2 text-sm text-ink outline-none focus:border-brand focus:ring-2 focus:ring-brand/20" />
      <button type="submit" className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Search cases</button>
      {search && <button type="button" onClick={() => { setSearchText(""); setSearch(""); setOffset(0); }} className="rounded-lg px-3 py-2 text-sm font-medium text-brand hover:underline">Clear</button>}
      </form>
      {actionError && <div className="mb-4"><ErrorState message={actionError} /></div>}
      {loading ? <LoadingState label="Loading cases..." /> : error ? <ErrorState message={error} retry={() => void load()} /> : (
        <section className="overflow-hidden rounded-xl border border-line bg-white shadow-panel">
          <div className="border-b border-line px-5 py-4">
            <h2 className="font-semibold text-ink">{tabs.find((tab) => tab.value === status)?.label} cases</h2>
            <p className="mt-1 text-xs text-muted">{total} {status.replace("_", " ")} case{total === 1 ? "" : "s"}</p>
          </div>
          {cases.length ? (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] text-left text-sm">
                <thead className="bg-slate-50 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  <tr><th className="px-5 py-3">Shipment / NDR</th><th className="px-5 py-3">Conversation</th><th className="px-5 py-3">Escalation</th><th className="px-5 py-3">Priority</th><th className="px-5 py-3">Owner</th><th className="px-5 py-3">Created</th><th className="px-5 py-3">Status</th><th className="px-5 py-3"><span className="sr-only">Actions</span></th></tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {cases.map((item) => (
                    <tr key={item.case_id} className="hover:bg-slate-50/70">
                      <td className="px-5 py-4"><div className="font-semibold text-ink">{item.awb ?? "AWB unavailable"}</div><div className="mt-1 text-xs text-muted">NDR {item.ndr_id ?? "Not linked"}</div></td>
                      <td className="px-5 py-4"><Link to={`/conversations/${encodeURIComponent(item.conversation_id)}`} className="font-medium text-brand hover:underline">View conversation</Link></td>
                      <td className="px-5 py-4 text-slate-700">{item.escalation_reason.replaceAll("_", " ")}</td>
                      <td className="px-5 py-4 capitalize text-slate-700">{item.priority}</td>
                      <td className="px-5 py-4 text-slate-700">{item.assigned_operator_id ?? "Unassigned"}</td>
                      <td className="px-5 py-4 text-xs text-muted">{formatDate(item.created_at)}</td>
                      <td className="px-5 py-4"><StatusPill value={item.status} /></td>
                      <td className="px-5 py-4 text-right">
                        {item.status === "pending" && <button disabled={workingCase === item.case_id} onClick={() => void claim(item)} className="mr-3 rounded-md bg-brand px-3 py-1.5 text-xs font-semibold text-white hover:bg-brand-dark disabled:opacity-60">{workingCase === item.case_id ? "Claiming..." : "Claim"}</button>}
                        <Link to={`/cases/${encodeURIComponent(item.case_id)}`} className="whitespace-nowrap font-medium text-brand hover:underline">Open case →</Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <div className="p-5"><EmptyState title={`No ${tabs.find((tab) => tab.value === status)?.label.toLowerCase()} cases`} message="There are no cases in this status in the current API response." /></div>}
        </section>
      )}
      {!loading && !error && total > pageSize && (
        <nav aria-label="Case pagination" className="mt-4 flex items-center justify-between">
          <span className="text-sm text-muted">Showing {offset + 1}–{Math.min(offset + cases.length, total)} of {total}</span>
          <div className="flex gap-2">
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - pageSize))} className="rounded-lg border border-line bg-white px-3 py-2 text-sm disabled:opacity-50">Previous</button>
            <button disabled={offset + pageSize >= total} onClick={() => setOffset(offset + pageSize)} className="rounded-lg border border-line bg-white px-3 py-2 text-sm disabled:opacity-50">Next</button>
          </div>
        </nav>
      )}
    </>
  );
}
