import { describe, expect, it, vi } from "vitest";
import {
  ApiConfigurationError,
  ApiHttpError,
  ApiParseError,
  ApiProblemError,
  ApiSessionError,
  createApiClient,
  createSupabaseApiClient,
  getAmoebaApiUrl
} from "@/lib/api";

function clientForResponse(response: Response) {
  return createApiClient({
    apiUrl: "https://api.example.test",
    getSession: async () => ({ access_token: "supabase-access-token" }),
    fetcher: vi.fn().mockResolvedValue(response)
  });
}

describe("createApiClient", () => {
  it("attaches the Supabase bearer token and request id before unwrapping data", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ data: { id: "profile-1" }, meta: { request_id: "req-server" } }), {
        status: 200,
        headers: { "content-type": "application/json" }
      })
    );
    const client = createApiClient({
      apiUrl: "https://api.example.test/",
      getSession: async () => ({ access_token: "supabase-access-token" }),
      fetcher,
      createRequestId: () => "req-client-123"
    });

    await expect(client.get<{ id: string }>("/v1/me")).resolves.toEqual({
      data: { id: "profile-1" },
      meta: { request_id: "req-server" }
    });
    expect(fetcher).toHaveBeenCalledWith(
      "https://api.example.test/v1/me",
      expect.objectContaining({
        headers: expect.objectContaining({
          Authorization: "Bearer supabase-access-token",
          "X-Request-ID": "req-client-123"
        })
      })
    );
  });

  it("sends JSON mutation bodies with a request and idempotency key", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ data: { id: "vendor-1", display_name: "UAT Supply" } }), {
        status: 201,
        headers: { "content-type": "application/json" }
      })
    );
    const client = createApiClient({
      apiUrl: "https://api.example.test",
      getSession: async () => ({ access_token: "supabase-access-token" }),
      fetcher,
      createRequestId: () => "req-client-789"
    });

    await expect(
      client.post<{ id: string }>("/v1/businesses/business-1/vendors", { display_name: "UAT Supply" }, { idempotencyKey: "vendor-create-1" })
    ).resolves.toEqual({ data: { id: "vendor-1", display_name: "UAT Supply" } });

    expect(fetcher).toHaveBeenCalledWith(
      "https://api.example.test/v1/businesses/business-1/vendors",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ display_name: "UAT Supply" }),
        headers: expect.objectContaining({
          Authorization: "Bearer supabase-access-token",
          "Content-Type": "application/json",
          "Idempotency-Key": "vendor-create-1",
          "X-Request-ID": "req-client-789"
        })
      })
    );
  });

  it("returns an empty response for a successful no-content patch", async () => {
    const client = createApiClient({
      apiUrl: "https://api.example.test",
      getSession: async () => ({ access_token: "supabase-access-token" }),
      fetcher: vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    });

    await expect(client.patch("/v1/records/record-1", { expected_version: 2 })).resolves.toEqual({ data: undefined });
  });

  it("rejects requests without an authenticated session", async () => {
    const fetcher = vi.fn();
    const client = createApiClient({
      apiUrl: "https://api.example.test",
      getSession: async () => null,
      fetcher
    });

    await expect(client.get("/v1/me")).rejects.toBeInstanceOf(ApiSessionError);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("converts problem details responses into a typed error", async () => {
    const client = createApiClient({
      apiUrl: "https://api.example.test",
      getSession: async () => ({ access_token: "supabase-access-token" }),
      fetcher: vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            type: "https://api.amoeba.app/problems/amoeba-admission-required",
            title: "Amoeba admission required",
            status: 403,
            detail: "This identity is not admitted to Amoeba.",
            request_id: "req-server-456"
          }),
          {
            status: 403,
            headers: { "content-type": "application/problem+json" }
          }
        )
      )
    });

    await expect(client.get("/v1/me")).rejects.toMatchObject({
      name: "ApiProblemError",
      status: 403,
      type: "https://api.amoeba.app/problems/amoeba-admission-required",
      requestId: "req-server-456"
    } satisfies Partial<ApiProblemError>);
  });

  it("throws ApiHttpError for a non-ok response that is not problem+json", async () => {
    // FastAPI answers an unmatched route with plain application/json — exactly
    // the shape that used to fall through and surface as a SyntaxError.
    const client = clientForResponse(
      new Response(JSON.stringify({ detail: "Not Found" }), {
        status: 404,
        statusText: "Not Found",
        headers: { "content-type": "application/json" }
      })
    );

    const error = await client.get("/v1/businesses/business-1/parties").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiHttpError);
    expect(error).not.toBeInstanceOf(SyntaxError);
    expect(error).toMatchObject({ name: "ApiHttpError", status: 404 });
    expect((error as ApiHttpError).body).toContain("Not Found");
  });

  it("throws ApiHttpError rather than SyntaxError for an HTML proxy error page", async () => {
    const client = clientForResponse(
      new Response("<html><body>502 Bad Gateway</body></html>", {
        status: 502,
        headers: { "content-type": "text/html" }
      })
    );

    const error = await client.get("/v1/me").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiHttpError);
    expect((error as ApiHttpError).status).toBe(502);
    expect((error as ApiHttpError).body).toContain("502 Bad Gateway");
  });

  it("throws a clear error for a malformed JSON body on a successful response", async () => {
    const client = clientForResponse(
      new Response("{not json", {
        status: 200,
        headers: { "content-type": "application/json" }
      })
    );

    const error = await client.get("/v1/me").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiParseError);
    expect((error as ApiParseError).message).toContain("malformed JSON body");
    expect((error as ApiParseError).message).toContain("https://api.example.test/v1/me");
  });

  it("throws a clear error for an empty body on a 200 response", async () => {
    const client = clientForResponse(
      new Response("", { status: 200, headers: { "content-type": "application/json" } })
    );

    const error = await client.get("/v1/me").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiParseError);
    expect((error as ApiParseError).message).toContain("empty body");
  });

  it("still throws ApiProblemError for a non-ok problem+json response", async () => {
    const client = clientForResponse(
      new Response(
        JSON.stringify({
          type: "https://api.amoeba.app/problems/validation-error",
          title: "Validation error",
          status: 422,
          detail: "limit must be less than or equal to 100.",
          request_id: "req-server-422"
        }),
        { status: 422, headers: { "content-type": "application/problem+json" } }
      )
    );

    const error = await client.get("/v1/businesses/business-1/customers?limit=200").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiProblemError);
    expect(error).not.toBeInstanceOf(ApiHttpError);
    expect(error).toMatchObject({ name: "ApiProblemError", status: 422, requestId: "req-server-422" });
  });

  it("surfaces upload failures as ApiHttpError", async () => {
    const client = clientForResponse(
      new Response("upstream rejected the upload", {
        status: 413,
        headers: { "content-type": "text/plain" }
      })
    );

    await expect(client.upload("/v1/businesses/business-1/uploads", new FormData())).rejects.toBeInstanceOf(
      ApiHttpError
    );
  });

  it("surfaces download failures as ApiHttpError instead of an empty blob", async () => {
    const client = clientForResponse(
      new Response("nope", { status: 500, headers: { "content-type": "text/plain" } })
    );

    await expect(client.downloadBlob("/v1/businesses/business-1/files/file-1")).rejects.toBeInstanceOf(
      ApiHttpError
    );
  });

  it("rejects missing public API configuration", () => {
    vi.stubEnv("NEXT_PUBLIC_AMOEBA_API_URL", "");

    expect(() => getAmoebaApiUrl()).toThrow("NEXT_PUBLIC_AMOEBA_API_URL must be configured.");
  });

  it("obtains the access token from the Supabase browser client", async () => {
    const getSession = vi.fn().mockResolvedValue({
      data: { session: { access_token: "supabase-browser-token" } }
    });
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ data: { id: "profile-1" } }), {
        headers: { "content-type": "application/json" }
      })
    );
    const client = createSupabaseApiClient({
      apiUrl: "https://api.example.test",
      supabase: { auth: { getSession } },
      fetcher,
      createRequestId: () => "req-client-123"
    });

    await client.get("/v1/me");

    expect(getSession).toHaveBeenCalledOnce();
    expect(fetcher).toHaveBeenCalledWith(
      "https://api.example.test/v1/me",
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: "Bearer supabase-browser-token" })
      })
    );
  });
});
