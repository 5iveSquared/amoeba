import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiClientProvider, type AmoebaApiClient } from "@/components/ApiClientProvider";
import { Members } from "@/components/admin/Members";
import type { BusinessMember } from "@/lib/roles";

const BUSINESS = "11111111-2222-4333-8444-555555555555";

const ROLES = {
  roles: [
    { id: "role-owner", role_key: "owner", name: "Owner", is_system: true, risk_ceiling: "high", granted: [], member_count: 1 },
    { id: "role-member", role_key: "member", name: "Member", is_system: true, risk_ceiling: "medium", granted: [], member_count: 0 }
  ],
  permissions: []
};

function member(overrides: Partial<BusinessMember> = {}): BusinessMember {
  return {
    membership_id: "m-1",
    membership_status: "active",
    profile_id: "p-1",
    display_name: "Pat Owner",
    email: "pat@example.com",
    profile_status: "active",
    has_signed_in: true,
    role_id: "role-owner",
    role_name: "Owner",
    role_key: "owner",
    ...overrides
  };
}

function client(members: BusinessMember[], overrides: Partial<AmoebaApiClient> = {}): AmoebaApiClient {
  return {
    get: vi.fn().mockImplementation((path: string) =>
      Promise.resolve({ data: path.endsWith("/members") ? members : ROLES })
    ),
    post: vi.fn().mockResolvedValue({ data: {} }),
    put: vi.fn().mockResolvedValue({ data: {} }),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as AmoebaApiClient;
}

function renderMembers(members: BusinessMember[], api?: AmoebaApiClient) {
  const resolved = api ?? client(members);
  render(
    <ApiClientProvider client={resolved}>
      <Members businessId={BUSINESS} />
    </ApiClientProvider>
  );
  return resolved;
}

describe("Members", () => {
  it("lists people with their role and status", async () => {
    renderMembers([member()]);
    expect(await screen.findByText("pat@example.com")).toBeInTheDocument();
    expect(screen.getByText("active")).toBeInTheDocument();
  });

  it("keeps removed people visible rather than hiding them", async () => {
    // "Why can this person still not sign in" is the question someone arrives
    // with, and a filtered list cannot answer it.
    renderMembers([member(), member({ membership_id: "m-2", email: "gone@example.com", membership_status: "removed" })]);

    expect(await screen.findByText("gone@example.com")).toBeInTheDocument();
    expect(screen.getByText("removed")).toBeInTheDocument();
  });

  it("says when someone has never signed in", async () => {
    renderMembers([member({ has_signed_in: false, membership_status: "invited" })]);
    expect(await screen.findByText(/has never signed in/i)).toBeInTheDocument();
  });

  it("does not preselect a role when inviting", async () => {
    // Roles arrive with Owner first, so any default would be a default of full
    // control — and an invitation sent one click too fast is not easily undone.
    renderMembers([member()]);
    fireEvent.click(await screen.findByRole("button", { name: /invite someone/i }));

    const select = document.getElementById("invite-role") as HTMLSelectElement;
    expect(select.value).toBe("");
    expect(screen.getByRole("button", { name: /send invitation/i })).toBeDisabled();
  });

  it("will not send an invitation without a role", async () => {
    const api = renderMembers([member()]);
    fireEvent.click(await screen.findByRole("button", { name: /invite someone/i }));
    fireEvent.change(screen.getByLabelText(/email/i), {
      target: { value: "new@example.com" }
    });

    expect(screen.getByRole("button", { name: /send invitation/i })).toBeDisabled();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("sends the invitation once a role is chosen", async () => {
    const post = vi.fn().mockResolvedValue({ data: {} });
    const api = renderMembers([member()], client([member()], { post }));

    fireEvent.click(await screen.findByRole("button", { name: /invite someone/i }));
    fireEvent.change(screen.getByLabelText(/email/i), {
      target: { value: "new@example.com" }
    });
    fireEvent.change(document.getElementById("invite-role")!, { target: { value: "role-member" } });
    fireEvent.click(screen.getByRole("button", { name: /send invitation/i }));

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).toMatchObject({
      email: "new@example.com",
      role_id: "role-member"
    });
    expect(api).toBeTruthy();
  });

  it("says plainly that an invitation is not a login", async () => {
    renderMembers([member()]);
    fireEvent.click(await screen.findByRole("button", { name: /invite someone/i }));

    expect(screen.getByText(/does not create a login/i)).toBeInTheDocument();
    expect(screen.getByText(/verified address/i)).toBeInTheDocument();
  });

  it("changes a role through the API", async () => {
    const put = vi.fn().mockResolvedValue({ data: {} });
    renderMembers([member()], client([member()], { put }));

    fireEvent.change(await screen.findByLabelText(/role for pat@example.com/i), {
      target: { value: "role-member" }
    });

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][0]).toContain("/members/m-1/role");
    expect(put.mock.calls[0][1]).toEqual({ role_id: "role-member" });
  });

  it("surfaces the server's refusal when a change would lock everyone out", async () => {
    // The guard lives on the server; the screen's job is to repeat what it said
    // rather than flatten it into a generic failure.
    const put = vi.fn().mockRejectedValue({
      detail: "They are the last active member holding memberships.manage."
    });
    renderMembers([member()], client([member()], { put }));

    fireEvent.change(await screen.findByLabelText(/role for pat@example.com/i), {
      target: { value: "role-member" }
    });

    expect(
      await screen.findByText(/last active member holding memberships.manage/i)
    ).toBeInTheDocument();
  });

  it("confirms before removing someone", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    const put = vi.fn();
    renderMembers([member()], client([member()], { put }));

    fireEvent.click(await screen.findByRole("button", { name: /^remove$/i }));

    expect(confirmSpy).toHaveBeenCalledWith(expect.stringMatching(/lose access immediately/i));
    expect(put).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it("explains that the last administrator cannot be removed", async () => {
    renderMembers([member()]);
    expect(
      await screen.findByText(/will not let you remove or demote the last person/i)
    ).toBeInTheDocument();
  });
});
