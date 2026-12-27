import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EmptyState, StatusPill } from "./Ui";

describe("operations UI states", () => {
  it("explains an empty queue without creating placeholder cases", () => {
    render(<EmptyState title="No pending cases" message="There are no cases in this status." />);
    expect(screen.getByRole("heading", { name: "No pending cases" })).toBeVisible();
    expect(screen.getByText("There are no cases in this status.")).toBeVisible();
  });

  it("renders machine status values as readable labels", () => {
    render(<StatusPill value="in_progress" />);
    expect(screen.getByText("in progress")).toBeVisible();
  });
});
