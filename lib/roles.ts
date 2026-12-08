import type { AccountingClient } from "@/lib/accounting";

/** A role in a business, with what it may currently do. */
export type BusinessRole = {
  id: string;
  role_key: string;
  name: string;
  description?: string | null;
  is_system: boolean;
  /** `low` | `medium` | `high`. Stored since roles existed; never enforced. */
  risk_ceiling: string;
  /** Permission keys currently granted. */
  granted: string[];
  /** Active memberships holding this role — the blast radius of a change. */
  member_count: number;
};

export type PermissionDefinition = {
  id: string;
  permission_key: string;
  module_key: string;
  description?: string | null;
  risk_level: string;
};

export type RoleMatrix = {
  roles: BusinessRole[];
  permissions: PermissionDefinition[];
};

export type RolePermissionChange = {
  role_id: string;
  granted: string[];
  revoked: string[];
  unchanged: string[];
};

const RISK_ORDER: Record<string, number> = { low: 0, medium: 1, high: 2 };

/**
 * Whether a grant sits above the role's declared ceiling.
 *
 * Mirrors the server's own comparison. Nothing enforces the ceiling — it has
 * been decorative since roles existed — so this surfaces the mismatch and lets
 * a person decide, rather than blocking a grant on a rule the system has never
 * actually applied.
 */
export function exceedsCeiling(permissionRisk: string, roleCeiling: string): boolean {
  return (RISK_ORDER[permissionRisk] ?? 0) > (RISK_ORDER[roleCeiling] ?? 0);
}

export function getRoleMatrix(
  client: AccountingClient,
  businessId: string
): Promise<RoleMatrix> {
  return client
    .get<RoleMatrix>(`/v1/businesses/${encodeURIComponent(businessId)}/roles`)
    .then((response) => response.data);
}

/**
 * Replace a role's permissions with exactly `permissionKeys`.
 *
 * The server treats this as the complete set: anything granted and absent here
 * is revoked. Send the whole list, never a delta.
 */
export function setRolePermissions(
  client: AccountingClient,
  businessId: string,
  roleId: string,
  permissionKeys: string[]
): Promise<RolePermissionChange> {
  return client
    .put<RolePermissionChange>(
      `/v1/businesses/${encodeURIComponent(businessId)}/roles/${encodeURIComponent(roleId)}/permissions`,
      { permission_keys: permissionKeys }
    )
    .then((response) => response.data);
}

// ── Members ───────────────────────────────────────────────────────────────────

export type BusinessMember = {
  membership_id: string;
  membership_status: "invited" | "active" | "suspended" | "removed";
  joined_at?: string | null;
  profile_id: string;
  display_name: string;
  email?: string | null;
  profile_status: string;
  /** Whether a Supabase identity has ever been bound to this profile. */
  has_signed_in: boolean;
  role_id?: string | null;
  role_name?: string | null;
  role_key?: string | null;
};

export function listMembers(
  client: AccountingClient,
  businessId: string
): Promise<BusinessMember[]> {
  return client
    .get<BusinessMember[]>(`/v1/businesses/${encodeURIComponent(businessId)}/members`)
    .then((response) => response.data);
}

/**
 * Invite someone by email, with the role they will hold.
 *
 * Creates nothing anyone can sign in with. Amoeba does not own login
 * credentials — the invitation becomes an account the first time a Supabase
 * identity with a matching *verified* address signs in.
 */
export function inviteMember(
  client: AccountingClient,
  businessId: string,
  input: { email: string; display_name?: string; role_id: string }
): Promise<Record<string, string>> {
  return client
    .post<Record<string, string>>(
      `/v1/businesses/${encodeURIComponent(businessId)}/members`,
      { email: input.email, display_name: input.display_name ?? "", role_id: input.role_id }
    )
    .then((response) => response.data);
}

export function setMemberRole(
  client: AccountingClient,
  businessId: string,
  membershipId: string,
  roleId: string
): Promise<Record<string, string>> {
  return client
    .put<Record<string, string>>(
      `/v1/businesses/${encodeURIComponent(businessId)}/members/${encodeURIComponent(membershipId)}/role`,
      { role_id: roleId }
    )
    .then((response) => response.data);
}

export function setMemberStatus(
  client: AccountingClient,
  businessId: string,
  membershipId: string,
  status: "active" | "suspended" | "removed"
): Promise<Record<string, string>> {
  return client
    .put<Record<string, string>>(
      `/v1/businesses/${encodeURIComponent(businessId)}/members/${encodeURIComponent(membershipId)}/status`,
      { status }
    )
    .then((response) => response.data);
}
