import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import QueuePage from "./QueuePage";

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  ApiError: class ApiError extends Error {
    constructor(message: string, readonly status: number) { super(message); }
  },
}));
vi.mock("../api/client", () => ({ api: { get: apiMocks.get, post: apiMocks.post }, ApiError: apiMocks.ApiError }));

const pendingCase = {
  case_id: "case-1",
  tenant_id: "tenant-1",
  conversation_id: "conversation-1",
  cycle_id: 1,
  awb: "awb-123",
  ndr_id: "ndr-123",
  escalation_reason: "no_response",
  priority: "normal",
  status: "pending",
  assigned_operator_id: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  claimed_at: null,
  released_at: null,
  resolved_at: null,
};

function TokenLoader() {
  const { connect } = useAuth();
  useEffect(() => connect("signed.jwt.token"), [connect]);
  return null;
}

function renderQueue() {
  return render(<AuthProvider><MemoryRouter><TokenLoader /><QueuePage /></MemoryRouter></AuthProvider>);
}

describe("operator queue workflow", () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.get.mockResolvedValue({ cases: [pendingCase] });
  });

  it("claims a pending case through the authenticated operator API", async () => {
    apiMocks.post.mockResolvedValue({ case: { ...pendingCase, status: "assigned" } });
    apiMocks.get
      .mockResolvedValueOnce({ cases: [pendingCase] })
      .mockResolvedValueOnce({ cases: [{ ...pendingCase, status: "assigned", assigned_operator_id: "operator-1" }] });
    renderQueue();
    fireEvent.click(await screen.findByRole("button", { name: "Claim" }));
    await waitFor(() => expect(apiMocks.post).toHaveBeenCalledWith(
      "/api/ops/cases/case-1/claim",
      "signed.jwt.token",
      {},
      expect.any(Function),
    ));
    expect(await screen.findByText("assigned")).toBeVisible();
  });

  it("surfaces forbidden claim actions instead of reporting success", async () => {
    apiMocks.post.mockRejectedValue(new apiMocks.ApiError("operator role required", 403));
    renderQueue();
    fireEvent.click(await screen.findByRole("button", { name: "Claim" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toBeVisible();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(alert).toHaveTextContent(/operator role/i);
    expect(apiMocks.post).toHaveBeenCalledWith(
      "/api/ops/cases/case-1/claim",
      "signed.jwt.token",
      {},
      expect.any(Function),
    );
    expect(screen.getByText("pending")).toBeVisible();
    expect(screen.getByRole("button", { name: "Claim" })).toBeVisible();
  });

  it("searches cases and navigates the server-paginated status list", async () => {
    apiMocks.get.mockResolvedValue({
      cases: [pendingCase],
      total: 51,
      limit: 50,
      offset: 0,
    });
    renderQueue();
    await screen.findByText("awb-123");

    fireEvent.change(screen.getByRole("textbox", { name: "Search AWB or NDR ID" }), {
      target: { value: "AWB-123" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search cases" }));
    await waitFor(() => expect(apiMocks.get).toHaveBeenLastCalledWith(
      "/api/ops/cases?status=pending&limit=50&offset=0&search=AWB-123",
      "signed.jwt.token",
      expect.any(Function),
    ));

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(apiMocks.get).toHaveBeenLastCalledWith(
      "/api/ops/cases?status=pending&limit=50&offset=50&search=AWB-123",
      "signed.jwt.token",
      expect.any(Function),
    ));
  });
});
