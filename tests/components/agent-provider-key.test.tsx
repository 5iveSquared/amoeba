import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentProviderKey } from "@/components/agents/AgentProviderKey";
import type { SetupClient } from "@/lib/setup";

// The old Agents → API Keys screen rendered a made-up "sk-ant-••••••••3f8a"
// and a form that saved nothing. What replaced it only reads /v1/setup.

function client(get: SetupClient["get"]): SetupClient {
  return { get, put: vi.fn(), delete: vi.fn() } as unknown as SetupClient;
}

function anthropic(row: Record<string, unknown>) {
  return vi.fn(async () => ({
    data: [{ key: "anthropic_api_key", label: "Anthropic API key", secret: true, ...row }]
  })) as unknown as SetupClient["get"];
}

describe("AgentProviderKey", () => {
  it("reports a configured key by where it comes from, never by a value or prefix", async () => {
    const get = anthropic({ source: "environment", configured: true, hint: "sk-ant-LEAKED-VALUE" });
    render(<AgentProviderKey client={client(get)} onOpenSetup={vi.fn()} />);

    expect(await screen.findByText("Set in environment")).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith("/v1/setup");
    expect(document.body.textContent).not.toMatch(/sk-ant|LEAKED|••/);
  });

  it("says when the key is missing", async () => {
    render(<AgentProviderKey client={client(anthropic({ source: "unset", configured: false }))} onOpenSetup={vi.fn()} />);

    expect(await screen.findByText(/Not set — agents will not run/)).toBeInTheDocument();
  });

  it("offers no way to enter or change a key here", async () => {
    const onOpenSetup = vi.fn();
    render(<AgentProviderKey client={client(anthropic({ source: "database", configured: true }))} onOpenSetup={onOpenSetup} />);

    expect(await screen.findByText("Set in app")).toBeInTheDocument();
    expect(document.querySelector("input, form, textarea")).toBeNull();
    expect(screen.queryByRole("button", { name: /add key|rotate|save/i })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Open Setup" }));
    expect(onOpenSetup).toHaveBeenCalledTimes(1);
  });

  it("does not claim a state it could not read", async () => {
    const forbidden = vi.fn(async () => {
      throw { status: 403, detail: "Forbidden" };
    }) as unknown as SetupClient["get"];
    render(<AgentProviderKey client={client(forbidden)} onOpenSetup={vi.fn()} />);

    expect(await screen.findByText(/Only an administrator can see/)).toBeInTheDocument();
    expect(screen.queryByText(/^Set in/)).toBeNull();
  });
});
