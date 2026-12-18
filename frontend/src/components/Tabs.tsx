import { memo, useEffect, useRef, useState } from "react";

export type TabType =
  | "watchlist" | "to-watch" | "sports"
  | "upcoming"
  | "theatres"
  | "trending"
  | "on-air"
  | "search"
  | "library"
  | "following"
  | "rated";

interface TabsProps {
  tabsList: { id: TabType; label: string }[];
  activeTab: TabType;
  onChangeTab: (tab: TabType) => void;
  dropTargetTabs?: TabType[];
  isDraggingItem?: boolean;
  onDropOnTab?: (tab: TabType, event: React.DragEvent<HTMLButtonElement>) => void;
  badgeCounts?: Partial<Record<TabType, number>>;
}

export const Tabs = memo(function Tabs({
  tabsList,
  activeTab,
  onChangeTab,
  dropTargetTabs = [],
  isDraggingItem = false,
  onDropOnTab,
  badgeCounts,
}: TabsProps) {
  const activeTabRef = useRef<HTMLButtonElement | HTMLSpanElement | null>(null);
  const [dragOverTab, setDragOverTab] = useState<TabType | null>(null);

  useEffect(() => {
    if (!isDraggingItem) {
      setDragOverTab(null);
    }
  }, [isDraggingItem]);

  useEffect(() => {
    if (activeTabRef.current) {
      const prefersReducedMotion =
        typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;

      activeTabRef.current.scrollIntoView({
        behavior: prefersReducedMotion ? "auto" : "smooth",
        inline: "nearest",
        block: "nearest",
      });
    }
  }, [activeTab]);

  const handleTabClick = (id: TabType) => {
    onChangeTab(id);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowRight") {
      event.preventDefault();
      const nextIndex = (index + 1) % tabsList.length;
      onChangeTab(tabsList[nextIndex].id);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      const prevIndex = (index - 1 + tabsList.length) % tabsList.length;
      onChangeTab(tabsList[prevIndex].id);
    }
  };

  return (
    <div className="tabs-outer-wrap">
      <nav className="tabs" aria-label="Navigation Sections" role="tablist">
        {tabsList.map((entry, idx) => {
          const isActive = activeTab === entry.id;
          const isDropTarget = dropTargetTabs.includes(entry.id);
          const isDragOver = dragOverTab === entry.id;
          const count = badgeCounts?.[entry.id];
          return (
            <button
              key={entry.id}
              ref={isActive ? (el) => { activeTabRef.current = el; } : null}
              role="tab"
              id={`tab-${entry.id}`}
              aria-controls={`tabpanel-${entry.id}`}
              aria-selected={isActive}
              tabIndex={isActive ? 0 : -1}
              className={`tab ${isActive ? "active" : ""} ${
                isDraggingItem && isDropTarget ? "drop-target-ready" : ""
              } ${isDragOver ? "drop-target-over" : ""}`}
              onClick={() => handleTabClick(entry.id)}
              onKeyDown={(e) => handleKeyDown(e, idx)}
              onDragOver={
                isDropTarget && onDropOnTab
                  ? (e) => {
                      e.preventDefault();
                      e.dataTransfer.dropEffect = "move";
                      if (dragOverTab !== entry.id) setDragOverTab(entry.id);
                    }
                  : undefined
              }
              onDragEnter={
                isDropTarget && onDropOnTab
                  ? (e) => {
                      e.preventDefault();
                      setDragOverTab(entry.id);
                    }
                  : undefined
              }
              onDragLeave={
                isDropTarget && onDropOnTab
                  ? () => {
                      setDragOverTab((curr) => (curr === entry.id ? null : curr));
                    }
                  : undefined
              }
              onDrop={
                isDropTarget && onDropOnTab
                  ? (e) => {
                      e.preventDefault();
                      setDragOverTab(null);
                      onDropOnTab(entry.id, e);
                    }
                  : undefined
              }
            >
              <span>{entry.label}</span>
              {typeof count === "number" && count > 0 ? (
                <span className="tab-count-badge">{count}</span>
              ) : null}
            </button>
          );
        })}
        {activeTab === "search" ? (
          <span
            ref={(el) => { activeTabRef.current = el; }}
            className="tab active"
            role="tab"
            id="tab-search"
            aria-selected={true}
            tabIndex={0}
          >
            Search Results
          </span>
        ) : null}
      </nav>
    </div>
  );
});
