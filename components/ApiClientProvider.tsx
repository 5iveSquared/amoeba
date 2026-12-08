"use client";

import { createContext, useContext, type ReactNode } from "react";
import type { ApiMutationOptions, ApiResponse } from "@/lib/api";

export type AmoebaApiClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  post<T>(path: string, body: unknown, options?: ApiMutationOptions): Promise<ApiResponse<T>>;
  put<T>(path: string, body: unknown, options?: ApiMutationOptions): Promise<ApiResponse<T>>;
  patch<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
  delete<T = void>(path: string): Promise<ApiResponse<T>>;
  upload<T>(path: string, formData: FormData): Promise<ApiResponse<T>>;
  downloadBlob(path: string): Promise<{ blob: Blob; filename: string; contentType: string }>;
};

const ApiClientContext = createContext<AmoebaApiClient | null>(null);

export function ApiClientProvider({ children, client }: { children: ReactNode; client: AmoebaApiClient }) {
  return <ApiClientContext.Provider value={client}>{children}</ApiClientContext.Provider>;
}

export function useApiClient(override?: AmoebaApiClient) {
  const client = useContext(ApiClientContext);
  if (override) return override;
  if (!client) throw new Error("useApiClient must be used inside ApiClientProvider.");
  return client;
}
