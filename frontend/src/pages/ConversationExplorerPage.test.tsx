import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import ConversationDetailPage from "./ConversationDetailPage";
import ConversationExplorerPage from "./ConversationExplorerPage";

const apiMocks = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../api/client", () => ({ api: { get: apiMocks.get } }));

const conversation = {
  conversation_id: "conv-1",
  awb: "AWB-001",
  ndr_id: "NDR-001",
  status: "AWAITING_CUSTOMER",
  reason_code: "CUSTOMER_NOT_REACHABLE",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
};

function TokenLoader() {
  const { connect } = useAuth();
  useEffect(() => connect("signed.jwt.token"), [connect]);
  return null;
}

function renderExplorer() {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={["/conversations"]}>
        <TokenLoader />
        <Routes>
          <Route path="/conversations" element={<ConversationExplorerPage />} />
          <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
}

describe("conversation explorer", () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.get.mockResolvedValue({
      conversations: [conversation],
      total: 1,
      limit: 25,
      offset: 0,
    });
  });

  it("loads the tenant-authorized list and sends status, search, and pagination filters", async () => {
    apiMocks.get.mockResolvedValue({
      conversations: [conversation],
      total: 26,
      limit: 25,
      offset: 0,
    });
    renderExplorer();

    expect(await screen.findByText("AWB-001")).toBeVisible();
    expect(apiMocks.get).toHaveBeenCalledWith(
      "/api/ops/conversations?limit=25&offset=0",
      "signed.jwt.token",
      expect.any(Function),
    );

    fireEvent.change(screen.getByRole("textbox", { name: "Search AWB or NDR ID" }), {
      target: { value: "NDR-001" },
    });
    fireEvent.change(screen.getByRole("combobox", { name: "Conversation status" }), {
      target: { value: "AWAITING_CUSTOMER" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() => expect(apiMocks.get).toHaveBeenLastCalledWith(
      "/api/ops/conversations?limit=25&offset=0&status=AWAITING_CUSTOMER&search=NDR-001",
      "signed.jwt.token",
      expect.any(Function),
    ));

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(apiMocks.get).toHaveBeenLastCalledWith(
      "/api/ops/conversations?limit=25&offset=25&status=AWAITING_CUSTOMER&search=NDR-001",
      "signed.jwt.token",
      expect.any(Function),
    ));
  });

  it("shows loading failures and filtered empty states", async () => {
    apiMocks.get.mockRejectedValueOnce(new Error("Conversation API unavailable"));
    renderExplorer();
    expect(await screen.findByRole("alert")).toHaveTextContent("Conversation API unavailable");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("AWB-001")).toBeVisible();

    apiMocks.get.mockResolvedValueOnce({ conversations: [], total: 0, limit: 25, offset: 0 });
    fireEvent.change(screen.getByRole("textbox", { name: "Search AWB or NDR ID" }), {
      target: { value: "missing" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("heading", { name: "No matching conversations" })).toBeVisible();
  });

  it("loads detail history and workflow state with authenticated access", async () => {
    apiMocks.get.mockResolvedValue({
      ...conversation,
      messages: [{
        role: "agent",
        text: "Recorded message text",
        created_at: "2026-01-02T00:00:00Z",
        delivery_status: "recorded",
      }],
      workflow_state: {
        state: "AWAITING_CUSTOMER",
        pending_action: "wait_for_customer",
        escalation_reason: null,
        automation_paused: false,
        human_owner_id: null,
        human_owned_at: null,
        resume_state: null,
        waiting_generation: 1,
        write_actions: {},
        operator_instruction: null,
      },
    });
    render(
      <AuthProvider>
        <MemoryRouter initialEntries={["/conversations/conv-1"]}>
          <TokenLoader />
          <Routes>
            <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByRole("heading", { name: "Message history" })).toBeVisible();
    expect(screen.getByText("Recorded message text")).toBeVisible();
    expect(screen.getByText("wait_for_customer")).toBeVisible();
    expect(apiMocks.get).toHaveBeenCalledWith(
      "/api/ops/conversations/conv-1",
      "signed.jwt.token",
      expect.any(Function),
    );
  });

  it("does not display detail data when the API denies access", async () => {
    apiMocks.get.mockRejectedValue(new Error("This record is unavailable or does not exist."));
    render(
      <AuthProvider>
        <MemoryRouter initialEntries={["/conversations/private-conversation"]}>
          <TokenLoader />
          <Routes>
            <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("This record is unavailable");
    expect(screen.queryByText("AWB-001")).not.toBeInTheDocument();
  });
});
