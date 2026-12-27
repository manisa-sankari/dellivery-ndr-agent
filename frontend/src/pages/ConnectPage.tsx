import { useState } from "react";
import type { FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

export default function ConnectPage() {
  const { token, connect } = useAuth();
  const navigate = useNavigate();
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  if (token) return <Navigate to="/" replace />;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const bearer = value.trim().replace(/^Bearer\s+/i, "");
    if (!bearer) {
      setError("Enter an access token.");
      return;
    }
    if (bearer.split(".").length !== 3) {
      setError("This does not look like a JWT. Check the token and try again.");
      return;
    }
    connect(bearer);
    setValue("");
    navigate("/", { replace: true });
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <section className="w-full max-w-md rounded-2xl border border-line bg-white p-7 shadow-panel sm:p-9">
        <div className="mb-7 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand text-white">◆</div>
          <div>
            <h1 className="text-lg font-semibold text-ink">Dellivery operations</h1>
            <p className="text-xs text-muted">Secure workspace connection</p>
          </div>
        </div>
        <h2 className="text-2xl font-semibold tracking-tight text-ink">Connect your account</h2>
        <p className="mt-2 text-sm leading-6 text-muted">
          Use an access token from your organization’s trusted identity provider, or follow the README’s local-demo CLI instructions. This dashboard does not issue credentials.
        </p>
        <form className="mt-6" onSubmit={submit}>
          <label htmlFor="access-token" className="mb-2 block text-sm font-medium text-ink">JWT access token</label>
          <input
            id="access-token"
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={value}
            onChange={(event) => { setValue(event.target.value); setError(""); }}
            placeholder="Paste access token"
            className="w-full rounded-lg border border-slate-300 px-3 py-3 font-mono text-xs outline-none transition focus:border-brand focus:ring-2 focus:ring-brand/15"
          />
          {error && <p role="alert" className="mt-2 text-sm text-red-700">{error}</p>}
          <p className="mt-2 text-xs leading-5 text-muted">
            The token stays in memory for this tab and is cleared on disconnect or page refresh. It is never saved to browser storage.
          </p>
          <button type="submit" className="mt-5 w-full rounded-lg bg-brand px-4 py-3 text-sm font-semibold text-white transition hover:bg-brand-dark focus:outline-none focus:ring-2 focus:ring-brand focus:ring-offset-2">
            Connect securely
          </button>
        </form>
        <div className="mt-6 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-900">
          Your token must include a valid tenant identity. Operator actions additionally require the <code>operator</code> role.
        </div>
      </section>
    </main>
  );
}
