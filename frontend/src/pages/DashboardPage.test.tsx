import { render, screen } from "@testing-library/react";
import { useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import DashboardPage from "./DashboardPage";

const apiMocks = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../api/client", () => ({ api: { get: apiMocks.get } }));

function TokenLoader() {
  const { connect } = useAuth();
  useEffect(() => connect("signed.jwt.token"), [connect]);
  return null;
}

function renderDashboard() {
  return render(
    <AuthProvider>
      <MemoryRouter>
        <TokenLoader />
        <DashboardPage />
      </MemoryRouter>
    </AuthProvider>,
  );
}

describe("operations dashboard data states", () => {
  beforeEach(() => vi.clearAllMocks());

  it("distinguishes an empty tenant with no intake poll from unavailable data", async () => {
    apiMocks.get
      .mockResolvedValueOnce({ checkpoint: null, events: [] })
      .mockResolvedValueOnce({ cases: [] })
      .mockResolvedValueOnce({
        ndr_event_count: 0,
        conversation_count: 0,
        active_conversation_count: 0,
        confirmed_contact_count: 0,
        case_counts: { pending: 0, assigned: 0, in_progress: 0, resolved: 0, cancelled: 0 },
        average_case_resolution_seconds: null,
        delivery_rescue_rate_percent: null,
        delivery_rescue_rate_note: "No verified delivery outcomes.",
      });

    renderDashboard();

    expect(await screen.findByText(
      "No intake checkpoint exists for this tenant; no poll has been recorded.",
    )).toBeVisible();
    expect(screen.getByRole("heading", { name: "No intake events available" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "No open human cases" })).toBeVisible();
    expect(apiMocks.get).toHaveBeenNthCalledWith(
      1,
      "/api/ops/ndr-intake?limit=500",
      "signed.jwt.token",
      expect.any(Function),
    );
    expect(apiMocks.get).toHaveBeenNthCalledWith(
      2,
      "/api/ops/cases?status=pending,assigned,in_progress,resolved&limit=500",
      "signed.jwt.token",
      expect.any(Function),
    );
    expect(apiMocks.get).toHaveBeenNthCalledWith(
      3,
      "/api/ops/metrics",
      "signed.jwt.token",
      expect.any(Function),
    );
  });

  it("renders populated intake, poll status, and operator cases", async () => {
    apiMocks.get
      .mockResolvedValueOnce({
        checkpoint: {
          status: "succeeded",
          last_started_at: "2026-01-01T00:00:00Z",
          last_completed_at: "2026-01-01T00:00:01Z",
          last_error: null,
          events_seen: 1,
        },
        events: [{
          tenant_id: "tenant-a",
          event_id: "event-1",
          awb: "AWB-DEMO-1",
          ndr_id: "NDR-DEMO-1",
          reason_code: "CUSTOMER_NOT_REACHABLE",
          status: "processed",
          attempts: 1,
          conversation_id: "conversation-1",
          last_error: null,
          discovered_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:01Z",
          processed_at: "2026-01-01T00:00:01Z",
        }],
      })
      .mockResolvedValueOnce({
        cases: [{
          case_id: "case-1",
          tenant_id: "tenant-a",
          conversation_id: "conversation-1",
          cycle_id: 1,
          awb: "AWB-DEMO-1",
          ndr_id: "NDR-DEMO-1",
          escalation_reason: "no_response",
          priority: "normal",
          status: "pending",
          assigned_operator_id: null,
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
          claimed_at: null,
          released_at: null,
          resolved_at: null,
        }],
      })
      .mockResolvedValueOnce({
        ndr_event_count: 2000,
        conversation_count: 2000,
        active_conversation_count: 2000,
        confirmed_contact_count: 0,
        case_counts: { pending: 0, assigned: 0, in_progress: 0, resolved: 0, cancelled: 0 },
        average_case_resolution_seconds: null,
        delivery_rescue_rate_percent: null,
        delivery_rescue_rate_note: "Unavailable: no verified delivered-after-reattempt outcome source is configured.",
      });

    renderDashboard();

    expect(await screen.findAllByText("AWB-DEMO-1")).toHaveLength(2);
    expect(screen.getByText("succeeded")).toBeVisible();
    expect(screen.getByText(/events seen in last scan: 1/)).toBeVisible();
    expect(screen.getByText(/no response/i)).toBeVisible();
    expect(screen.getAllByText("2000")).toHaveLength(2);
    expect(screen.getAllByText(/delivery rescue rate: unavailable/i)).toHaveLength(2);
  });
});
