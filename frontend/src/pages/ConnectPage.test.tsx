import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext";
import ConnectPage from "./ConnectPage";

const clientMocks = vi.hoisted(() => ({
  createPublicDemoSession: vi.fn(),
}));

vi.mock("../api/client", () => ({
  createPublicDemoSession: clientMocks.createPublicDemoSession,
}));

describe("ConnectPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("enters public demo without requiring a manually pasted JWT", async () => {
    clientMocks.createPublicDemoSession.mockResolvedValue({
      access_token: "hdr.payload.sig",
      token_type: "bearer",
      expires_in: 1800,
      tenant_id: "local-demo",
      mode: "public_demo",
    });

    render(
      <AuthProvider>
        <MemoryRouter initialEntries={["/connect"]}>
          <Routes>
            <Route path="/connect" element={<ConnectPage />} />
            <Route path="/" element={<div>Dashboard Home</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Enter Public Demo" }));
    await waitFor(() => expect(screen.getByText("Dashboard Home")).toBeInTheDocument());
  });

  it("shows useful error when public demo session fails", async () => {
    clientMocks.createPublicDemoSession.mockRejectedValue(
      new Error("Too many demo session requests. Please wait a minute and try again."),
    );

    render(
      <AuthProvider>
        <MemoryRouter initialEntries={["/connect"]}>
          <Routes>
            <Route path="/connect" element={<ConnectPage />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Enter Public Demo" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many demo session requests.",
    );
  });
});
