import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiClientProvider, type AmoebaApiClient } from "@/components/ApiClientProvider";
import { RolePermissions } from "@/components/admin/RolePermissions";
import { exceedsCeiling, type RoleMatrix } from "@/lib/roles";

const BUSINESS = "11111111-2222-4333-8444-555555555555";

function matrix(overrides: Partial<RoleMatrix> = {}): RoleMatrix {
  return {
    roles: [
      {
        id: "role-owner",
        role_key: "owner",
        name: "Owner",
        is_system: true,
        risk_ceiling: "high",
        granted: ["accounting.write"],
        member_count: 1
      },
      {
        id: "role-contractor",
        role_key: "contractor",
        name: "Contractor",
        is_system: true,
        risk_ceiling: "medium",
        granted: [],
        member_count: 3
      }
    ],
    permissions: [
      { id: "p1", permission_key: "accounting.write", module_key: "accounting", risk_level: "high" },
      { id: "p2", permission_key: "orders.write", module_key: "commerce", risk_level: "medium" }
    ],
    ...overrides
  };
}

function client(overrides: Partial<AmoebaApiClient> = {}): AmoebaApiClient {
  return {
    get: vi.fn().mockResolvedValue({ data: matrix() }),
    post: vi.fn(),
    put: vi.fn().mockResolvedValue({ data: { role_id: "role-owner", granted: [], revoked: [], unchanged: [] } }),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as AmoebaApiClient;
}

function renderMatrix(api?: AmoebaApiClient) {
  const resolved = api ?? client();
  render(
    <ApiClientProvider client={resolved}>
      <RolePermissions businessId={BUSINESS} />
    </ApiClientProvider>
  );
  return resolved;
}

describe("exceedsCeiling", () => {
  it.each([
    ["high", "medium", true],
    ["high", "high", false],
    ["medium", "medium", false],
    ["low", "high", false],
    ["medium", "low", true]
  ])("%s permission on a %s role -> %s", (risk, ceiling, expected) => {
    expect(exceedsCeiling(risk as string, ceiling as string)).toBe(expected);
  });
});

describe("RolePermissions", () => {
  it("shows every role and permission", async () => {
    renderMatrix();
    expect(await screen.findByText("Owner")).toBeInTheDocument();
    expect(screen.getByText("Contractor")).toBeInTheDocument();
    expect(screen.getByText("accounting.write")).toBeInTheDocument();
  });

  it("reflects what is currently granted", async () => {
    renderMatrix();
    const owner = await screen.findByRole("checkbox", { name: "accounting.write for Owner" });
    const contractor = screen.getByRole("checkbox", { name: "accounting.write for Contractor" });

    expect(owner).toBeChecked();
    expect(contractor).not.toBeChecked();
  });

  it("offers nothing to save until something changes", async () => {
    renderMatrix();
    expect(await screen.findByRole("button", { name: /no changes/i })).toBeDisabled();
  });

  it("names how many people a change reaches", async () => {
    // Revoking from a role nobody holds is harmless; revoking from the role
    // three people have is the same click with a very different consequence.
    renderMatrix();
    fireEvent.click(
      await screen.findByRole("checkbox", { name: "orders.write for Contractor" })
    );

    expect(await screen.findByText(/3 people affected/i)).toBeInTheDocument();
  });

  it("sends the role's complete set, not a delta", async () => {
    // The endpoint replaces the set. Sending only the change would silently
    // revoke everything else the role held.
    const put = vi.fn().mockResolvedValue({
      data: { role_id: "role-owner", granted: [], revoked: [], unchanged: [] }
    });
    renderMatrix(client({ put }));

    fireEvent.click(await screen.findByRole("checkbox", { name: "orders.write for Owner" }));
    fireEvent.click(screen.getByRole("button", { name: /save 1 role/i }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    const [path, body] = put.mock.calls[0];
    expect(path).toContain("/roles/role-owner/permissions");
    expect([...(body as { permission_keys: string[] }).permission_keys].sort()).toEqual([
      "accounting.write",
      "orders.write"
    ]);
  });

  it("only sends roles that actually changed", async () => {
    const put = vi.fn().mockResolvedValue({
      data: { role_id: "role-owner", granted: [], revoked: [], unchanged: [] }
    });
    renderMatrix(client({ put }));

    fireEvent.click(await screen.findByRole("checkbox", { name: "orders.write for Owner" }));
    fireEvent.click(screen.getByRole("button", { name: /save 1 role/i }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][0]).not.toContain("role-contractor");
  });

  it("warns when a grant sits above the role's ceiling, without blocking it", async () => {
    renderMatrix();
    // Contractor is capped at medium; accounting.write is high.
    fireEvent.click(
      await screen.findByRole("checkbox", { name: "accounting.write for Contractor" })
    );

    expect(await screen.findByText(/above the role's risk ceiling/i)).toBeInTheDocument();
    expect(screen.getByText(/Nothing enforces the ceiling/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /save 1 role/i })).toBeEnabled();
  });

  it("explains the bootstrap when the caller cannot manage permissions", async () => {
    // Managing permissions needs `memberships.manage`, which on an unprovisioned
    // business nobody holds — so the screen has to say how to break the circle.
    const get = vi.fn().mockRejectedValue({
      detail: "The active membership does not have the required permission."
    });
    renderMatrix(client({ get }));

    expect(await screen.findByText(/grant-role-permission/i)).toBeInTheDocument();
    // Named twice on purpose: once in the explanation, once in the command
    // to copy. Asserting "at least one" rather than "exactly one" so adding
    // a mention does not fail a test about the bootstrap being explained.
    expect(screen.getAllByText(/memberships\.manage/i).length).toBeGreaterThan(0);
  });
});
