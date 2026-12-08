import { describe, expect, it } from "vitest";
import nextConfig from "@/next.config";

describe("frontend release configuration", () => {
  it("builds standalone output with baseline browser security headers", async () => {
    expect(nextConfig.output).toBe("standalone");
    expect(nextConfig.headers).toBeTypeOf("function");

    const rules = await nextConfig.headers!();
    const globalRule = rules.find((rule) => rule.source === "/(.*)");
    expect(globalRule?.headers).toEqual(
      expect.arrayContaining([
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        { key: "X-Frame-Options", value: "DENY" }
      ])
    );
  });
});
