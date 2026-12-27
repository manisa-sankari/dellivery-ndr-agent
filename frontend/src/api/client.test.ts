import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiRequest } from "./client";

afterEach(() => vi.unstubAllGlobals());

function fakeResponse(status: number, body: unknown = {}) {
  return {
    status,
    ok: status >= 200 && status < 300,
    json: vi.fn().mockResolvedValue(body),
  } as unknown as Response;
}

describe("API error handling", () => {
  it("sends the connected token as a bearer credential", async () => {
    const fetchMock = vi.fn().mockResolvedValue(fakeResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);

    await apiRequest("/api/ops/cases", "signed.jwt.token");

    const [, options] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(new Headers(options.headers).get("Authorization")).toBe("Bearer signed.jwt.token");
  });

  it("clears the in-memory session on an expired or invalid token", async () => {
    const fetchMock = vi.fn().mockResolvedValue(fakeResponse(401));
    const onUnauthorized = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await expect(apiRequest("/api/ops/cases", "expired.token.here", {}, onUnauthorized))
      .rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });

  it("maps forbidden responses to a safe authorization message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(fakeResponse(403, { detail: "operator role required" })));
    await expect(apiRequest("/api/ops/cases", "valid.token.value"))
      .rejects.toMatchObject({ status: 403, message: "Your account is not authorized for this operation." });
  });

  it.each([404, 500])("returns a safe error for HTTP %s", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(fakeResponse(status, { detail: "internal traceback" })));
    const request = apiRequest("/api/ops/cases", "valid.token.value");
    await expect(request).rejects.toBeInstanceOf(ApiError);
    await expect(request).rejects.toMatchObject({
      status,
      message: status === 404
        ? "This record is unavailable or does not exist."
        : "The server encountered an error. Try again later.",
    });
  });
});
