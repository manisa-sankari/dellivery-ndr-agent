import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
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
import type {
  ConversationListResponse,
  ConversationStatus,
} from "../types";

const pageSize = 25;
const statuses: ConversationStatus[] = [
  "INITIATED",
  "CONTACTED",
  "AWAITING_CUSTOMER",
  "COLLECTING_INFORMATION",
  "AWAITING_CONFIRMATION",
  "VALIDATING",
  "READY_FOR_WRITEBACK",
  "RESOLVED",
  "REFUSED",
  "ESCALATED",
  "OPTED_OUT",
  "CLOSED",
];

export default function ConversationExplorerPage() {
  const { token, disconnect } = useAuth();
  const [data, setData] = useState<ConversationListResponse | null>(null);
  const [status, setStatus] = useState("");
  const [searchText, setSearchText] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError("");
    const params = new URLSearchParams({
      limit: String(pageSize),
      offset: String(page * pageSize),
    });
    if (status) params.set("status", status);
    if (search) params.set("search", search);
    try {
      setData(
        await api.get<ConversationListResponse>(
          `/api/ops/conversations?${params.toString()}`,
          token,
          disconnect,
        ),
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to load conversations.");
    } finally {
      setLoading(false);
    }
  }, [token, disconnect, page, search, status]);

  useEffect(() => { void load(); }, [load]);

  function submitSearch(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPage(0);
    setSearch(searchText.trim());
  }

  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const firstItem = total === 0 ? 0 : page * pageSize + 1;
  const lastItem = Math.min((page + 1) * pageSize, total);

  return (
    <>
      <PageHeader
        title="Conversation explorer"
        description="Search tenant-scoped conversations and review their recorded workflow history."
        action={
          <button
            onClick={() => void load()}
            className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Refresh
          </button>
        }
      />
      <form
        onSubmit={submitSearch}
        className="mb-5 grid gap-3 rounded-xl border border-line bg-white p-4 shadow-panel sm:grid-cols-[minmax(240px,1fr)_220px_auto]"
      >
        <label>
          <span className="mb-1.5 block text-xs font-semibold text-slate-600">Search AWB or NDR ID</span>
          <input
            aria-label="Search AWB or NDR ID"
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            placeholder="Enter an AWB or NDR ID"
            className="field-control"
          />
        </label>
        <label>
          <span className="mb-1.5 block text-xs font-semibold text-slate-600">Conversation status</span>
          <select
            aria-label="Conversation status"
            value={status}
            onChange={(event) => { setStatus(event.target.value); setPage(0); }}
            className="field-control"
          >
            <option value="">All statuses</option>
            {statuses.map((item) => <option key={item} value={item}>{item.replaceAll("_", " ")}</option>)}
          </select>
        </label>
        <div className="flex items-end">
          <button type="submit" className="rounded-lg bg-brand px-4 py-2.5 text-sm font-semibold text-white hover:bg-brand-dark">
            Search
          </button>
        </div>
      </form>

      {loading ? <LoadingState label="Loading conversations..." /> : error ? (
        <ErrorState message={error} retry={() => void load()} />
      ) : !data?.conversations.length ? (
        <EmptyState
          title={search || status ? "No matching conversations" : "No conversations available"}
          message={search || status
            ? "Try a different AWB, NDR ID, or status filter."
            : "No conversations are available for this tenant."}
        />
      ) : (
        <section className="overflow-hidden rounded-xl border border-line bg-white shadow-panel">
          <div className="border-b border-line px-5 py-4">
            <h2 className="font-semibold text-ink">Conversations</h2>
            <p className="mt-1 text-xs text-muted">
              Showing {firstItem}–{lastItem} of {total}
            </p>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-left text-sm">
              <thead className="bg-slate-50 text-xs font-semibold uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-5 py-3">AWB / NDR ID</th>
                  <th className="px-5 py-3">Status</th>
                  <th className="px-5 py-3">Reason</th>
                  <th className="px-5 py-3">Created</th>
                  <th className="px-5 py-3">Last updated</th>
                  <th className="px-5 py-3"><span className="sr-only">Details</span></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {data.conversations.map((conversation) => (
                  <tr key={conversation.conversation_id} className="hover:bg-slate-50/70">
                    <td className="px-5 py-4">
                      <div className="font-semibold text-ink">{conversation.awb}</div>
                      <div className="mt-1 text-xs text-muted">NDR {conversation.ndr_id ?? "Not provided"}</div>
                    </td>
                    <td className="px-5 py-4"><StatusPill value={conversation.status.toLowerCase()} /></td>
                    <td className="px-5 py-4 text-slate-700">{conversation.reason_code}</td>
                    <td className="px-5 py-4 text-xs text-muted">{formatDate(conversation.created_at)}</td>
                    <td className="px-5 py-4 text-xs text-muted">{formatDate(conversation.updated_at)}</td>
                    <td className="px-5 py-4 text-right">
                      <Link
                        to={`/conversations/${encodeURIComponent(conversation.conversation_id)}`}
                        className="whitespace-nowrap font-medium text-brand hover:underline"
                      >
                        Open →
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center justify-between border-t border-line px-5 py-3 text-sm">
            <span aria-live="polite" className="text-xs text-muted">Page {page + 1} of {pageCount}</span>
            <div className="flex gap-2">
              <button
                disabled={page === 0}
                onClick={() => setPage((current) => Math.max(0, current - 1))}
                className="rounded-md border border-line px-3 py-1.5 text-xs font-medium disabled:opacity-40"
              >
                Previous
              </button>
              <button
                disabled={page + 1 >= pageCount}
                onClick={() => setPage((current) => Math.min(pageCount - 1, current + 1))}
                className="rounded-md border border-line px-3 py-1.5 text-xs font-medium disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        </section>
      )}
    </>
  );
}
