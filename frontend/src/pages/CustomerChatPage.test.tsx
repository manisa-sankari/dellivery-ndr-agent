import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CustomerChatPage from "./CustomerChatPage";

const apiMocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
}));

const authMock = vi.hoisted(() => ({
  token: "demo-jwt-token",
  disconnect: vi.fn(),
}));

vi.mock("../api/client", () => ({
  api: apiMocks,
}));

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => authMock,
}));

const sampleEvents = [
  {
    tenant_id: "local-demo",
    event_id: "SYNTH-NDR-001",
    awb: "SYNTH-AWB-001",
    ndr_id: "SYNTH-NDR-001",
    reason_code: "CUSTOMER_NOT_REACHABLE",
    status: "processed",
    attempts: 1,
    conversation_id: "conv-seed-1",
    last_error: null,
    discovered_at: "2026-12-27T09:00:00Z",
    updated_at: "2026-12-27T09:00:00Z",
    processed_at: "2026-12-27T09:00:00Z",
  },
  {
    tenant_id: "local-demo",
    event_id: "SYNTH-NDR-005",
    awb: "SYNTH-AWB-005",
    ndr_id: "SYNTH-NDR-005",
    reason_code: "ADDRESS_ISSUE",
    status: "processed",
    attempts: 1,
    conversation_id: "conv-seed-5",
    last_error: null,
    discovered_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:00:00Z",
    processed_at: "2026-12-27T10:00:00Z",
  },
];

describe("CustomerChatPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows empty state when no synthetic NDR events are available", async () => {
    apiMocks.get.mockResolvedValue({ checkpoint: null, events: [] });
    render(
      <MemoryRouter>
        <CustomerChatPage />
      </MemoryRouter>,
    );
    expect(await screen.findByText("No synthetic NDR shipments available")).toBeInTheDocument();
  });

  it("starts a conversation, preserves conversation_id, and sends customer messages", async () => {
    apiMocks.get.mockResolvedValue({ checkpoint: null, events: sampleEvents });
    apiMocks.post
      .mockResolvedValueOnce({
        conversation_id: "eval-conv-123",
        messages: [{ text: "LOCAL DEMO SIMULATION: Please share your preferred date and slot." }],
      })
      .mockResolvedValueOnce({
        messages: [{ text: "Please confirm: schedule re-attempt on 2026-12-28 (evening)?" }],
      });

    render(
      <MemoryRouter>
        <CustomerChatPage />
      </MemoryRouter>,
    );

    const select = await screen.findByLabelText("Select synthetic AWB");
    fireEvent.change(select, { target: { value: "SYNTH-AWB-001" } });
    fireEvent.click(screen.getByRole("button", { name: "Start conversation" }));

    expect(apiMocks.post).toHaveBeenNthCalledWith(
      1,
      "/api/eval/conversations",
      "demo-jwt-token",
      { awb: "SYNTH-AWB-001" },
      authMock.disconnect,
    );
    expect(await screen.findByText(/Please share your preferred date and slot/)).toBeInTheDocument();
    expect(screen.getByText(/eval-conv-123/)).toBeInTheDocument();

    const input = screen.getByLabelText("Customer message");
    fireEvent.change(input, { target: { value: "Tomorrow evening" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(apiMocks.post).toHaveBeenNthCalledWith(
      2,
      "/api/eval/conversations/eval-conv-123/messages",
      "demo-jwt-token",
      { text: "Tomorrow evening" },
      authMock.disconnect,
    );
    expect(await screen.findByText(/schedule re-attempt on 2026-12-28 \(evening\)/)).toBeInTheDocument();
  });

  it("surfaces API errors cleanly without faking responses", async () => {
    apiMocks.get.mockResolvedValue({ checkpoint: null, events: sampleEvents });
    apiMocks.post.mockRejectedValueOnce(new Error("The API returned an error (500)."));

    render(
      <MemoryRouter>
        <CustomerChatPage />
      </MemoryRouter>,
    );

    await screen.findByLabelText("Select synthetic AWB");
    fireEvent.click(screen.getByRole("button", { name: "Start conversation" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The API returned an error (500).");
  });
});
