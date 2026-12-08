"use client";

import { useEffect, useState } from "react";
import { Wrench } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { isForbidden, listSetup, type SetupClient, type SetupSetting } from "@/lib/setup";

/**
 * Which provider key the agents use, and whether this deployment has one.
 *
 * Read-only on purpose. This screen used to offer a form for Anthropic and
 * OpenAI keys that saved nothing and showed a made-up masked prefix, so a
 * person could paste a real secret into it and believe it was stored. The key
 * lives on the Setup screen, which writes through `/v1/setup`; this panel only
 * reads the same list, takes `configured` and `source` from it, and never
 * renders a hint — not even a masked one.
 */

type State =
  | { kind: "loading" }
  | { kind: "forbidden" }
  | { kind: "error" }
  | { kind: "ready"; setting: SetupSetting | null };

const SOURCE_LABEL: Record<SetupSetting["source"], string> = {
  environment: "Set in environment",
  database: "Set in app",
  unset: "Not set"
};

export function AgentProviderKey({
  client,
  onOpenSetup
}: {
  client: SetupClient;
  onOpenSetup: () => void;
}) {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let live = true;
    listSetup(client)
      .then((settings) => {
        if (live) {
          setState({
            kind: "ready",
            setting: settings.find((setting) => setting.key === "anthropic_api_key") ?? null
          });
        }
      })
      .catch((error: unknown) => {
        if (live) setState({ kind: isForbidden(error) ? "forbidden" : "error" });
      });
    return () => {
      live = false;
    };
  }, [client]);

  const status =
    state.kind === "loading"
      ? "Checking…"
      : state.kind === "forbidden"
        ? "Only an administrator can see whether it is set."
        : state.kind === "error"
          ? "Couldn’t read the setup status."
          : state.setting
            ? state.setting.configured
              ? SOURCE_LABEL[state.setting.source]
              : "Not set — agents will not run until it is."
            : "This deployment does not report it.";

  return (
    <Panel>
      <div className="grid gap-3">
        <p className="m-0 text-muted leading-normal">
          Agents call one AI provider, Anthropic, with a single key for the whole deployment. It is
          entered on the Setup screen, and it is never shown again once saved — not here, not there.
        </p>
        <div className="flex items-center justify-between gap-3 p-3.5 rounded border border-teal/[0.16] bg-[#0d2029] max-[620px]:flex-wrap">
          <div>
            <strong className="text-sm">Anthropic API key</strong>
            <p className="m-0 mt-0.5 text-muted text-xs" aria-live="polite">{status}</p>
          </div>
          <Button variant="ghost" type="button" onClick={onOpenSetup}>
            <Wrench size={15} aria-hidden />
            Open Setup
          </Button>
        </div>
      </div>
    </Panel>
  );
}
