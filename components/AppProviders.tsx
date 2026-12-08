"use client";

import { useEffect, useState, type ReactNode } from "react";
import { AuthGate } from "@/components/AuthGate";
import { ApiClientProvider } from "@/components/ApiClientProvider";
import { SessionProvider } from "@/components/SessionProvider";
import { createSupabaseApiClient, getAmoebaApiUrl } from "@/lib/api";
import { getSupabaseBrowserClient } from "@/lib/supabase";

export function AppProviders({ children }: { children: ReactNode }) {
  const [services, setServices] = useState<{
    supabase: ReturnType<typeof getSupabaseBrowserClient>;
    apiClient: ReturnType<typeof createSupabaseApiClient>;
  } | null>(null);

  useEffect(() => {
    const supabase = getSupabaseBrowserClient();
    setServices({
      supabase,
      apiClient: createSupabaseApiClient({ apiUrl: getAmoebaApiUrl(), supabase })
    });
  }, []);

  if (!services) {
    return <main aria-live="polite">Preparing your secure Amoeba workspace…</main>;
  }

  return (
    <SessionProvider client={services.supabase}>
      <AuthGate apiClient={services.apiClient}>
        <ApiClientProvider client={services.apiClient}>{children}</ApiClientProvider>
      </AuthGate>
    </SessionProvider>
  );
}
