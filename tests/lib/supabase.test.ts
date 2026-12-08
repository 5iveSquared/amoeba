import { describe, expect, it, vi } from "vitest";
import { getSupabaseBrowserClient } from "@/lib/supabase";

describe("getSupabaseBrowserClient", () => {
  it("rejects a missing public Supabase URL", () => {
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL", "");
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY", "public-key");

    expect(() => getSupabaseBrowserClient()).toThrow("NEXT_PUBLIC_SUPABASE_URL must be configured.");
  });
});
