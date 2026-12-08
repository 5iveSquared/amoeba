"use client";

import { useState } from "react";
import { ChevronRight, GripVertical, RotateCcw, type LucideIcon } from "lucide-react";

import { useNavOrder, type NavPreferences } from "@/lib/nav-order";

export type NavItem<V extends string> = {
  view: V;
  label: string;
  group: string;
  icon: LucideIcon;
};

export type SidebarNavProps<V extends string> = {
  items: NavItem<V>[];
  /** Group headings, in the order they should appear. */
  groups: readonly string[];
  activeView: string;
  onNavigate: (view: V) => void;
  /** Optional nested links, keyed by the parent view. */
  childrenFor?: (view: V) => Array<{ view: string; label: string; icon: LucideIcon }> | null;
  /** This account's saved arrangement, from the workspace payload. */
  preferences?: NavPreferences | null;
  /** Save the arrangement back to the account. */
  onPreferencesChange?: (preferences: NavPreferences) => void | Promise<unknown>;
};

/**
 * The sidebar, with entries the user can rearrange.
 *
 * Reordering is stored per browser rather than per account: it is a personal
 * workspace preference, not business data, and putting it behind an API would
 * mean a round trip before the sidebar could render.
 *
 * Dragging is the obvious interaction, but it is not the only one — every
 * entry can also be moved with the keyboard, because navigation that can only
 * be arranged with a mouse is not navigation everyone can arrange.
 */
export function SidebarNav<V extends string>({
  items,
  groups,
  activeView,
  onNavigate,
  childrenFor,
  preferences,
  onPreferencesChange
}: SidebarNavProps<V>) {
  const { items: arranged, move, nudge, reset, toggleGroup, collapsed, isCustomised } = useNavOrder(
    items,
    { preferences, onPersist: onPreferencesChange }
  );
  const [draggingView, setDraggingView] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  // Announced politely so a screen-reader user hears the outcome of a move
  // they just made with the keyboard.
  const [announcement, setAnnouncement] = useState("");

  function handleDrop(targetView: string, targetGroup: string) {
    if (!draggingView || draggingView === targetView) return;
    const targetIndex = arranged.findIndex((item) => item.view === targetView);
    move(draggingView, targetIndex, targetGroup);
    setDraggingView(null);
    setDropTarget(null);
  }

  function handleKeyMove(view: string, label: string, direction: -1 | 1) {
    nudge(view, direction);
    setAnnouncement(`${label} moved ${direction === -1 ? "up" : "down"}.`);
  }

  return (
    <nav aria-label="Primary">
      <p className="sr-only" aria-live="polite">
        {announcement}
      </p>
      {groups.map((group) => {
        const groupItems = arranged.filter((item) => item.group === group);
        const holdsActive = groupItems.some(
          (item) =>
            activeView === item.view ||
            (childrenFor?.(item.view) ?? []).some((child) => activeView === child.view)
        );
        const isShut = collapsed.includes(group) && !holdsActive;
        return (
          <div
            key={group}
            onDragOver={(event) => event.preventDefault()}
            onDrop={() => {
              // Dropping on the group's empty space appends to that group, so a
              // group emptied by dragging everything out can be refilled.
              if (draggingView) {
                move(draggingView, arranged.length, group);
                setDraggingView(null);
                setDropTarget(null);
              }
            }}
          >
            <button
              type="button"
              // A group holding the active screen stays open however it was
              // left: navigating somewhere you cannot see would be worse than
              // overriding the preference for one render.
              aria-expanded={!isShut}
              aria-controls={`nav-group-${group}`}
              onClick={() => toggleGroup(group)}
              className="flex items-center gap-1 w-full mt-[18px] mb-2 text-faint text-[11px] uppercase bg-transparent border-0 p-0 text-left hover:text-teal focus-visible:outline focus-visible:outline-1 focus-visible:outline-teal"
            >
              <ChevronRight
                size={12}
                aria-hidden
                className={`transition-transform ${isShut ? "" : "rotate-90"}`}
              />
              {group}
              {isShut ? <span className="text-[#4d6669]">({groupItems.length})</span> : null}
            </button>
            <div id={`nav-group-${group}`} hidden={isShut}>
            {groupItems.map((item) => {
              const Icon = item.icon;
              const isActive = activeView === item.view;
              const nested = childrenFor?.(item.view) ?? null;
              const hasActiveChild = Boolean(
                nested?.some((child) => activeView === child.view)
              );
              const highlighted = isActive || hasActiveChild;
              return (
                <div
                  key={item.view}
                  onDragOver={(event) => {
                    event.preventDefault();
                    setDropTarget(item.view);
                  }}
                  onDragLeave={() => setDropTarget((current) => (current === item.view ? null : current))}
                  onDrop={(event) => {
                    event.stopPropagation();
                    handleDrop(item.view, item.group);
                  }}
                  className={
                    dropTarget === item.view && draggingView !== item.view
                      ? "rounded outline outline-1 outline-teal/60"
                      : undefined
                  }
                >
                  <div
                    className={`group flex items-center gap-1 w-full my-[3px] rounded border ${
                      highlighted
                        ? "border-teal/[0.22] bg-teal/[0.08]"
                        : "border-transparent hover:border-teal/[0.22] hover:bg-teal/[0.08]"
                    } ${draggingView === item.view ? "opacity-40" : ""}`}
                  >
                    <button
                      type="button"
                      draggable
                      onDragStart={() => setDraggingView(item.view)}
                      onDragEnd={() => {
                        setDraggingView(null);
                        setDropTarget(null);
                      }}
                      onKeyDown={(event) => {
                        if (event.key === "ArrowUp") {
                          event.preventDefault();
                          handleKeyMove(item.view, item.label, -1);
                        }
                        if (event.key === "ArrowDown") {
                          event.preventDefault();
                          handleKeyMove(item.view, item.label, 1);
                        }
                      }}
                      // The handle is always in the tab order and always has a
                      // name; it only *looks* quiet until hover or focus.
                      className="grid place-items-center shrink-0 w-5 h-[38px] ml-1 rounded cursor-grab text-[#4d6669] opacity-0 group-hover:opacity-100 focus-visible:opacity-100 hover:text-teal focus-visible:outline focus-visible:outline-1 focus-visible:outline-teal active:cursor-grabbing"
                      aria-label={`Reorder ${item.label}. Use arrow up and arrow down to move it.`}
                    >
                      <GripVertical size={14} aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      className={`flex items-center gap-[10px] flex-1 min-w-0 h-[38px] pr-3 rounded text-left ${
                        highlighted ? "text-text" : "text-[#bfd0d1] hover:text-text"
                      }`}
                      onClick={() => onNavigate(item.view)}
                      aria-current={isActive ? "page" : undefined}
                    >
                      <Icon
                        size={18}
                        className={
                          highlighted
                            ? "text-teal drop-shadow-[0_0_10px_rgba(40,214,192,0.55)]"
                            : "text-[#8fb8bb]"
                        }
                      />
                      <span className="truncate">{item.label}</span>
                    </button>
                  </div>
                  {nested ? (
                    <div className="grid gap-0.5 ml-3 pl-4 border-l border-teal/[0.14]">
                      {nested.map((child) => {
                        const ChildIcon = child.icon;
                        return (
                          <button
                            type="button"
                            key={child.view}
                            className={`flex items-center gap-2 w-full h-8 px-2 rounded text-left text-xs border ${
                              activeView === child.view
                                ? "border-teal/[0.2] bg-teal/[0.07] text-text"
                                : "border-transparent text-[#8fb8bb] hover:border-teal/[0.16] hover:bg-white/[0.03]"
                            }`}
                            onClick={() => onNavigate(child.view as V)}
                            aria-current={activeView === child.view ? "page" : undefined}
                          >
                            <ChildIcon size={14} aria-hidden="true" />
                            {child.label}
                          </button>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              );
            })}
            </div>
          </div>
        );
      })}
      {isCustomised ? (
        <button
          type="button"
          onClick={() => {
            reset();
            setAnnouncement("Sidebar order reset to default.");
          }}
          className="flex items-center gap-2 mt-3 px-2 h-8 rounded text-[11px] text-[#8fb8bb] border border-transparent hover:border-teal/20 hover:bg-white/[0.035] hover:text-text"
        >
          <RotateCcw size={13} aria-hidden="true" />
          Reset sidebar order
        </button>
      ) : null}
    </nav>
  );
}

export default SidebarNav;
