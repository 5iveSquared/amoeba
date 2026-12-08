import type { ApiResponse } from "@/lib/api";

/**
 * Types and fetchers for the deployment setup API
 * (docs/features/setup-configuration.md, "Backend — workstream S").
 *
 * Production ran without a Google OAuth client and without an Anthropic key,
 * and the only symptom was Google answering "Missing required parameter:
 * client_id". Everything here exists so that a person can see which settings a
 * deployment is missing, and fix them, from inside the app.
 *
 * Values are never returned by the API. A row says whether it is configured and
 * where from; at most it carries a `hint` — a masked client id, or the frontend
 * URL in the clear, because the callback URL has to be readable to be
 * registered. Nothing here ever asks for a value back.
 */

/** Structural client: `AmoebaApiClient` satisfies it; tests pass a mock. */
export type SetupClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  put<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
  delete<T>(path: string): Promise<ApiResponse<T>>;
};

/** Where the effective value comes from. The environment always wins. */
export type SetupSource = "environment" | "database" | "unset";

export type SetupSetting = {
  key: string;
  label: string;
  /** What breaks without it, in the server's words. */
  description: string;
  source: SetupSource;
  configured: boolean;
  /** A masked client id, or the frontend URL. Never a secret. */
  hint: string | null;
  /**
   * What stops working while this is unset.
   *
   * The server sends one sentence; an earlier draft of the contract said a list
   * of feature names. Both are accepted and normalised to a list, so whichever
   * one arrives is rendered rather than dropped.
   */
  required_for: string[];
  /**
   * The environment variable that overrides this setting, as the server names
   * it. Falls back to `ENV_VAR_FOR` for a row that does not say.
   */
  envVar: string | null;
  /** False for the two settings that can only come from the environment. */
  editable: boolean;
  /** True when the value must never be shown, not even masked. */
  secret: boolean;
  /**
   * `"text"` for a value that is typed in, `"boolean"` for a switch.
   *
   * A switch is rendered as two buttons, shows its current position, and is
   * never counted among the settings that are missing — for a switch, off is
   * an answer rather than an omission.
   */
  kind: "text" | "boolean";
};

/**
 * The settings that can only ever live in the environment, and why.
 *
 * Both reasons are structural rather than cautious: the encryption key protects
 * the database a stored copy would sit in, and the scheduler token is checked
 * before any database read happens at all.
 */
export const ENV_ONLY: Record<string, { envVar: string; reason: string }> = {
  token_encryption_key: {
    envVar: "AMOEBA_TOKEN_ENCRYPTION_KEY",
    reason:
      "It encrypts every stored credential, including the ones on this screen. A key kept in the database it protects would protect nothing — a stolen dump would arrive with its own key."
  },
  google_scheduler_token: {
    envVar: "AMOEBA_GOOGLE_SCHEDULER_TOKEN",
    reason:
      "It authenticates callers on their way into the app, before any database read happens, so there is no point in the request at which a stored value could be looked up."
  }
};

/** Environment variable that overrides each setting, for the instructions. */
export const ENV_VAR_FOR: Record<string, string> = {
  google_client_id: "AMOEBA_GOOGLE_CLIENT_ID",
  google_client_secret: "AMOEBA_GOOGLE_CLIENT_SECRET",
  anthropic_api_key: "ANTHROPIC_API_KEY",
  frontend_url: "AMOEBA_FRONTEND_URL",
  token_encryption_key: ENV_ONLY.token_encryption_key.envVar,
  google_scheduler_token: ENV_ONLY.google_scheduler_token.envVar
};

/**
 * Copy of last resort, for a row the server described thinly.
 *
 * The server owns the labels and descriptions. But a row that arrives without
 * one should still say what it is and what breaks, rather than showing a bare
 * key — the whole point of the screen is that nobody has to already know.
 */
const FALLBACK: Record<string, { label: string; description: string; secret: boolean }> = {
  google_client_id: {
    label: "Google OAuth client ID",
    description:
      "Without it, connecting Gmail fails at Google with “Missing required parameter: client_id” and no mail is ever read.",
    secret: false
  },
  google_client_secret: {
    label: "Google OAuth client secret",
    description:
      "Without it, Google issues the authorisation code but the token exchange fails, so a connection is never completed.",
    secret: true
  },
  anthropic_api_key: {
    label: "Anthropic API key",
    description: "Without it, no agent runs and no email is classified.",
    secret: true
  },
  frontend_url: {
    label: "Frontend URL",
    description:
      "The Gmail callback URL is derived from it. If it is wrong, Google refuses the redirect.",
    secret: false
  },
  token_encryption_key: {
    label: "Token encryption key",
    description:
      "Without it, nothing can be stored encrypted: no Gmail token, no Stripe key, and none of the settings on this screen.",
    secret: true
  },
  google_scheduler_token: {
    label: "Scheduler token",
    description:
      "Without it, the scheduled endpoints refuse to run, so the inbox only fills when someone syncs it by hand.",
    secret: true
  }
};

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

/**
 * Turn one row from the API into a setting this screen can render.
 *
 * Deliberately forgiving about fields. The backend is being written alongside
 * this screen, so a row may arrive without `secret`, without `required_for`, or
 * without `source`. A missing field is filled from what the row does say — and
 * the two safe-by-default choices are made in the cautious direction: an
 * unrecognised key with no `secret` flag is treated as a secret, so its hint is
 * not rendered, and a row with no `editable` flag is editable only if it is not
 * one of the two env-only keys. Returns null when there is not even a key,
 * because a row that cannot be identified cannot be saved either.
 */
export function normalizeSetting(raw: unknown): SetupSetting | null {
  if (!raw || typeof raw !== "object") return null;
  const row = raw as Record<string, unknown>;
  const key = text(row.key);
  if (!key) return null;

  const fallback = FALLBACK[key];
  const envOnly = key in ENV_ONLY;
  const configured =
    typeof row.configured === "boolean"
      ? row.configured
      : text(row.source) === "environment" || text(row.source) === "database";

  const declaredSource = text(row.source);
  const source: SetupSource =
    declaredSource === "environment" || declaredSource === "database" || declaredSource === "unset"
      ? declaredSource
      : configured
        ? envOnly
          ? "environment"
          : "database"
        : "unset";

  return {
    key,
    label: text(row.label) ?? fallback?.label ?? key,
    description: text(row.description) ?? fallback?.description ?? "",
    source,
    configured: source === "unset" ? false : configured,
    hint: text(row.hint),
    required_for: Array.isArray(row.required_for)
      ? row.required_for.filter((entry): entry is string => typeof entry === "string")
      : text(row.required_for)
        ? [text(row.required_for) as string]
        : [],
    envVar: text(row.env_var) ?? ENV_VAR_FOR[key] ?? null,
    editable: typeof row.editable === "boolean" ? row.editable : !envOnly,
    secret: typeof row.secret === "boolean" ? row.secret : (fallback?.secret ?? true),
    // Text unless the server says otherwise: a row whose kind did not arrive
    // gets the input it would have had before switches existed, which is worse
    // than a switch but never wrong about what a value is.
    kind: text(row.kind) === "boolean" ? "boolean" : "text"
  };
}

/** Every setting this deployment knows about. Never any values. */
export function listSetup(client: SetupClient): Promise<SetupSetting[]> {
  return client.get<unknown>("/v1/setup").then((response) => {
    const rows = Array.isArray(response.data) ? response.data : [];
    return rows
      .map(normalizeSetting)
      .filter((setting): setting is SetupSetting => setting !== null);
  });
}

/**
 * Store a value for one setting.
 *
 * The updated row comes back, but callers re-read the whole list anyway: a
 * write can change what another row means — saving the frontend URL changes the
 * callback URL shown on the Google rows.
 */
export function putSetting(
  client: SetupClient,
  key: string,
  value: string
): Promise<SetupSetting | null> {
  return client
    .put<unknown>(`/v1/setup/${encodeURIComponent(key)}`, { value })
    .then((response) => normalizeSetting(response.data));
}

/** Clear a stored value, falling back to the environment or to unset. */
export function clearSetting(client: SetupClient, key: string): Promise<void> {
  return client.delete<unknown>(`/v1/setup/${encodeURIComponent(key)}`).then(() => undefined);
}

/**
 * The exact redirect URI to register on the OAuth client.
 *
 * Built from the frontend URL the server reports, never from the browser's own
 * location: the value Google has to match is the one the backend will send, and
 * this page may well be open on a different host to the one that is configured.
 * Null when the frontend URL is unset — or when its hint is masked rather than
 * a URL — because a guessed callback URL registered in Google is worse than
 * none.
 */
export function callbackUrlFrom(settings: SetupSetting[]): string | null {
  const frontend = settings.find((setting) => setting.key === "frontend_url");
  const base = frontend?.hint?.trim();
  if (!base || !/^https?:\/\//i.test(base)) return null;
  return `${base.replace(/\/+$/, "")}/api/gmail/callback`;
}

/**
 * Whether the Google OAuth client is usable, for screens that offer "Connect".
 *
 * Three answers, and the third one matters: `null` means the setup API did not
 * say — it failed, or it does not list the key yet. Callers must treat that as
 * "carry on", never as "unset". Blocking a working deployment's Connect button
 * because a status call failed would be a worse bug than the one this fixes.
 */
export function googleClientConfigured(settings: SetupSetting[]): boolean | null {
  const rows = settings.filter(
    (setting) => setting.key === "google_client_id" || setting.key === "google_client_secret"
  );
  if (rows.length === 0) return null;
  return rows.every((setting) => setting.configured);
}

export function messageFor(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

export function isForbidden(error: unknown): boolean {
  return Boolean(
    error &&
      typeof error === "object" &&
      "status" in error &&
      (error as { status?: unknown }).status === 403
  );
}
