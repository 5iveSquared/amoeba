"use client";

import { useCallback, useEffect, useState } from "react";

/** One sidebar entry's position: which group it sits in, and where. */
export type NavPlacement = { view: string; group: string };

/** How one person arranged their sidebar: the order, and which groups are shut. */
export type NavPreferences = { order: NavPlacement[]; collapsed: string[] };

// v3: the arrangement now lives on the account and travels between browsers.
// What stays here is a first-paint cache, so the sidebar can render arranged
// before the workspace payload arrives. The account is the source of truth;
// this copy is only ever a head start, and is replaced when the server answers.
//
// (v1 → v2 retired layouts that placed entries in the old "Finance" group,
// which no longer renders and would have hidden them.)
export const STORAGE_KEY = "amoeba.nav.order.v3";

/**
 * Read a saved arrangement, tolerating anything that is not one.
 *
 * localStorage is user-writable and survives deploys, so the stored value is
 * treated as untrusted input rather than as something this code wrote. A
 * malformed entry falls back to the default arrangement instead of throwing
 * during render and taking the whole sidebar down.
 */
export function normalisePreferences(value: unknown): NavPreferences | null {
  if (typeof value !== "object" || value === null) return null;
  const candidate = value as Partial<NavPreferences>;
  const order = Array.isArray(candidate.order)
    ? candidate.order.filter(
        (entry): entry is NavPlacement =>
          typeof entry === "object" &&
          entry !== null &&
          typeof (entry as NavPlacement).view === "string" &&
          typeof (entry as NavPlacement).group === "string"
      )
    : [];
  const collapsed = Array.isArray(candidate.collapsed)
    ? candidate.collapsed.filter((group): group is string => typeof group === "string")
    : [];
  return order.length > 0 || collapsed.length > 0 ? { order, collapsed } : null;
}

function readStored(): NavPreferences | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return raw ? normalisePreferences(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

/**
 * Merge a saved arrangement with the current nav definition.
 *
 * The saved order is a *preference*, not the source of truth. Views that have
 * since been removed are dropped, and views added by a later release appear in
 * their default group rather than vanishing — otherwise shipping a new screen
 * would hide it from everyone who had ever reordered their sidebar.
 */
export function applyOrder<T extends { view: string; group: string }>(
  items: T[],
  order: NavPlacement[] | null
): T[] {
  if (!order || order.length === 0) return items;

  const byView = new Map(items.map((item) => [item.view, item]));
  const arranged: T[] = [];
  const placed = new Set<string>();

  for (const entry of order) {
    const item = byView.get(entry.view);
    if (!item || placed.has(entry.view)) continue;
    arranged.push({ ...item, group: entry.group });
    placed.add(entry.view);
  }

  // Anything the saved order never mentioned — a newly shipped screen — keeps
  // its default placement and lands after the arranged entries.
  for (const item of items) {
    if (!placed.has(item.view)) arranged.push(item);
  }
  return arranged;
}

export function useNavOrder<T extends { view: string; group: string }>(
  defaults: T[],
  options: {
    /** The account's own arrangement, from the workspace payload. */
    preferences?: NavPreferences | null;
    /** Save it back to the account. Failure is tolerated, never surfaced. */
    onPersist?: (preferences: NavPreferences) => void | Promise<unknown>;
  } = {}
) {
  const { preferences: fromAccount, onPersist } = options;
  const [local, setLocal] = useState<NavPreferences | null>(null);
  // Until the cached value is read, render the default arrangement. Reading
  // localStorage during render would make the server and client markup
  // disagree and produce a hydration mismatch.
  const [hydrated, setHydrated] = useState(false);

  useEffect(() => {
    setLocal(readStored());
    setHydrated(true);
  }, []);

  // The account wins once it arrives: this browser's cache is only a head
  // start for the first paint, and may be a different browser's stale idea.
  useEffect(() => {
    if (!fromAccount) return;
    setLocal(fromAccount);
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(fromAccount));
    } catch {
      // The account still holds it; the cache is an optimisation.
    }
  }, [fromAccount]);

  const current: NavPreferences = local ?? { order: [], collapsed: [] };

  const persist = useCallback(
    (next: NavPreferences) => {
      setLocal(next);
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      } catch {
        // A full or disabled store must not lose the user their change for
        // this session, so the in-memory state stands either way.
      }
      // Saving to the account is best-effort: a sidebar that reordered on
      // screen must not throw because the network blinked.
      void Promise.resolve(onPersist?.(next)).catch(() => undefined);
    },
    [onPersist]
  );

  const persistOrder = useCallback(
    (order: NavPlacement[]) => persist({ order, collapsed: current.collapsed }),
    [current.collapsed, persist]
  );

  const items = hydrated ? applyOrder(defaults, current.order) : defaults;

  /** Move one entry to a position, optionally into a different group. */
  const move = useCallback(
    (view: string, toIndex: number, toGroup?: string) => {
      const current = items.map(({ view: v, group }) => ({ view: v, group }));
      const from = current.findIndex((entry) => entry.view === view);
      if (from === -1) return;
      const [moved] = current.splice(from, 1);
      const target = Math.max(0, Math.min(current.length, toIndex));
      current.splice(target, 0, { ...moved, group: toGroup ?? moved.group });
      persistOrder(current);
    },
    [items, persistOrder]
  );

  /**
   * Nudge an entry one slot, crossing into the neighbouring group when it
   * reaches an edge. This is the keyboard equivalent of dragging — without it
   * the feature would be mouse-only, which is not an acceptable way to ship a
   * primary navigation control.
   */
  const nudge = useCallback(
    (view: string, direction: -1 | 1) => {
      const current = items.map(({ view: v, group }) => ({ view: v, group }));
      const from = current.findIndex((entry) => entry.view === view);
      if (from === -1) return;
      const to = from + direction;
      if (to < 0 || to >= current.length) return;
      const neighbourGroup = current[to].group;
      const [moved] = current.splice(from, 1);
      current.splice(to, 0, { ...moved, group: neighbourGroup });
      persistOrder(current);
    },
    [items, persistOrder]
  );

  /** Shut or open one group. Collapsing is remembered like the order is. */
  const toggleGroup = useCallback(
    (group: string) => {
      const collapsed = current.collapsed.includes(group)
        ? current.collapsed.filter((entry) => entry !== group)
        : [...current.collapsed, group];
      persist({ order: current.order, collapsed });
    },
    [current.collapsed, current.order, persist]
  );

  const reset = useCallback(() => {
    const cleared: NavPreferences = { order: [], collapsed: [] };
    setLocal(null);
    try {
      window.localStorage.removeItem(STORAGE_KEY);
    } catch {
      // Nothing to recover from — the defaults are already restored above.
    }
    void Promise.resolve(onPersist?.(cleared)).catch(() => undefined);
  }, [onPersist]);

  return {
    items,
    move,
    nudge,
    reset,
    toggleGroup,
    collapsed: hydrated ? current.collapsed : [],
    isCustomised: local !== null
  };
}
