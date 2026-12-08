import { render } from "@testing-library/react";
import { vi } from "vitest";
import AmoebaApp from "@/components/AmoebaApp";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";

const navigationState = vi.hoisted(() => ({
  pathname: "/",
  push: vi.fn(),
  replace: vi.fn()
}));

vi.mock("next/navigation", () => ({
  usePathname: () => navigationState.pathname,
  useRouter: () => ({ push: navigationState.push, replace: navigationState.replace }),
  useSearchParams: () => new URLSearchParams(window.location.search)
}));

export const commerceNavigation = navigationState;

export function renderCommerceRoute(path: string, search: string, client: AmoebaApiClient) {
  navigationState.pathname = path;
  window.history.replaceState({}, "", `${path}${search ? `?${search}` : ""}`);
  return render(<AmoebaApp initialView={path.split("/").filter(Boolean)[0] ?? "home"} apiClient={client} />);
}

export function resetCommerceNavigation() {
  navigationState.pathname = "/";
  navigationState.push.mockReset();
  navigationState.replace.mockReset();
  navigationState.push.mockImplementation((url: string) => {
    window.history.pushState({}, "", url);
    navigationState.pathname = window.location.pathname;
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  navigationState.replace.mockImplementation((url: string) => {
    window.history.replaceState({}, "", url);
    navigationState.pathname = window.location.pathname;
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}
