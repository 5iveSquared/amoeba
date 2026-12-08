export type ApiMeta = Record<string, unknown>;

export type ApiResponse<T> = {
  data: T;
  meta?: ApiMeta;
};

export type ApiMutationOptions = {
  idempotencyKey?: string;
};

export class ApiConfigurationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ApiConfigurationError";
  }
}

export function getAmoebaApiUrl(value = process.env.NEXT_PUBLIC_AMOEBA_API_URL): string {
  const apiUrl = value?.trim();
  if (!apiUrl) {
    throw new ApiConfigurationError("NEXT_PUBLIC_AMOEBA_API_URL must be configured.");
  }
  try {
    new URL(apiUrl);
  } catch {
    throw new ApiConfigurationError("NEXT_PUBLIC_AMOEBA_API_URL must be a valid URL.");
  }
  return apiUrl;
}

export type ApiSession = {
  access_token: string;
};

export class ApiSessionError extends Error {
  constructor() {
    super("An authenticated Supabase session is required.");
    this.name = "ApiSessionError";
  }
}

export type ApiProblem = {
  type: string;
  title: string;
  status: number;
  detail: string;
  request_id?: string;
  errors?: ApiProblemFieldError[];
};

export type ApiProblemFieldError = {
  location: string[];
  message: string;
  type: string;
};

export class ApiProblemError extends Error {
  readonly type: string;
  readonly status: number;
  readonly title: string;
  readonly detail: string;
  readonly requestId?: string;
  readonly errors?: ApiProblemFieldError[];

  constructor(problem: ApiProblem) {
    super(problem.detail);
    this.name = "ApiProblemError";
    this.type = problem.type;
    this.status = problem.status;
    this.title = problem.title;
    this.detail = problem.detail;
    this.requestId = problem.request_id;
    this.errors = problem.errors;
  }
}

/** Longest error-body excerpt carried on {@link ApiHttpError} / {@link ApiParseError}. */
const BODY_SNIPPET_LIMIT = 500;

function snippet(text: string): string {
  const trimmed = text.trim();
  return trimmed.length > BODY_SNIPPET_LIMIT ? `${trimmed.slice(0, BODY_SNIPPET_LIMIT)}…` : trimmed;
}

/**
 * A non-2xx response that did not carry `application/problem+json`.
 *
 * The Amoeba API itself registers a global `StarletteHTTPException` handler
 * (`core/errors.py`), so its own 404s *do* arrive as problem+json. Everything
 * in front of or beside it does not: proxy/gateway HTML error pages, the
 * Next.js route handler under `app/api/`, and any failure that never reaches
 * FastAPI. Those used to fall through to `response.json()` and surface as an
 * unrelated `SyntaxError`.
 */
export class ApiHttpError extends Error {
  readonly status: number;
  readonly statusText: string;
  readonly body: string;

  constructor(status: number, body: string, statusText = "") {
    super(
      `Request failed with status ${status}${statusText ? ` ${statusText}` : ""}.${
        body ? ` ${body}` : ""
      }`
    );
    this.name = "ApiHttpError";
    this.status = status;
    this.statusText = statusText;
    this.body = body;
  }
}

/** A 2xx response whose body was not the JSON envelope the client expects. */
export class ApiParseError extends Error {
  readonly status: number;
  readonly body: string;

  constructor(message: string, status: number, body: string) {
    super(message);
    this.name = "ApiParseError";
    this.status = status;
    this.body = body;
  }
}

async function readBodySnippet(response: Response): Promise<string> {
  const text = await response
    .text()
    .catch((err: unknown) =>
      `<response body could not be read: ${err instanceof Error ? err.message : String(err)}>`
    );
  return snippet(text);
}

/** Throw a typed error for any response that is not a usable success envelope. */
async function assertOk(response: Response, url: string): Promise<void> {
  if (response.headers.get("content-type")?.includes("application/problem+json")) {
    const raw = await response.text();
    let problem: ApiProblem;
    try {
      problem = JSON.parse(raw) as ApiProblem;
    } catch {
      throw new ApiParseError(
        `${url} returned a malformed problem+json body (status ${response.status}): ${snippet(raw)}`,
        response.status,
        snippet(raw)
      );
    }
    throw new ApiProblemError(problem);
  }
  if (!response.ok) {
    throw new ApiHttpError(response.status, await readBodySnippet(response), response.statusText);
  }
}

/** Parse a success body, turning a malformed payload into a clear error. */
async function parseJsonEnvelope<T>(response: Response, url: string): Promise<ApiResponse<T>> {
  const raw = await response.text();
  if (raw.trim() === "") {
    throw new ApiParseError(
      `${url} returned an empty body with status ${response.status}.`,
      response.status,
      ""
    );
  }
  try {
    return JSON.parse(raw) as ApiResponse<T>;
  } catch {
    throw new ApiParseError(
      `${url} returned a malformed JSON body (status ${response.status}): ${snippet(raw)}`,
      response.status,
      snippet(raw)
    );
  }
}

type ApiClientOptions = {
  apiUrl: string;
  getSession: () => Promise<ApiSession | null>;
  fetcher?: typeof fetch;
  createRequestId?: () => string;
};

export type SupabaseSessionSource = {
  auth: {
    getSession: () => Promise<{ data: { session: ApiSession | null } }>;
  };
};

export function createApiClient({
  apiUrl,
  getSession,
  fetcher = fetch,
  createRequestId = () => `req_${crypto.randomUUID()}`
}: ApiClientOptions) {
  async function request<T>(
    method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
    path: string,
    { body, idempotencyKey }: { body?: unknown; idempotencyKey?: string } = {}
  ): Promise<ApiResponse<T>> {
    const session = await getSession();
    if (!session) {
      throw new ApiSessionError();
    }
    const headers: Record<string, string> = {
      Authorization: `Bearer ${session.access_token}`,
      "X-Request-ID": createRequestId()
    };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
    const url = `${apiUrl.replace(/\/$/, "")}/${path.replace(/^\//, "")}`;
    const response = await fetcher(url, {
      method,
      headers,
      ...(body === undefined ? {} : { body: JSON.stringify(body) })
    });
    await assertOk(response, url);
    if (response.status === 204) return { data: undefined as T };
    return await parseJsonEnvelope<T>(response, url);
  }

  return {
    async get<T>(path: string): Promise<ApiResponse<T>> {
      return request<T>("GET", path);
    },
    async post<T>(path: string, body: unknown, options?: ApiMutationOptions): Promise<ApiResponse<T>> {
      return request<T>("POST", path, { body, idempotencyKey: options?.idempotencyKey });
    },
    async put<T>(path: string, body: unknown, options?: ApiMutationOptions): Promise<ApiResponse<T>> {
      return request<T>("PUT", path, { body, idempotencyKey: options?.idempotencyKey });
    },
    async patch<T>(path: string, body: unknown): Promise<ApiResponse<T>> {
      return request<T>("PATCH", path, { body });
    },
    async delete<T = void>(path: string): Promise<ApiResponse<T>> {
      return request<T>("DELETE", path);
    },
    async upload<T>(path: string, formData: FormData): Promise<ApiResponse<T>> {
      const session = await getSession();
      if (!session) throw new ApiSessionError();
      const url = `${apiUrl.replace(/\/$/, "")}/${path.replace(/^\//, "")}`;
      const response = await fetcher(url, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${session.access_token}`,
          "X-Request-ID": createRequestId()
        },
        body: formData
      });
      await assertOk(response, url);
      if (response.status === 204) return { data: undefined as T };
      return await parseJsonEnvelope<T>(response, url);
    },
    async downloadBlob(path: string): Promise<{ blob: Blob; filename: string; contentType: string }> {
      const session = await getSession();
      if (!session) throw new ApiSessionError();
      const url = `${apiUrl.replace(/\/$/, "")}/${path.replace(/^\//, "")}`;
      const response = await fetcher(url, {
        method: "GET",
        headers: {
          Authorization: `Bearer ${session.access_token}`,
          "X-Request-ID": createRequestId()
        }
      });
      await assertOk(response, url);
      const blob = await response.blob();
      const disposition = response.headers.get("content-disposition") ?? "";
      const match = /filename="([^"]+)"/.exec(disposition);
      return {
        blob,
        filename: match?.[1] ?? "download",
        contentType: response.headers.get("content-type") ?? "application/octet-stream"
      };
    }
  };
}

export function createSupabaseApiClient({
  supabase,
  ...options
}: Omit<ApiClientOptions, "getSession"> & { supabase: SupabaseSessionSource }) {
  return createApiClient({
    ...options,
    getSession: async () => (await supabase.auth.getSession()).data.session
  });
}
