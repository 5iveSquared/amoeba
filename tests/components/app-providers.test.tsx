import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useApiClient } from "@/components/ApiClientProvider";
import { AppProviders } from "@/components/AppProviders";

vi.mock("@/lib/supabase", () => ({
  getSupabaseBrowserClient: () => ({
    auth: {
      getSession: async () => ({
        data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
      }),
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
    }
  })
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    createSupabaseApiClient: () => ({ get: async () => ({ data: { id: "profile-1" } }) })
  };
});

vi.stubEnv("NEXT_PUBLIC_AMOEBA_API_URL", "https://api.example.test");

describe("AppProviders", () => {
  it("uses the browser Supabase session and FastAPI admission check before rendering the app", async () => {
    render(
      <AppProviders>
        <ApiClientProbe />
      </AppProviders>
    );

    expect(await screen.findByText("Private workspace API ready")).toBeInTheDocument();
  });
});

function ApiClientProbe() {
  const apiClient = useApiClient();
  return <p>{typeof apiClient.get === "function" ? "Private workspace API ready" : "API unavailable"}</p>;
}
