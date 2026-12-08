import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { AppProviders } from "@/components/AppProviders";

describe("AppProviders server rendering", () => {
  it("does not construct the browser clients while Next.js prerenders", () => {
    vi.stubEnv("NEXT_PUBLIC_AMOEBA_API_URL", "");
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL", "");
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY", "");

    expect(() =>
      renderToStaticMarkup(
        <AppProviders>
          <p>Private workspace</p>
        </AppProviders>
      )
    ).not.toThrow();
  });
});
