import { render, screen } from "@testing-library/react";
import { useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import NdrPage from "./NdrPage";

const apiMocks = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../api/client", () => ({ api: { get: apiMocks.get } }));

function TokenLoader() {
  const { connect } = useAuth();
  useEffect(() => connect("signed.jwt.token"), [connect]);
  return null;
}

function renderNdrPage() {
  return render(<AuthProvider><MemoryRouter><TokenLoader /><NdrPage /></MemoryRouter></AuthProvider>);
}

describe("NDR list states", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows a real empty state when intake returns no events", async () => {
    apiMocks.get.mockResolvedValue({ checkpoint: null, events: [] });
    renderNdrPage();
    expect(await screen.findByRole("heading", { name: "No NDR events recorded" })).toBeVisible();
  });

  it("shows API failures and provides a retry action", async () => {
    apiMocks.get.mockRejectedValue(new Error("NDR intake unavailable"));
    renderNdrPage();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByText("NDR intake unavailable")).toBeVisible();
    expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
  });
});
