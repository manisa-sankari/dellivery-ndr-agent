import type { ReactNode } from "react";

export function PageHeader({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="mb-7 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink">{title}</h1>
        <p className="mt-1.5 text-sm text-muted">{description}</p>
      </div>
      {action}
    </div>
  );
}

export function ErrorState({ message, retry }: { message: string; retry?: () => void }) {
  return (
    <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-5 py-4 text-sm text-red-800">
      <p className="font-medium">We couldn’t load this information</p>
      <p className="mt-1">{message}</p>
      {retry && <button className="mt-3 font-semibold underline" onClick={retry}>Try again</button>}
    </div>
  );
}

export function EmptyState({ title, message }: { title: string; message: string }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center">
      <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-full bg-slate-100 text-slate-500">
        <svg aria-hidden="true" viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.7">
          <path d="M4 5h16v14H4zM8 9h8M8 13h5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </div>
      <h2 className="mt-4 font-semibold text-ink">{title}</h2>
      <p className="mx-auto mt-1 max-w-md text-sm text-muted">{message}</p>
    </div>
  );
}

export function StatusPill({ value }: { value: string }) {
  const palette: Record<string, string> = {
    pending: "bg-amber-50 text-amber-800 ring-amber-200",
    assigned: "bg-blue-50 text-blue-800 ring-blue-200",
    in_progress: "bg-indigo-50 text-indigo-800 ring-indigo-200",
    resolved: "bg-emerald-50 text-emerald-800 ring-emerald-200",
    cancelled: "bg-slate-100 text-slate-700 ring-slate-200",
    processed: "bg-emerald-50 text-emerald-800 ring-emerald-200",
    processing: "bg-blue-50 text-blue-800 ring-blue-200",
    failed: "bg-red-50 text-red-800 ring-red-200",
    invalid: "bg-slate-100 text-slate-700 ring-slate-200",
    confirmed: "bg-emerald-50 text-emerald-800 ring-emerald-200",
    recorded: "bg-amber-50 text-amber-800 ring-amber-200",
    uncertain: "bg-orange-50 text-orange-800 ring-orange-200",
  };
  return (
    <span className={`inline-flex rounded-full px-2.5 py-1 text-xs font-medium capitalize ring-1 ring-inset ${palette[value] ?? "bg-slate-100 text-slate-700 ring-slate-200"}`}>
      {value.replaceAll("_", " ")}
    </span>
  );
}

export function LoadingState({ label = "Loading..." }: { label?: string }) {
  return <div role="status" className="rounded-xl border border-line bg-white p-8 text-center text-sm text-muted">{label}</div>;
}

export function formatDate(value: string | null | undefined) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}
