import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

const navigation = [
  { to: "/", label: "Overview", icon: "▦", end: true },
  { to: "/chat", label: "Customer chat", icon: "✉", end: false },
  { to: "/conversations", label: "Conversations", icon: "▣", end: false },
  { to: "/ndrs", label: "NDR events", icon: "◷", end: false },
  { to: "/queue", label: "Operations queue", icon: "▤", end: false },
];

function isPublicDemoToken(token: string | null): boolean {
  if (!token) return false;
  try {
    const parts = token.split(".");
    if (parts.length !== 3) return false;
    const payload = JSON.parse(atob(parts[1].replace(/-/g, "+").replace(/_/g, "/")));
    return payload?.token_use === "public_demo";
  } catch {
    return false;
  }
}

export default function AppShell() {
  const { token, disconnect } = useAuth();
  const navigate = useNavigate();
  const publicDemo = isPublicDemoToken(token);

  function signOut() {
    disconnect();
    navigate("/connect", { replace: true });
  }

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <aside className="fixed inset-y-0 left-0 z-20 hidden w-64 flex-col border-r border-line bg-white lg:flex">
        <div className="flex h-[76px] items-center gap-3 border-b border-line px-6">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand text-white">
            <svg aria-hidden="true" viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path d="M4 7h10l6 5-6 5H4zM8 12h8" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </div>
          <div>
            <div className="font-semibold tracking-tight">dellivery</div>
            <div className="text-[11px] font-medium uppercase tracking-[.13em] text-muted">Operations</div>
          </div>
        </div>
        <nav aria-label="Main navigation" className="flex-1 space-y-1 px-3 py-6">
          <p className="mb-3 px-3 text-[10px] font-semibold uppercase tracking-[.15em] text-slate-400">Workspace</p>
          {navigation.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                `flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition ${
                  isActive ? "bg-brand-soft text-brand-dark" : "text-slate-600 hover:bg-slate-50 hover:text-ink"
                }`
              }
            >
              <span aria-hidden="true" className="w-5 text-center text-base">{item.icon}</span>
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-line p-4">
          <div className="mb-3 rounded-lg bg-slate-50 px-3 py-2.5 text-xs leading-5 text-muted">
            Access token is kept in memory only for this tab.
          </div>
          <button onClick={signOut} className="w-full rounded-lg px-3 py-2 text-left text-sm font-medium text-slate-600 hover:bg-slate-50">
            Disconnect
          </button>
        </div>
      </aside>

      <div className="lg:pl-64">
        <header className="sticky top-0 z-10 flex min-h-[64px] items-center justify-between border-b border-line bg-white/95 px-5 backdrop-blur sm:px-8">
          <div className="flex items-center gap-2 font-semibold lg:hidden">
            <span className="text-brand">◆</span> dellivery <span className="text-muted">/ Ops</span>
          </div>
          <div className="hidden text-sm text-muted lg:block">NDR operations workspace</div>
          <div className="flex items-center gap-3">
            {publicDemo && (
              <span className="rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-xs font-semibold text-amber-900">
                Synthetic Demo Mode
              </span>
            )}
            <div className="flex items-center gap-2">
              <span className="h-2 w-2 rounded-full bg-emerald-500" />
              <span className="text-xs font-medium text-slate-600">Access token in memory</span>
            </div>
          </div>
        </header>
        <nav aria-label="Mobile navigation" className="flex gap-2 overflow-x-auto border-b border-line bg-white px-4 py-2 lg:hidden">
          {navigation.map((item) => (
            <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) =>
              `whitespace-nowrap rounded-lg px-3 py-2 text-xs font-medium ${isActive ? "bg-brand-soft text-brand-dark" : "text-slate-600"}`
            }>
              {item.label}
            </NavLink>
          ))}
          <button onClick={signOut} className="whitespace-nowrap rounded-lg px-3 py-2 text-xs font-medium text-slate-500">Disconnect</button>
        </nav>
        <main className="mx-auto max-w-[1440px] px-4 py-7 sm:px-8 sm:py-9">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
