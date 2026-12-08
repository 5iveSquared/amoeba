"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode
} from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  ExternalLink,
  Lock,
  RefreshCw,
  ShieldAlert,
  Terminal
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import {
  callbackUrlFrom,
  clearSetting,
  ENV_ONLY,
  ENV_VAR_FOR,
  isForbidden,
  listSetup,
  messageFor,
  putSetting,
  type SetupClient,
  type SetupSetting,
  type SetupSource
} from "@/lib/setup";

const GOOGLE_CONSOLE_URL = "https://console.cloud.google.com/apis/credentials";
const GOOGLE_CLIENT_KEYS = ["google_client_id", "google_client_secret"];

/**
 * A value to copy, with the button beside it.
 *
 * Same shape as the scheduler screen's, including the reason for holding the
 * timer: the "Copied" flag resets on a timer and this screen can be unmounted
 * while it is still pending, so the handle is kept to be cleared.
 */
function CopyLine({ label, value, name }: { label: string; value: string; name?: string }) {
  const [copied, setCopied] = useState(false);
  const resetTimer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(resetTimer.current), []);

  return (
    <div className="grid gap-1">
      <div className="flex items-center justify-between gap-2">
        <span className="text-faint text-[11px] uppercase tracking-[0.06em]">{label}</span>
        <button
          type="button"
          aria-label={`Copy ${name ?? label}`}
          onClick={() => {
            void navigator.clipboard?.writeText(value);
            setCopied(true);
            window.clearTimeout(resetTimer.current);
            resetTimer.current = window.setTimeout(() => setCopied(false), 1500);
          }}
          className="inline-flex items-center gap-1 text-teal text-[11px] hover:underline"
        >
          <Copy className="h-3 w-3" aria-hidden />
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="m-0 overflow-x-auto rounded border border-teal/[0.14] bg-[#071013] p-2.5 text-muted text-xs">
        {value}
      </pre>
    </div>
  );
}

const STATE_LABEL: Record<SetupSource, string> = {
  environment: "Set in environment",
  database: "Set in app",
  unset: "Not set"
};

const STATE_CLASS: Record<SetupSource, string> = {
  environment: "border-green/30 bg-green/10 text-green",
  database: "border-green/30 bg-green/10 text-green",
  // Louder than the other two on purpose: this is the state the whole screen
  // exists to make visible, and the one nothing else in the app announces.
  unset: "border-amber/40 bg-amber/15 text-amber font-semibold"
};

function StateBadge({ source }: { source: SetupSource }) {
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] ${STATE_CLASS[source]}`}
    >
      {source === "unset" ? (
        <AlertTriangle className="h-3 w-3" aria-hidden />
      ) : (
        <CheckCircle2 className="h-3 w-3" aria-hidden />
      )}
      {STATE_LABEL[source]}
    </span>
  );
}

function RowHeading({ setting, badge }: { setting: SetupSetting; badge?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <strong className="text-sm">{setting.label}</strong>
        {setting.description ? (
          <p className="m-0 mt-0.5 text-muted text-xs leading-normal">{setting.description}</p>
        ) : null}
        {setting.required_for.length > 0 ? (
          <p className="m-0 mt-1 text-faint text-[11px] leading-normal">
            Needed for: {setting.required_for.join(", ")}
          </p>
        ) : null}
      </div>
      {badge ?? <StateBadge source={setting.source} />}
    </div>
  );
}

/**
 * A deployment switch, as two states and one button.
 *
 * The one of these that exists decides whether Amoeba runs its own schedule
 * in-process, so the row says which position it is in rather than whether it
 * has been "set": off is an answer, and the amber "Not set" treatment the
 * credential rows get would be a false alarm here. It is still a deployment
 * change, so it goes through the same write — and therefore the same
 * `deployment.configure` permission — as every other row.
 */
function SwitchRow({
  setting,
  busy,
  error,
  readOnly,
  onSave
}: {
  setting: SetupSetting;
  busy: boolean;
  error: string | null;
  readOnly: boolean;
  onSave: (value: string) => void;
}) {
  const on = (setting.hint ?? "off").trim().toLowerCase() === "on";
  const envVar = setting.envVar ?? ENV_VAR_FOR[setting.key];

  return (
    <div className="grid gap-2.5 rounded border border-teal/[0.16] bg-[#0d2029] p-3.5">
      <RowHeading
        setting={setting}
        badge={
          <span
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] ${
              on ? "border-green/30 bg-green/10 text-green" : "border-line bg-white/[0.04] text-muted"
            }`}
          >
            {on ? <CheckCircle2 className="h-3 w-3" aria-hidden /> : null}
            {on ? "On" : "Off"}
          </span>
        }
      />

      {error ? (
        <div className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-2.5" role="alert">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
          <p className="m-0 text-xs leading-normal text-text">{error}</p>
        </div>
      ) : null}

      {setting.source === "environment" ? (
        <p className="m-0 flex items-start gap-1.5 text-muted text-xs leading-normal">
          <Lock className="mt-px h-3 w-3 shrink-0" aria-hidden />
          Set in this deployment&apos;s environment
          {envVar ? (
            <>
              {" as "}
              <code className="text-text">{envVar}</code>
            </>
          ) : null}
          . An environment variable always wins, so it cannot be changed here.
        </p>
      ) : readOnly ? null : (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" disabled={busy} onClick={() => onSave(on ? "off" : "on")}>
            {busy
              ? "Saving…"
              : `Turn ${on ? "off" : "on"} ${setting.label.toLowerCase()}`}
          </Button>
        </div>
      )}

      <p className="m-0 text-faint text-[11px] leading-normal">
        Turning this on takes effect when the API next starts. Turning it off stops the schedule
        within a minute, without a restart.
      </p>
    </div>
  );
}

/**
 * One setting the app can store, with whatever it is currently possible to do
 * to it.
 *
 * A value is never shown. A non-secret row may show the hint the server sent —
 * a masked client id, or the frontend URL — because those are what someone
 * checks against Google. A secret row shows nothing at all, not even masked
 * characters, in either direction: what was typed is gone the moment it is
 * saved.
 */
function SettingRow({
  setting,
  editing,
  busy,
  error,
  readOnly,
  onEdit,
  onCancel,
  onSave,
  onClear
}: {
  setting: SetupSetting;
  editing: boolean;
  busy: boolean;
  error: string | null;
  readOnly: boolean;
  onEdit: () => void;
  onCancel: () => void;
  onSave: (value: string) => void;
  onClear: () => void;
}) {
  const [value, setValue] = useState("");
  const inputId = `setup-${setting.key}`;
  const envVar = setting.envVar ?? ENV_VAR_FOR[setting.key];

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!value.trim()) return;
    onSave(value.trim());
    setValue("");
  }

  return (
    <div
      className={`grid gap-2.5 rounded border p-3.5 ${
        setting.source === "unset"
          ? "border-amber/30 bg-amber/[0.06]"
          : "border-teal/[0.16] bg-[#0d2029]"
      }`}
    >
      <RowHeading setting={setting} />

      {setting.hint && !setting.secret ? (
        <code className="w-fit max-w-full overflow-x-auto rounded border border-teal/[0.14] bg-[#071013] px-2 py-1 text-muted text-xs">
          {setting.hint}
        </code>
      ) : null}

      {setting.source === "environment" ? (
        <p className="m-0 flex items-start gap-1.5 text-muted text-xs leading-normal">
          <Lock className="mt-px h-3 w-3 shrink-0" aria-hidden />
          Set in this deployment&apos;s environment
          {envVar ? (
            <>
              {" as "}
              <code className="text-text">{envVar}</code>
            </>
          ) : null}
          . An environment variable always wins, so it cannot be changed here — remove it and
          restart the API if you want to manage this setting in the app.
        </p>
      ) : null}

      {error ? (
        <div className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-2.5" role="alert">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
          <p className="m-0 text-xs leading-normal text-text">{error}</p>
        </div>
      ) : null}

      {setting.source === "environment" || readOnly ? null : editing ? (
        <form className="grid gap-2" onSubmit={submit}>
          <label htmlFor={inputId} className="text-xs text-text">
            {setting.secret ? `New ${setting.label.toLowerCase()}` : setting.label}
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              id={inputId}
              type={setting.secret ? "password" : "text"}
              value={value}
              onChange={(event) => setValue(event.target.value)}
              autoComplete="off"
              spellCheck={false}
              className="max-w-[420px]"
              autoFocus
              required
            />
            <Button type="submit" disabled={busy || !value.trim()}>
              {busy ? "Saving…" : "Save"}
            </Button>
            <Button
              variant="ghost"
              type="button"
              onClick={() => {
                setValue("");
                onCancel();
              }}
            >
              Cancel
            </Button>
          </div>
          {setting.secret ? (
            <p className="m-0 flex items-start gap-1.5 text-faint text-[11px] leading-normal">
              <Lock className="mt-px h-3 w-3 shrink-0" aria-hidden />
              Stored encrypted and never shown again — afterwards this row only says that it is
              set.
            </p>
          ) : null}
        </form>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" onClick={onEdit} disabled={busy}>
            {setting.source === "database" ? `Edit ${setting.label}` : `Add ${setting.label}`}
          </Button>
          {setting.source === "database" ? (
            <Button variant="ghost" type="button" onClick={onClear} disabled={busy}>
              {busy ? "Working…" : `Clear ${setting.label}`}
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}

/**
 * A setting that can only come from the environment.
 *
 * Instructions, never an input. Offering a field here and then refusing the
 * write would be a worse experience than not offering it, and the reason each
 * one is env-only is a fact about how it is used, so it is stated rather than
 * implied.
 */
function EnvOnlyRow({ setting }: { setting: SetupSetting }) {
  const detail = ENV_ONLY[setting.key];
  const envVar =
    setting.envVar ?? detail?.envVar ?? ENV_VAR_FOR[setting.key] ?? setting.key.toUpperCase();

  return (
    <div
      className={`grid gap-2.5 rounded border p-3.5 ${
        setting.source === "unset"
          ? "border-amber/30 bg-amber/[0.06]"
          : "border-teal/[0.16] bg-[#0d2029]"
      }`}
    >
      <RowHeading setting={setting} />
      <p className="m-0 flex items-start gap-1.5 text-muted text-xs leading-normal">
        <ShieldAlert className="mt-px h-3.5 w-3.5 shrink-0 text-amber" aria-hidden />
        <span>
          <strong className="text-text">This one cannot be set in the app.</strong>{" "}
          {detail?.reason ??
            "It is read before the app can reach its own database, so there is nowhere for a stored value to be read from."}
        </span>
      </p>
      <CopyLine
        label="Add to the environment, then restart the API"
        name={`the ${setting.label} variable`}
        value={`${envVar}=…`}
      />
      <p className="m-0 flex items-start gap-1.5 text-faint text-[11px] leading-normal">
        <Terminal className="mt-px h-3 w-3 shrink-0" aria-hidden />
        {setting.source === "environment"
          ? "Already set here. Amoeba can see that it exists, and never its value."
          : "Amoeba only ever sees whether this variable exists, never what is in it."}
      </p>
    </div>
  );
}

/**
 * The Google rows, and the callback URL that has to be registered with them.
 *
 * Grouped because the two settings come from one OAuth client and the callback
 * URL belongs to the pair — showing it twice would invite someone to register
 * it twice.
 */
function GoogleClientSection({
  rows,
  callbackUrl,
  children
}: {
  rows: SetupSetting[];
  callbackUrl: string | null;
  children: ReactNode;
}) {
  return (
    <Panel
      className="grid gap-3"
      border={rows.some((row) => !row.configured) ? "border-amber/30" : "border-line"}
    >
      <div>
        <strong className="text-sm">Google OAuth client</strong>
        <p className="m-0 mt-1 text-muted text-xs leading-normal">
          Every deployment registers its own OAuth client in Google Cloud, because the callback
          URL Google has to accept is this deployment&apos;s own. A client borrowed from
          somewhere else will reject the redirect below, so there is no shared client to inherit.
        </p>
      </div>

      {callbackUrl ? (
        <CopyLine
          label="Authorised redirect URI — register exactly this"
          name="the callback URL"
          value={callbackUrl}
        />
      ) : (
        <div className="flex items-start gap-2 rounded border border-amber/30 bg-amber/5 p-3">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
          <p className="m-0 text-xs leading-normal text-muted">
            The callback URL is built from the frontend URL, which is not set yet. Set it below
            and this will show the exact URI to register.
          </p>
        </div>
      )}

      <a
        href={GOOGLE_CONSOLE_URL}
        target="_blank"
        rel="noreferrer noopener"
        className="inline-flex w-fit items-center gap-1 text-teal text-xs hover:underline"
      >
        Create or edit the client in Google Cloud
        <ExternalLink className="h-3 w-3" aria-hidden />
      </a>

      <div className="grid gap-2">{children}</div>
    </Panel>
  );
}

/**
 * What this deployment needs in order to work, and which of it is missing.
 *
 * Production ran with no Google OAuth client and no Anthropic key. Clicking
 * "Connect Gmail" sent an empty client id to Google, which answered "Access
 * blocked: Missing required parameter: client_id", and Amoeba said nothing about
 * the cause. This screen is the answer to that: every setting, its state, and
 * what stops working while it is unset.
 */
export function SetupScreen({ client }: { client: SetupClient }) {
  const [settings, setSettings] = useState<SetupSetting[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [rowError, setRowError] = useState<Record<string, string>>({});
  // A 403 is about the person, not the row: `deployment.configure` is
  // deployment-wide, so once the server has refused one write every row becomes
  // read-only rather than offering buttons that will all fail the same way.
  const [denied, setDenied] = useState(false);

  useEffect(() => {
    let current = true;
    setSettings(null);
    setLoadError(null);
    listSetup(client)
      .then((result) => {
        if (current) setSettings(result);
      })
      .catch((caught: unknown) => {
        if (current) setLoadError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, attempt]);

  const reload = useCallback(() => setAttempt((value) => value + 1), []);

  const handleFailure = useCallback((key: string, caught: unknown) => {
    if (isForbidden(caught)) setDenied(true);
    setRowError((current) => ({ ...current, [key]: messageFor(caught) }));
    setEditingKey(null);
  }, []);

  const save = useCallback(
    async (key: string, value: string) => {
      setBusyKey(key);
      setRowError((current) => {
        const next = { ...current };
        delete next[key];
        return next;
      });
      try {
        await putSetting(client, key, value);
        setEditingKey(null);
        // Re-read rather than patching the row in place: saving the frontend URL
        // changes the callback URL the Google rows show, and the server is the
        // only thing that knows whether a value it took is now the effective
        // one or is still shadowed by the environment.
        reload();
      } catch (caught) {
        handleFailure(key, caught);
      } finally {
        setBusyKey(null);
      }
    },
    [client, handleFailure, reload]
  );

  const clear = useCallback(
    async (key: string) => {
      setBusyKey(key);
      setRowError((current) => {
        const next = { ...current };
        delete next[key];
        return next;
      });
      try {
        await clearSetting(client, key);
        setEditingKey(null);
        reload();
      } catch (caught) {
        handleFailure(key, caught);
      } finally {
        setBusyKey(null);
      }
    },
    [client, handleFailure, reload]
  );

  const callbackUrl = settings ? callbackUrlFrom(settings) : null;
  // Switches are excluded: an unset switch is one left at its default, not a
  // credential somebody forgot, and counting it would leave this deployment
  // reporting a missing setting forever for choosing Cloud Scheduler.
  const unsetCount =
    settings?.filter((setting) => !setting.configured && setting.kind !== "boolean").length ?? 0;

  function renderRow(setting: SetupSetting) {
    if (!setting.editable) return <EnvOnlyRow key={setting.key} setting={setting} />;
    if (setting.kind === "boolean")
      return (
        <SwitchRow
          key={setting.key}
          setting={setting}
          busy={busyKey === setting.key}
          error={rowError[setting.key] ?? null}
          readOnly={denied}
          onSave={(value) => void save(setting.key, value)}
        />
      );
    return (
      <SettingRow
        key={setting.key}
        setting={setting}
        editing={editingKey === setting.key}
        busy={busyKey === setting.key}
        error={rowError[setting.key] ?? null}
        readOnly={denied}
        onEdit={() => setEditingKey(setting.key)}
        onCancel={() => setEditingKey(null)}
        onSave={(value) => void save(setting.key, value)}
        onClear={() => void clear(setting.key)}
      />
    );
  }

  /** Server order, with the Google client rows lifted into one section. */
  function renderAll(rows: SetupSetting[]) {
    const googleRows = rows.filter((row) => GOOGLE_CLIENT_KEYS.includes(row.key));
    let googleRendered = false;
    return rows.map((row) => {
      if (!GOOGLE_CLIENT_KEYS.includes(row.key)) return renderRow(row);
      if (googleRendered) return null;
      googleRendered = true;
      return (
        <GoogleClientSection key="google-client" rows={googleRows} callbackUrl={callbackUrl}>
          {googleRows.map(renderRow)}
        </GoogleClientSection>
      );
    });
  }

  return (
    <>
      <div className="mb-[18px]">
        <div className="text-amber text-xs font-bold uppercase tracking-[0.07em]">
          This deployment
        </div>
        <h1>Setup</h1>
        <p className="text-muted leading-normal">
          What this installation of Amoeba needs in order to work: the OAuth client Gmail
          connects through, the Anthropic key agents run on, and the URL the Google callback is
          built from. Values are never shown back, only whether each one is set.
        </p>
      </div>

      <div className="grid gap-3.5">
        {loadError ? (
          <Panel className="grid gap-3" border="border-red/30" role="alert">
            <div className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
              <div className="text-xs leading-normal">
                <p className="m-0 text-text">Amoeba could not read this deployment&apos;s setup.</p>
                <p className="m-0 mt-1 text-muted">{loadError}</p>
                <p className="m-0 mt-1 text-muted">
                  Nothing has changed. Neither state is being guessed at — retry, or reload the
                  page.
                </p>
              </div>
            </div>
            <Button variant="ghost" type="button" onClick={reload} className="w-fit">
              <RefreshCw className="h-3.5 w-3.5" aria-hidden />
              Try again
            </Button>
          </Panel>
        ) : settings === null ? (
          <Panel aria-live="polite">
            <p className="m-0 text-muted text-sm">Checking this deployment&apos;s setup…</p>
          </Panel>
        ) : settings.length === 0 ? (
          <Panel>
            <p className="m-0 text-muted text-sm">
              This deployment reported no configurable settings.
            </p>
          </Panel>
        ) : (
          <>
            {denied ? (
              <Panel border="border-amber/30" className="flex items-start gap-2">
                <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
                <p className="m-0 text-xs leading-normal text-muted">
                  Changing a deployment setting needs the{" "}
                  <code className="text-text">deployment.configure</code> permission. You can see
                  what is set and what is missing; ask someone who holds it to make the change.
                </p>
              </Panel>
            ) : unsetCount > 0 ? (
              <Panel border="border-amber/30" className="flex items-start gap-2">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
                <p className="m-0 text-xs leading-normal text-muted">
                  {unsetCount === 1
                    ? "One setting is not set."
                    : `${unsetCount} settings are not set.`}{" "}
                  Whatever depends on them fails at the point of use — Gmail at Google&apos;s
                  consent screen, agents on their first request — rather than being quietly
                  disabled.
                </p>
              </Panel>
            ) : null}

            {renderAll(settings)}
          </>
        )}
      </div>
    </>
  );
}
