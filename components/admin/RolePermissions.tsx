"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Loader2, ShieldAlert, Users } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { useApiClient } from "@/components/ApiClientProvider";
import {
  exceedsCeiling,
  getRoleMatrix,
  setRolePermissions,
  type PermissionDefinition,
  type RoleMatrix
} from "@/lib/roles";

function messageFor(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

const RISK_STYLES: Record<string, string> = {
  high: "border-red/30 bg-red/10 text-red",
  medium: "border-amber/30 bg-amber/10 text-amber",
  low: "border-teal/20 bg-teal/10 text-muted"
};

/** Group permissions by module so the matrix reads as sections, not 23 rows. */
function byModule(permissions: PermissionDefinition[]) {
  const groups = new Map<string, PermissionDefinition[]>();
  for (const permission of permissions) {
    const existing = groups.get(permission.module_key);
    if (existing) existing.push(permission);
    else groups.set(permission.module_key, [permission]);
  }
  return [...groups.entries()];
}

/**
 * Who may do what, for every role in a business.
 *
 * This is the only interface to the permission system. Before it, the sole code
 * that had ever written a grant was a CLI hardcoded to one business and one
 * role — so administering any other business meant a database console. Since
 * writes stopped being gated on the environment, these checkboxes are the only
 * thing standing between a member and the books.
 */
export function RolePermissions({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const [matrix, setMatrix] = useState<RoleMatrix | null>(null);
  const [draft, setDraft] = useState<Record<string, Set<string>>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await getRoleMatrix(client, businessId);
      setMatrix(result);
      setDraft(
        Object.fromEntries(result.roles.map((role) => [role.id, new Set(role.granted)]))
      );
      setError(null);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
  }, [client, businessId]);

  useEffect(() => {
    void load();
  }, [load]);

  /** Roles whose draft differs from what the server holds. */
  const changed = useMemo(() => {
    if (!matrix) return [];
    return matrix.roles.filter((role) => {
      const next = draft[role.id] ?? new Set<string>();
      return (
        next.size !== role.granted.length ||
        role.granted.some((key) => !next.has(key))
      );
    });
  }, [matrix, draft]);

  function toggle(roleId: string, permissionKey: string) {
    setSaved(null);
    setDraft((current) => {
      const next = new Set(current[roleId] ?? []);
      if (next.has(permissionKey)) next.delete(permissionKey);
      else next.add(permissionKey);
      return { ...current, [roleId]: next };
    });
  }

  async function save() {
    if (!matrix) return;
    setSaving(true);
    setError(null);
    try {
      // One request per changed role. The endpoint replaces a role's whole set,
      // so sending only what changed keeps an untouched role untouched even if
      // someone else edited it between load and save.
      for (const role of changed) {
        await setRolePermissions(client, businessId, role.id, [...(draft[role.id] ?? [])]);
      }
      setSaved(
        `Saved ${changed.length} ${changed.length === 1 ? "role" : "roles"}.`
      );
      await load();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setSaving(false);
    }
  }

  if (loading) {
    return (
      <Panel>
        <p className="m-0 flex items-center gap-2 text-muted text-sm">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          Loading roles…
        </p>
      </Panel>
    );
  }

  if (error && !matrix) {
    return (
      <Panel className="grid gap-2">
        <div className="flex items-start gap-2">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
          <div className="text-xs leading-normal">
            <p className="m-0 text-text">{error}</p>
            <p className="m-0 mt-1 text-muted">
              Managing permissions needs <code>memberships.manage</code>. On a business
              where no role holds it yet, the first grant has to be made outside the app:
            </p>
            <pre className="m-0 mt-2 overflow-x-auto rounded border border-teal/[0.14] bg-[#071013] p-2.5 text-muted text-[11px]">
{`amoeba-api grant-role-permission \\
  --business ${businessId} \\
  --role owner --permission memberships.manage`}
            </pre>
          </div>
        </div>
      </Panel>
    );
  }

  if (!matrix) return null;

  return (
    <div className="grid gap-4">
      <Panel className="grid gap-3">
        <div>
          <h3 className="m-0 text-sm">Who can do what</h3>
          <p className="m-0 mt-1 text-muted text-xs leading-normal">
            A role with nothing ticked grants nothing, so a member holding only that role
            can read but never write. Changes take effect immediately for everyone holding
            the role.
          </p>
        </div>

        {error ? (
          <div className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
            <p className="m-0 text-xs leading-normal text-text">{error}</p>
          </div>
        ) : null}
        {saved ? (
          <p className="m-0 text-xs text-green">{saved}</p>
        ) : null}

        <div className="overflow-x-auto">
          <Table>
            <thead>
              <tr>
                <Th scope="col">Permission</Th>
                {matrix.roles.map((role) => (
                  <Th key={role.id} scope="col" className="text-center whitespace-nowrap">
                    <span className="block">{role.name}</span>
                    <span className="mt-0.5 flex items-center justify-center gap-1 font-normal text-faint text-[10px]">
                      <Users className="h-2.5 w-2.5" aria-hidden />
                      {role.member_count}
                    </span>
                  </Th>
                ))}
              </tr>
            </thead>
            <tbody>
              {byModule(matrix.permissions).map(([moduleKey, permissions]) => (
                // The key belongs on the fragment, not the first row inside it:
                // each module contributes several sibling <tr>s and React keys
                // the outermost element of the iteration.
                <Fragment key={moduleKey}>
                  <tr>
                    <Td
                      colSpan={matrix.roles.length + 1}
                      className="bg-[#0d2029] text-faint text-[10px] uppercase tracking-[0.06em]"
                    >
                      {moduleKey}
                    </Td>
                  </tr>
                  {permissions.map((permission) => (
                    <tr key={permission.permission_key}>
                      <Td>
                        <span className="flex items-center gap-2">
                          <code className="text-xs text-text">{permission.permission_key}</code>
                          <span
                            className={`px-1.5 py-0.5 rounded border text-[10px] ${
                              RISK_STYLES[permission.risk_level] ?? RISK_STYLES.low
                            }`}
                          >
                            {permission.risk_level}
                          </span>
                        </span>
                      </Td>
                      {matrix.roles.map((role) => {
                        const checked = draft[role.id]?.has(permission.permission_key) ?? false;
                        const over =
                          checked &&
                          exceedsCeiling(permission.risk_level, role.risk_ceiling);
                        return (
                          <Td key={role.id} className="text-center">
                            <label className="inline-flex items-center justify-center">
                              <span className="sr-only">
                                {permission.permission_key} for {role.name}
                              </span>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggle(role.id, permission.permission_key)}
                                className={`accent-teal ${over ? "outline outline-1 outline-amber" : ""}`}
                              />
                            </label>
                          </Td>
                        );
                      })}
                    </tr>
                  ))}
                </Fragment>
              ))}
            </tbody>
          </Table>
        </div>

        <CeilingNotice matrix={matrix} draft={draft} />

        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" onClick={() => void save()} disabled={saving || changed.length === 0}>
            {saving
              ? "Saving…"
              : changed.length === 0
                ? "No changes"
                : `Save ${changed.length} ${changed.length === 1 ? "role" : "roles"}`}
          </Button>
          {changed.length > 0 ? (
            <span className="text-muted text-xs">
              Changing:{" "}
              <strong className="text-text">
                {changed.map((role) => role.name).join(", ")}
              </strong>
              {" · "}
              {changed.reduce((total, role) => total + role.member_count, 0)} people affected
            </span>
          ) : null}
        </div>
      </Panel>
    </div>
  );
}

/**
 * Grants sitting above their role's declared ceiling.
 *
 * `business_roles.risk_ceiling` has existed since the roles table and nothing
 * has ever enforced it. Surfacing it is honest — the intent was recorded by
 * someone — while refusing the grant would make a value nobody has honoured
 * suddenly load-bearing.
 */
function CeilingNotice({
  matrix,
  draft
}: {
  matrix: RoleMatrix;
  draft: Record<string, Set<string>>;
}) {
  const risks = new Map(matrix.permissions.map((p) => [p.permission_key, p.risk_level]));
  const over = matrix.roles.flatMap((role) =>
    [...(draft[role.id] ?? [])]
      .filter((key) => exceedsCeiling(risks.get(key) ?? "low", role.risk_ceiling))
      .map((key) => ({ role: role.name, ceiling: role.risk_ceiling, key }))
  );

  if (over.length === 0) return null;

  return (
    <div className="flex items-start gap-2 rounded border border-amber/30 bg-amber/5 p-3">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
      <div className="text-xs leading-normal">
        <p className="m-0 text-text">
          {over.length} {over.length === 1 ? "grant sits" : "grants sit"} above the role&apos;s
          risk ceiling.
        </p>
        <ul className="m-0 mt-1 grid list-none gap-0.5 p-0 text-muted">
          {over.slice(0, 6).map((item) => (
            <li key={`${item.role}-${item.key}`}>
              <strong className="text-text">{item.role}</strong> is capped at {item.ceiling},
              but <code>{item.key}</code> is higher
            </li>
          ))}
        </ul>
        <p className="m-0 mt-1 text-faint">
          Nothing enforces the ceiling — it is a note about intent, not a rule. Saving works
          either way.
        </p>
      </div>
    </div>
  );
}
