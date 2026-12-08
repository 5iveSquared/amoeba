import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiClientProvider, type AmoebaApiClient } from "@/components/ApiClientProvider";
import { SchedulerSetup } from "@/components/connectors/SchedulerSetup";

function client(configured: boolean, overrides: Partial<AmoebaApiClient> = {}): AmoebaApiClient {
  return {
    get: vi.fn().mockResolvedValue({
      data: { configured, scan_path: "/v1/connectors/gmail/scan-all" }
    }),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as AmoebaApiClient;
}

function renderSetup(configured: boolean, api?: AmoebaApiClient) {
  const resolved = api ?? client(configured);
  render(
    <ApiClientProvider client={resolved}>
      <SchedulerSetup apiBaseUrl="https://amoeba-api.example.com" />
    </ApiClientProvider>
  );
  return resolved;
}

describe("SchedulerSetup", () => {
  it("says plainly when scheduled sync is not configured", async () => {
    renderSetup(false);
    expect(await screen.findByText(/only fills when someone syncs it by hand/i)).toBeInTheDocument();
  });

  it("explains that the endpoints refuse rather than accepting an empty secret", async () => {
    renderSetup(false);
    expect(await screen.findByText(/refuse to run without one/i)).toBeInTheDocument();
  });

  it("confirms when a token is already set", async () => {
    renderSetup(true);
    expect(await screen.findByText(/A scheduler token is set/i)).toBeInTheDocument();
  });

  it("never sends the generated token to the server", async () => {
    // The whole reason it is minted in the browser: a server-side token would
    // travel through a response body and possibly a log on its way to someone
    // who is only going to paste it into their own environment.
    const api = renderSetup(false);
    fireEvent.click(await screen.findByRole("button", { name: /generate a token/i }));

    await screen.findByText(/never sent to the server/i);
    expect(api.post).not.toHaveBeenCalled();
    expect(api.put).not.toHaveBeenCalled();
    expect(api.upload).not.toHaveBeenCalled();
  });

  it("gives both halves of the setup: the variable and the schedule command", async () => {
    renderSetup(false);
    fireEvent.click(await screen.findByRole("button", { name: /generate a token/i }));

    const envLine = await screen.findByText(/^AMOEBA_GOOGLE_SCHEDULER_TOKEN=/m);
    expect(envLine).toBeInTheDocument();
    expect(screen.getByText(/curl -fsS -X POST/)).toBeInTheDocument();
    // The endpoint must be a complete URL, not a path the operator has to
    // assemble from a base they need to go and find.
    expect(screen.getByText(/https:\/\/amoeba-api\.example\.com\/v1\/connectors\/gmail\/scan-all/)).toBeInTheDocument();
  });

  it("generates a token long enough for production to accept", async () => {
    renderSetup(false);
    fireEvent.click(await screen.findByRole("button", { name: /generate a token/i }));

    const envLine = await screen.findByText(/^AMOEBA_GOOGLE_SCHEDULER_TOKEN=/m);
    const token = envLine.textContent!.split("=")[1];
    // Production refuses to boot below 32 characters.
    expect(token.length).toBeGreaterThanOrEqual(32);
    expect(token).toMatch(/^[A-Za-z0-9_-]+$/);
  });

  it("generates a different token each time", async () => {
    async function mint(): Promise<string> {
      const { unmount, findByRole, findByText } = render(
        <ApiClientProvider client={client(false)}>
          <SchedulerSetup apiBaseUrl="https://amoeba-api.example.com" />
        </ApiClientProvider>
      );
      fireEvent.click(await findByRole("button", { name: /generate a token/i }));
      const line = await findByText(/^AMOEBA_GOOGLE_SCHEDULER_TOKEN=/m);
      const token = line.textContent!.split("=")[1];
      unmount();
      return token;
    }

    const [first, second] = [await mint(), await mint()];

    expect(first).not.toBe(second);
    expect(first.length).toBe(second.length);
  });

  it("warns that rotating cuts off any scheduler still using the old token", async () => {
    renderSetup(true);
    fireEvent.click(await screen.findByRole("button", { name: /generate a replacement token/i }));

    expect(await screen.findByText(/stops any scheduler still presenting the old one/i)).toBeInTheDocument();
  });

  it("does not push someone with a working token into rotating it", async () => {
    renderSetup(true);
    expect(await screen.findByText(/current one keeps working until you change it/i)).toBeInTheDocument();
  });
});
