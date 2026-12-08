"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { AlertTriangle, Clock, Loader2, UserPlus } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Field, Input, Select } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { useApiClient } from "@/components/ApiClientProvider";
import {
  getRoleMatrix,
  inviteMember,
  listMembers,
  setMemberRole,
  setMemberStatus,
  type BusinessMember,
  type BusinessRole
} from "@/lib/roles";

function messageFor(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

const STATUS_STYLES: Record<string, string> = {
  active: "border-green/30 bg-green/10 text-green",
  invited: "border-amber/30 bg-amber/10 text-amber",
  suspended: "border-amber/30 bg-amber/10 text-amber",
  removed: "border-line bg-transparent text-faint"
};

/**
 * Who belongs to this business, and what role each of them holds.
 *
 * The companion to the permissions matrix: that decides what a role may do,
 * this decides who has one. Removed and suspended people stay listed rather
 * than disappearing, because "why can this person still not sign in" is the
 * question someone actually arrives with, and a filtered list cannot answer it.
 */
export function Members({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const [members, setMembers] = useState<BusinessMember[] | null>(null);
  const [roles, setRoles] = useState<BusinessRole[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [inviting, setInviting] = useState(false);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [roleId, setRoleId] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [people, matrix] = await Promise.all([
        listMembers(client, businessId),
        getRoleMatrix(client, businessId)
      ]);
      setMembers(people);
      setRoles(matrix.roles);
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

  async function act(work: () => Promise<unknown>, success: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await work();
      setNotice(success);
      await load();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusy(false);
    }
  }

  async function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!email.trim() || !roleId) return;
    await act(
      () => inviteMember(client, businessId, { email, display_name: name, role_id: roleId }),
      `Invited ${email.trim().toLowerCase()}.`
    );
    setEmail("");
    setName("");
    setInviting(false);
  }

  if (loading) {
    return (
      <Panel>
        <p className="m-0 flex items-center gap-2 text-muted text-sm">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          Loading people…
        </p>
      </Panel>
    );
  }

  return (
    <div className="grid gap-4">
      <Panel className="grid gap-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="m-0 text-sm">People in this business</h3>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              A role decides what someone may do. What each role may do is set on the
              Permissions screen.
            </p>
          </div>
          {!inviting ? (
            <Button type="button" onClick={() => setInviting(true)}>
              Invite someone
            </Button>
          ) : null}
        </div>

        {error ? (
          <div className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
            <p className="m-0 text-xs leading-normal text-text">{error}</p>
          </div>
        ) : null}
        {notice ? <p className="m-0 text-xs text-green">{notice}</p> : null}

        {inviting ? (
          <form className="grid gap-3 rounded border border-teal/[0.16] bg-[#0d2029] p-3" onSubmit={invite}>
            <div className="grid gap-3 sm:grid-cols-3">
              <Field htmlFor="invite-email" label="Email" required>
                <Input
                  id="invite-email"
                  type="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="someone@example.com"
                  autoFocus
                  required
                />
              </Field>
              <Field htmlFor="invite-name" label="Name">
                <Input
                  id="invite-name"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  placeholder="Optional"
                />
              </Field>
              <Field htmlFor="invite-role" label="Role" required>
                <Select
                  id="invite-role"
                  value={roleId}
                  onChange={(event) => setRoleId(event.target.value)}
                  required
                >
                  {/* Deliberately unselected. The roles arrive with Owner first,
                      so any default would be a default of full control — and an
                      invitation sent one click too fast is not easily undone. */}
                  <option value="">Choose a role…</option>
                  {roles.map((role) => (
                    <option key={role.id} value={role.id}>
                      {role.name}
                    </option>
                  ))}
                </Select>
              </Field>
            </div>
            <p className="m-0 flex items-start gap-1.5 text-faint text-[11px] leading-normal">
              <Clock className="mt-px h-3 w-3 shrink-0" aria-hidden />
              This does not create a login. Amoeba does not hold passwords — the invitation
              becomes an account the first time they sign in with a matching, verified
              address.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" disabled={busy || !email.trim() || !roleId}>
                {busy ? "Inviting…" : "Send invitation"}
              </Button>
              <Button
                variant="ghost"
                type="button"
                onClick={() => {
                  setInviting(false);
                  setEmail("");
                  setName("");
                }}
              >
                Cancel
              </Button>
            </div>
          </form>
        ) : null}

        <div className="overflow-x-auto">
          <Table>
            <thead>
              <tr>
                <Th scope="col">Person</Th>
                <Th scope="col">Role</Th>
                <Th scope="col">Status</Th>
                <Th scope="col" className="text-right">
                  Actions
                </Th>
              </tr>
            </thead>
            <tbody>
              {(members ?? []).map((member) => (
                <tr key={member.membership_id}>
                  <Td>
                    <span className="block text-text">{member.email ?? "(no email)"}</span>
                    <span className="block text-faint text-[11px]">
                      {member.display_name}
                      {!member.has_signed_in ? " · has never signed in" : ""}
                    </span>
                  </Td>
                  <Td>
                    <Select
                      aria-label={`Role for ${member.email ?? member.display_name}`}
                      value={member.role_id ?? ""}
                      disabled={busy || member.membership_status === "removed"}
                      onChange={(event) =>
                        void act(
                          () =>
                            setMemberRole(
                              client,
                              businessId,
                              member.membership_id,
                              event.target.value
                            ),
                          "Role updated."
                        )
                      }
                    >
                      {member.role_id ? null : <option value="">(no role)</option>}
                      {roles.map((role) => (
                        <option key={role.id} value={role.id}>
                          {role.name}
                        </option>
                      ))}
                    </Select>
                  </Td>
                  <Td>
                    <span
                      className={`px-2 py-0.5 rounded border text-[11px] ${
                        STATUS_STYLES[member.membership_status] ?? STATUS_STYLES.removed
                      }`}
                    >
                      {member.membership_status}
                    </span>
                  </Td>
                  <Td className="text-right">
                    <span className="inline-flex flex-wrap justify-end gap-1.5">
                      {member.membership_status === "active" ? (
                        <Button
                          variant="ghost"
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void act(
                              () =>
                                setMemberStatus(
                                  client,
                                  businessId,
                                  member.membership_id,
                                  "suspended"
                                ),
                              "Suspended."
                            )
                          }
                        >
                          Suspend
                        </Button>
                      ) : null}
                      {member.membership_status !== "active" ? (
                        <Button
                          variant="ghost"
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void act(
                              () =>
                                setMemberStatus(
                                  client,
                                  businessId,
                                  member.membership_id,
                                  "active"
                                ),
                              "Reinstated."
                            )
                          }
                        >
                          Reinstate
                        </Button>
                      ) : null}
                      {member.membership_status !== "removed" ? (
                        <Button
                          variant="danger"
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            if (
                              !confirm(
                                `Remove ${member.email ?? member.display_name} from this business? ` +
                                  "Their history stays, but they lose access immediately."
                              )
                            ) {
                              return;
                            }
                            void act(
                              () =>
                                setMemberStatus(
                                  client,
                                  businessId,
                                  member.membership_id,
                                  "removed"
                                ),
                              "Removed."
                            );
                          }}
                        >
                          Remove
                        </Button>
                      ) : null}
                    </span>
                  </Td>
                </tr>
              ))}
              {(members ?? []).length === 0 ? (
                <tr>
                  <Td colSpan={4} className="text-center text-muted">
                    Nobody is attached to this business yet.
                  </Td>
                </tr>
              ) : null}
            </tbody>
          </Table>
        </div>

        <p className="m-0 flex items-start gap-1.5 text-faint text-[11px] leading-normal">
          <UserPlus className="mt-px h-3 w-3 shrink-0" aria-hidden />
          Amoeba will not let you remove or demote the last person who can manage
          permissions — that would leave the business administrable only from a command
          line.
        </p>
      </Panel>
    </div>
  );
}
