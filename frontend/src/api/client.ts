export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/+$/, "");

export async function apiRequest<T>(
  path: string,
  token: string,
  options: RequestInit = {},
  onUnauthorized?: () => void,
): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  headers.set("Accept", "application/json");
  if (options.body !== undefined) headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}${path}`, { ...options, headers });
  } catch {
    throw new ApiError("Could not reach the API. Check the server and API URL.", 0);
  }

  if (response.status === 401) {
    onUnauthorized?.();
    throw new ApiError("Your access token is no longer valid. Connect again.", 401);
  }
  if (!response.ok) {
    const messages: Record<number, string> = {
      403: "Your account is not authorized for this operation.",
      404: "This record is unavailable or does not exist.",
      409: "This case changed state. Refresh and try again.",
      503: "The API is unavailable or authentication is not configured.",
      500: "The server encountered an error. Try again later.",
    };
    throw new ApiError(messages[response.status] ?? `The API returned an error (${response.status}).`, response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  get: <T>(path: string, token: string, onUnauthorized?: () => void) =>
    apiRequest<T>(path, token, {}, onUnauthorized),
  post: <T>(
    path: string,
    token: string,
    body: unknown = {},
    onUnauthorized?: () => void,
  ) =>
    apiRequest<T>(
      path,
      token,
      { method: "POST", body: JSON.stringify(body) },
      onUnauthorized,
    ),
  patch: <T>(
    path: string,
    token: string,
    body: unknown,
    onUnauthorized?: () => void,
  ) =>
    apiRequest<T>(
      path,
      token,
      { method: "PATCH", body: JSON.stringify(body) },
      onUnauthorized,
    ),
};

export type PublicDemoSessionResponse = {
  access_token: string;
  token_type: string;
  expires_in: number;
  tenant_id: string;
  mode: string;
};

export async function createPublicDemoSession(): Promise<PublicDemoSessionResponse> {
  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}/api/demo/session`, {
      method: "POST",
      headers: { Accept: "application/json" },
    });
  } catch {
    throw new ApiError("Could not reach the API. Check the server and API URL.", 0);
  }
  if (response.status === 404) {
    throw new ApiError("Public demo access is not enabled on this deployment.", 404);
  }
  if (response.status === 429) {
    throw new ApiError("Too many demo session requests. Please wait a minute and try again.", 429);
  }
  if (!response.ok) {
    throw new ApiError("Unable to start a public demo session right now.", response.status);
  }
  return (await response.json()) as PublicDemoSessionResponse;
}
