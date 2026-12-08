import { fireEvent, render, screen, within } from "@testing-library/react";
import { Bot, Home, Receipt, type LucideIcon } from "lucide-react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { STORAGE_KEY } from "@/lib/nav-order";
import SidebarNav from "@/components/SidebarNav";
import { applyOrder } from "@/lib/nav-order";

const GROUPS = ["Core", "Finance", "Operating"] as const;

const ITEMS: Array<{ view: string; label: string; group: string; icon: LucideIcon }> = [
  { view: "home", label: "Home", group: "Core", icon: Home },
  { view: "bills", label: "Bills", group: "Finance", icon: Receipt },
  { view: "review-queue", label: "Review Queue", group: "Finance", icon: Receipt },
  { view: "agents", label: "Agents", group: "Operating", icon: Bot }
];

function renderNav(overrides: Partial<React.ComponentProps<typeof SidebarNav>> = {}) {
  const onNavigate = vi.fn();
  render(
    <SidebarNav
      items={ITEMS}
      groups={GROUPS}
      activeView="home"
      onNavigate={onNavigate}
      {...overrides}
    />
  );
  return { onNavigate };
}

/** The label button, not the drag handle that shares the row. */
function navButton(label: string) {
  return screen.getByRole("button", { name: label });
}

function handleFor(label: string) {
  return screen.getByRole("button", { name: new RegExp(`^Reorder ${label}\\.`) });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  window.localStorage.clear();
});

describe("applyOrder", () => {
  it("returns the defaults when nothing has been saved", () => {
    expect(applyOrder(ITEMS, null).map((item) => item.view)).toEqual([
      "home",
      "bills",
      "review-queue",
      "agents"
    ]);
  });

  it("applies a saved arrangement, including a changed group", () => {
    const arranged = applyOrder(ITEMS, [
      { view: "agents", group: "Core" },
      { view: "home", group: "Core" },
      { view: "review-queue", group: "Finance" },
      { view: "bills", group: "Finance" }
    ]);
    expect(arranged.map((item) => item.view)).toEqual(["agents", "home", "review-queue", "bills"]);
    expect(arranged[0].group).toBe("Core");
  });

  it("keeps a newly shipped screen that the saved order predates", () => {
    // Otherwise releasing a new screen would hide it from every user who had
    // ever rearranged their sidebar.
    const arranged = applyOrder(ITEMS, [
      { view: "home", group: "Core" },
      { view: "bills", group: "Finance" }
    ]);
    expect(arranged.map((item) => item.view)).toContain("review-queue");
    expect(arranged.map((item) => item.view)).toContain("agents");
  });

  it("drops a saved entry whose screen no longer exists", () => {
    const arranged = applyOrder(ITEMS, [
      { view: "retired-screen", group: "Core" },
      { view: "home", group: "Core" }
    ]);
    expect(arranged.map((item) => item.view)).not.toContain("retired-screen");
  });
});

describe("SidebarNav", () => {
  it("renders every item under its group heading", () => {
    renderNav();
    expect(screen.getByText("Core")).toBeInTheDocument();
    expect(navButton("Home")).toBeInTheDocument();
    expect(navButton("Review Queue")).toBeInTheDocument();
  });

  it("navigates when an item is clicked", () => {
    const { onNavigate } = renderNav();
    fireEvent.click(navButton("Bills"));
    expect(onNavigate).toHaveBeenCalledWith("bills");
  });

  it("marks the active item for assistive technology", () => {
    renderNav({ activeView: "bills" });
    expect(navButton("Bills")).toHaveAttribute("aria-current", "page");
    expect(navButton("Home")).not.toHaveAttribute("aria-current");
  });

  it("gives every item a keyboard-reachable reorder control", () => {
    // A navigation you can only rearrange with a mouse is not one everybody
    // can rearrange.
    renderNav();
    for (const label of ["Home", "Bills", "Review Queue", "Agents"]) {
      expect(handleFor(label)).toBeInTheDocument();
    }
  });

  /** The cached arrangement this browser keeps for the first paint. */
  function storedOrder(): Array<{ view: string; group: string }> {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return raw ? (JSON.parse(raw).order ?? []) : [];
  }

  it("moves an item down with the arrow keys and remembers it", () => {
    renderNav();
    fireEvent.keyDown(handleFor("Bills"), { key: "ArrowDown" });

    const stored = storedOrder();
    expect(stored.map((entry: { view: string }) => entry.view)).toEqual([
      "home",
      "review-queue",
      "bills",
      "agents"
    ]);
  });

  it("moves an item up with the arrow keys", () => {
    renderNav();
    fireEvent.keyDown(handleFor("Review Queue"), { key: "ArrowUp" });

    const stored = storedOrder();
    expect(stored.map((entry: { view: string }) => entry.view)).toEqual([
      "home",
      "review-queue",
      "bills",
      "agents"
    ]);
  });

  it("carries an item into the neighbouring group when it crosses the edge", () => {
    renderNav();
    // "Home" is last in Core; moving it down puts it into Finance.
    fireEvent.keyDown(handleFor("Home"), { key: "ArrowDown" });

    const stored = storedOrder();
    const home = stored.find((entry) => entry.view === "home");
    expect(home?.group).toBe("Finance");
  });

  it("collapses a group and remembers it", () => {
    const onPreferencesChange = vi.fn();
    renderNav({ onPreferencesChange });

    const heading = screen.getByRole("button", { name: /^Finance/ });
    expect(heading).toHaveAttribute("aria-expanded", "true");
    expect(navButton("Bills")).toBeVisible();

    fireEvent.click(heading);

    expect(heading).toHaveAttribute("aria-expanded", "false");
    // `hidden` takes the entries out of the accessibility tree, not merely out
    // of sight: a collapsed group is not reachable by keyboard or screen reader.
    expect(screen.queryByRole("button", { name: "Bills" })).not.toBeInTheDocument();
    // Saved to the account, not only to this browser.
    expect(onPreferencesChange).toHaveBeenCalledWith(
      expect.objectContaining({ collapsed: ["Finance"] })
    );
  });

  it("keeps the group holding the current screen open", () => {
    renderNav({ activeView: "bills", preferences: { order: [], collapsed: ["Finance"] } });

    // Collapsed by preference, but it holds where you are: hiding it would
    // leave the active screen unreachable in the sidebar.
    expect(screen.getByRole("button", { name: /^Finance/ })).toHaveAttribute("aria-expanded", "true");
    expect(navButton("Bills")).toBeVisible();
  });

  it("takes the account's arrangement over this browser's cache", () => {
    window.localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ order: [{ view: "agents", group: "Core" }], collapsed: [] })
    );

    renderNav({
      preferences: { order: [{ view: "bills", group: "Core" }], collapsed: [] }
    });

    const core = within(screen.getByRole("navigation"));
    // The account put Bills first; the stale local cache said Agents.
    expect(core.getAllByRole("button", { name: /^(Home|Bills|Agents|Review Queue)$/ })[0]).toHaveTextContent("Bills");
  });

  it("refuses to move the first item above the list", () => {
    renderNav();
    fireEvent.keyDown(handleFor("Home"), { key: "ArrowUp" });
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it("announces a move so it is not a silent change", () => {
    renderNav();
    fireEvent.keyDown(handleFor("Bills"), { key: "ArrowDown" });
    expect(screen.getByText("Bills moved down.")).toBeInTheDocument();
  });

  it("offers a reset only once the order has been changed", () => {
    renderNav();
    expect(screen.queryByRole("button", { name: /Reset sidebar order/ })).not.toBeInTheDocument();

    fireEvent.keyDown(handleFor("Bills"), { key: "ArrowDown" });
    expect(screen.getByRole("button", { name: /Reset sidebar order/ })).toBeInTheDocument();
  });

  it("restores the default arrangement and forgets the saved one", () => {
    renderNav();
    fireEvent.keyDown(handleFor("Bills"), { key: "ArrowDown" });
    fireEvent.click(screen.getByRole("button", { name: /Reset sidebar order/ }));

    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(screen.queryByRole("button", { name: /Reset sidebar order/ })).not.toBeInTheDocument();
  });

  it("survives a corrupt saved arrangement rather than failing to render", () => {
    // localStorage is user-writable, so its contents are untrusted input.
    window.localStorage.setItem(STORAGE_KEY, "{ not json");
    renderNav();
    expect(navButton("Home")).toBeInTheDocument();
    expect(navButton("Agents")).toBeInTheDocument();
  });

  it("renders nested children under their parent", () => {
    renderNav({
      childrenFor: (view) =>
        view === "agents" ? [{ view: "agents/roster", label: "Roster", icon: Bot }] : null
    });
    expect(navButton("Roster")).toBeInTheDocument();
  });

  it("highlights a parent whose child is the active view", () => {
    renderNav({
      activeView: "agents/roster",
      childrenFor: (view) =>
        view === "agents" ? [{ view: "agents/roster", label: "Roster", icon: Bot }] : null
    });
    expect(navButton("Roster")).toHaveAttribute("aria-current", "page");
  });

  it("keeps a reordered item reachable in its new group", () => {
    const { onNavigate } = renderNav();
    fireEvent.keyDown(handleFor("Home"), { key: "ArrowDown" });

    const finance = screen.getByText("Finance").parentElement as HTMLElement;
    fireEvent.click(within(finance).getByRole("button", { name: "Home" }));
    expect(onNavigate).toHaveBeenCalledWith("home");
  });
});
