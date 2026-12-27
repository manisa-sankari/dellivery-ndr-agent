import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import CaseDetailPage from "./CaseDetailPage";

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  ApiError: class ApiError extends Error {
    constructor(message: string, readonly status: number) { super(message); }
  },
}));
vi.mock("../api/client", () => ({
  api: { get: apiMocks.get, post: apiMocks.post, patch: apiMocks.patch },
  ApiError: apiMocks.ApiError,
}));

const caseDetail = {
  case: {
    case_id: "case-1",
    tenant_id: "tenant-1",
    conversation_id: "conversation-1",
    cycle_id: 1,
    awb: "AWB-001",
    ndr_id: "NDR-001",
    escalation_reason: "customer_requested_human",
    priority: "normal",
    status: "in_progress" as const,
    assigned_operator_id: "operator-1",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    claimed_at: "2026-01-01T00:00:00Z",
    released_at: null,
    resolved_at: null,
    resolution_outcome: null,
  },
  audit_events: [{
    event_type: "operator_note_added",
    actor_id: "operator-1",
    details: { note: "Dispute routed for human review." },
    created_at: "2026-01-01T00:01:00Z",
  }],
  conversation: {
    conversation_id: "conversation-1",
    awb: "AWB-001",
    ndr_id: "NDR-001",
    reason_code: "CUSTOMER_REFUSED",
    state: "ESCALATED",
    messages: [{
      role: "customer" as const,
      text: "I received the wrong order",
      created_at: "2026-01-01T00:00:00Z",
      delivery_status: null,
    }],
  },
};

function TokenLoader() {
  const { connect } = useAuth();
  useEffect(() => connect("signed.jwt.token"), [connect]);
  return null;
}

function renderCase() {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={["/cases/case-1"]}>
        <TokenLoader />
        <Routes>
          <Route path="/cases/:caseId" element={<CaseDetailPage />} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
}

describe("operator case detail actions", () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.get.mockImplementation((path: string) => path === "/api/ops/ndr-intake?limit=500"
      ? Promise.resolve({ events: [] })
      : Promise.resolve(caseDetail));
    apiMocks.post.mockResolvedValue({});
    apiMocks.patch.mockResolvedValue({});
  });

  it("keeps notes internal and requires an explicit resolution outcome", async () => {
    renderCase();
    expect(await screen.findAllByText("I received the wrong order")).toHaveLength(2);
    expect(screen.getAllByText(/customer requested human/).length).toBeGreaterThan(0);
    expect(screen.getByText("Dispute routed for human review.")).toBeVisible();
    expect(screen.getByText("Actor: operator-1")).toBeVisible();

    fireEvent.change(screen.getByRole("textbox", { name: "Internal note" }), {
      target: { value: "Dispute reviewed; awaiting operator follow-up." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save internal note" }));
    await waitFor(() => expect(apiMocks.post).toHaveBeenCalledWith(
      "/api/ops/cases/case-1/notes",
      "signed.jwt.token",
      { text: "Dispute reviewed; awaiting operator follow-up." },
      expect.any(Function),
    ));

    fireEvent.change(screen.getByRole("combobox", { name: "Resolution outcome" }), {
      target: { value: "follow_up_scheduled" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Resolve with outcome" }));
    await waitFor(() => expect(apiMocks.patch).toHaveBeenCalledWith(
      "/api/ops/cases/case-1/status",
      "signed.jwt.token",
      { status: "resolved", resolution_outcome: "follow_up_scheduled" },
      expect.any(Function),
    ));
  });

  it("allows assigning a pending case to an operator", async () => {
    apiMocks.get.mockImplementation((path: string) => path === "/api/ops/ndr-intake?limit=500"
      ? Promise.resolve({ events: [] })
      : Promise.resolve({
          ...caseDetail,
          case: {
            ...caseDetail.case,
            status: "pending",
            assigned_operator_id: null,
            claimed_at: null,
          },
        }));
    renderCase();
    fireEvent.change(await screen.findByRole("textbox", { name: "Assign to operator ID" }), {
      target: { value: "operator-2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));
    await waitFor(() => expect(apiMocks.post).toHaveBeenCalledWith(
      "/api/ops/cases/case-1/assign",
      "signed.jwt.token",
      { operator_id: "operator-2" },
      expect.any(Function),
    ));
  });
});
