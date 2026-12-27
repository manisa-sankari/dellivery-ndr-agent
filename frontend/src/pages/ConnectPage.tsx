import { useState } from "react";
import type { FormEvent } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { createPublicDemoSession } from "../api/client";
import { useAuth } from "../auth/AuthContext";

export default function ConnectPage() {
  const { token, connect } = useAuth();
  const navigate = useNavigate();
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const [demoError, setDemoError] = useState("");
  const [enteringDemo, setEnteringDemo] = useState(false);

  if (token) return <Navigate to="/" replace />;

  async function enterPublicDemo() {
    setEnteringDemo(true);
    setDemoError("");
    setError("");
    try {
      const session = await createPublicDemoSession();
      connect(session.access_token);
      navigate("/", { replace: true });
    } catch (cause) {
      setDemoError(cause instanceof Error ? cause.message : "Could not enter public demo.");
    } finally {
      setEnteringDemo(false);
    }
  }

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

        <h2 className="text-2xl font-semibold tracking-tight text-ink">Interactive NDR Demo</h2>
        <p className="mt-2 text-sm leading-6 text-muted">
          Explore the AI NDR rescue chat and operations dashboard using isolated synthetic shipments and a simulated mock TMS.
        </p>

        <button
          type="button"
          onClick={() => void enterPublicDemo()}
          disabled={enteringDemo}
          className="mt-5 w-full rounded-lg bg-brand px-4 py-3 text-sm font-semibold text-white transition hover:bg-brand-dark focus:outline-none focus:ring-2 focus:ring-brand focus:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-60"
        >
          {enteringDemo ? "Entering Public Demo..." : "Enter Public Demo"}
        </button>
        {demoError && <p role="alert" className="mt-2 text-sm text-red-700">{demoError}</p>}

        <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-900">
          <strong>Synthetic Demo Mode:</strong> Uses fictional shipments only (`local-demo`). No real TMS APIs or customer messages are triggered.
        </div>

        <div className="my-6 flex items-center gap-3 text-xs text-slate-400">
          <div className="h-px flex-1 bg-line" />
          <span>or connect with an operator JWT</span>
          <div className="h-px flex-1 bg-line" />
        </div>

        <form onSubmit={submit}>
          <label htmlFor="access-token" className="mb-2 block text-sm font-medium text-ink">Operator JWT access token</label>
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
          <button type="submit" className="mt-4 w-full rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-700 transition hover:bg-slate-50">
            Connect with token
          </button>
        </form>
      </section>
    </main>
  );
}
