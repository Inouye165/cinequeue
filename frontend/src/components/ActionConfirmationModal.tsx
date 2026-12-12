import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { normalizePosterPath } from "../services/movieService";
import { formatRentalPrice, normalizeTargetRentalPrice } from "../utils/rentalPrice";
import { StarRating } from "./StarRating";

export type PendingActionType =
  | "rate_movie"
  | "add_monitoring"
  | "update_monitoring"
  | "update_status"
  | "delete_rating"
  | "remove_item";

export interface PendingActionItem {
  id: string;
  tmdb_id?: number;
  media_type: "movie" | "tv";
  title: string;
  poster_path?: string;
  release_date?: string;
  rating: number;
  action_type: PendingActionType;
  status?: string | null;
  is_owned?: boolean | null;
  owned_format?: "electronic" | "cloud" | "hard_copy" | null;
  target_rental_price?: number | null;
  clear_target_rental_price?: boolean;
  destructive?: boolean;
  checked: boolean;
}

interface ActionConfirmationModalProps {
  isOpen: boolean;
  onClose: () => void;
  proposedItems: PendingActionItem[];
  onConfirm: (confirmedItems: PendingActionItem[]) => Promise<void>;
  trackPriceTargetsEnabled?: boolean;
}

const OWNED_FORMAT_LABELS: Record<string, string> = {
  hard_copy: "Physical Disc",
  cloud: "Cloud Locker",
  electronic: "Digital Purchase",
};

function isDestructiveAction(item: PendingActionItem): boolean {
  return Boolean(item.destructive) || item.action_type === "remove_item" || item.action_type === "delete_rating";
}

function describeAction(item: PendingActionItem): string {
  switch (item.action_type) {
    case "rate_movie":
      return `Rate ${item.rating || 5}★ & Mark Watched`;
    case "remove_item":
      return "Remove from Library & Queue";
    case "delete_rating":
      return "Delete User Rating";
    case "update_monitoring":
      if (item.clear_target_rental_price) {
        return "Clear Rental Price Target (removes existing target)";
      }
      if (typeof item.target_rental_price === "number") {
        return `Monitor Rental Target: ${formatRentalPrice(item.target_rental_price)}`;
      }
      return "Update Monitoring Preferences";
    case "add_monitoring": {
      const dest = item.status === "following" ? "Following / Monitoring" : "Queue";
      if (item.clear_target_rental_price) {
        return `Add to ${dest} · Clear Rental Price Target`;
      }
      if (typeof item.target_rental_price === "number") {
        return `Add to ${dest} · Target ${formatRentalPrice(item.target_rental_price)}`;
      }
      return `Add to ${dest} (keeps existing price target if set)`;
    }
    case "update_status": {
      const parts: string[] = [];
      if (item.status) {
        parts.push(`Status: ${item.status === "following" ? "Watching / Following" : item.status}`);
      }
      if (item.is_owned) {
        const fmt = item.owned_format ? OWNED_FORMAT_LABELS[item.owned_format] ?? item.owned_format : null;
        parts.push(fmt ? `Owned (${fmt})` : "Marked as Owned");
      }
      return parts.length > 0 ? parts.join(" · ") : "Update Status & Ownership";
    }
    default:
      return "Apply Update";
  }
}

export function ActionConfirmationModal({
  isOpen,
  onClose,
  proposedItems,
  onConfirm,
  trackPriceTargetsEnabled = true,
}: ActionConfirmationModalProps) {
  const [items, setItems] = useState<PendingActionItem[]>(proposedItems);
  const [priceInputs, setPriceInputs] = useState<Record<string, string>>({});
  const [newTitle, setNewTitle] = useState("");
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submittingRef = useRef(false);
  const onCloseRef = useRef(onClose);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (isOpen) {
      setItems(proposedItems);
      const initialPrices: Record<string, string> = {};
      for (const item of proposedItems) {
        if (typeof item.target_rental_price === "number") {
          initialPrices[item.id] = item.target_rental_price.toFixed(2);
        }
      }
      setPriceInputs(initialPrices);
      setSearchError(null);
      setSubmitError(null);
      submittingRef.current = false;
      setSubmitting(false);

      previousFocusRef.current = document.activeElement as HTMLElement | null;
      const timer = window.setTimeout(() => {
        const firstFocusable = dialogRef.current?.querySelector<HTMLElement>(
          'input[type="checkbox"], button, input[type="text"]'
        );
        firstFocusable?.focus();
      }, 0);

      const handleKeyDown = (event: KeyboardEvent) => {
        if (event.key === "Escape" && !submittingRef.current) {
          event.preventDefault();
          onCloseRef.current();
        }
      };
      document.addEventListener("keydown", handleKeyDown);
      return () => {
        window.clearTimeout(timer);
        document.removeEventListener("keydown", handleKeyDown);
        previousFocusRef.current?.focus?.();
      };
    }
    return undefined;
  }, [isOpen, proposedItems]);

  if (!isOpen) return null;

  const handleToggleCheck = (id: string) => {
    setSubmitError(null);
    setItems((prev) =>
      prev.map((item) => (item.id === id ? { ...item, checked: !item.checked } : item))
    );
  };

  const handleRatingChange = (id: string, newRating: number) => {
    setSubmitError(null);
    setItems((prev) =>
      prev.map((item) => (item.id === id ? { ...item, rating: newRating } : item))
    );
  };

  const handlePriceInputChange = (id: string, raw: string) => {
    setSubmitError(null);
    setPriceInputs((prev) => ({ ...prev, [id]: raw }));
    const trimmed = raw.trim();
    if (!trimmed) {
      setItems((prev) =>
        prev.map((item) =>
          item.id === id
            ? {
                ...item,
                target_rental_price: item.clear_target_rental_price ? null : undefined,
              }
            : item
        )
      );
      return;
    }
    try {
      const normalized = normalizeTargetRentalPrice(trimmed);
      setItems((prev) =>
        prev.map((item) =>
          item.id === id
            ? {
                ...item,
                target_rental_price: normalized ?? undefined,
                clear_target_rental_price: false,
              }
            : item
        )
      );
    } catch {
      // Defer validation error until submission or clear feedback
    }
  };

  const handleAddTitle = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim()) return;
    setSearching(true);
    setSearchError(null);
    try {
      const searchRes = await api.search(newTitle.trim());
      if (searchRes && searchRes.length > 0 && searchRes[0].id > 0) {
        const top = searchRes[0];
        const rawPosterPath = "poster_path" in top ? (top as { poster_path?: string | null }).poster_path || null : null;
        const posterPath = normalizePosterPath(typeof rawPosterPath === "string" ? rawPosterPath : undefined);
        const newItem: PendingActionItem = {
          id: `custom_${Date.now()}_${top.id}`,
          tmdb_id: top.id,
          media_type: top.media_type || "movie",
          title: top.title,
          poster_path: posterPath,
          release_date: top.release_date || undefined,
          rating: 5,
          action_type: "rate_movie",
          checked: true,
        };
        setItems((prev) => [...prev, newItem]);
        setNewTitle("");
      } else {
        setSearchError(`No matching title found on TMDB for "${newTitle.trim()}".`);
      }
    } catch {
      setSearchError("Could not search TMDB right now. Please try again.");
    } finally {
      setSearching(false);
    }
  };

  const handleConfirmAll = async () => {
    if (submittingRef.current) return;

    const checkedItems = items.filter((i) => i.checked && Boolean(i.tmdb_id && i.tmdb_id > 0));
    if (checkedItems.length === 0) {
      onClose();
      return;
    }

    // Validate edited monetary targets on checked monitoring items before applying
    const validatedItems: PendingActionItem[] = [];
    for (const item of checkedItems) {
      if (
        (item.action_type === "add_monitoring" || item.action_type === "update_monitoring") &&
        Object.prototype.hasOwnProperty.call(priceInputs, item.id)
      ) {
        const raw = (priceInputs[item.id] ?? "").trim();
        if (!raw) {
          validatedItems.push({
            ...item,
            target_rental_price: item.clear_target_rental_price ? null : undefined,
          });
        } else {
          try {
            const normalized = normalizeTargetRentalPrice(raw);
            validatedItems.push({
              ...item,
              target_rental_price: normalized ?? undefined,
              clear_target_rental_price: false,
            });
          } catch (err) {
            setSubmitError(err instanceof Error ? err.message : "Invalid rental price target.");
            return;
          }
        }
      } else {
        validatedItems.push(item);
      }
    }

    submittingRef.current = true;
    setSubmitting(true);
    setSubmitError(null);
    try {
      await onConfirm(validatedItems);
      onClose();
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : "Failed to apply selected actions.");
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  const selectedCount = items.filter((i) => i.checked).length;

  return (
    <div
      className="modal-backdrop"
      onClick={() => {
        if (!submitting) onClose();
      }}
      style={{ zIndex: 1100 }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="action-confirm-title"
        aria-describedby="action-confirm-desc"
        className="modal-content confirmation-modal"
        onClick={(e) => e.stopPropagation()}
        style={{
          maxWidth: "600px",
          width: "90%",
          maxHeight: "85vh",
          display: "flex",
          flexDirection: "column",
          borderRadius: "16px",
          background: "linear-gradient(135deg, #181928 0%, #11121d 100%)",
          border: "1px solid rgba(255, 184, 0, 0.25)",
          boxShadow: "0 20px 50px rgba(0,0,0,0.8), 0 0 30px rgba(255, 184, 0, 0.15)",
          overflow: "hidden",
        }}
      >
        <div className="mobile-sheet-handle" aria-hidden="true" />
        <div
          style={{
            padding: "20px 24px",
            borderBottom: "1px solid rgba(255, 255, 255, 0.1)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <div>
            <h2
              id="action-confirm-title"
              style={{ margin: 0, fontSize: "1.25rem", color: "#FFB800", display: "flex", alignItems: "center", gap: "8px" }}
            >
              Confirm Agent Actions ({selectedCount} Selected)
            </h2>
            <p id="action-confirm-desc" style={{ margin: "4px 0 0", fontSize: "0.85rem", color: "#9ca3af" }}>
              Review proposed changes, deselect anything unwanted, or adjust details before saving.
            </p>
          </div>
          <button
            type="button"
            aria-label="Close confirmation dialog"
            onClick={onClose}
            disabled={submitting}
            style={{
              background: "none",
              border: "none",
              color: "#9ca3af",
              fontSize: "1.5rem",
              cursor: submitting ? "not-allowed" : "pointer",
              padding: "0 8px",
            }}
          >
            &times;
          </button>
        </div>

        <div style={{ padding: "20px 24px", overflowY: "auto", flex: 1 }}>
          {/* Add Title Form */}
          <form onSubmit={handleAddTitle} style={{ display: "flex", gap: "8px", marginBottom: "20px" }}>
            <input
              type="text"
              aria-label="Add another title to proposed actions"
              placeholder="+ Add another title to this list..."
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              style={{
                flex: 1,
                padding: "10px 14px",
                borderRadius: "8px",
                background: "rgba(255, 255, 255, 0.06)",
                border: "1px solid rgba(255, 255, 255, 0.15)",
                color: "#fff",
                fontSize: "0.9rem",
              }}
            />
            <button
              type="submit"
              disabled={searching || !newTitle.trim()}
              style={{
                padding: "10px 16px",
                borderRadius: "8px",
                background: "rgba(255, 184, 0, 0.2)",
                color: "#FFB800",
                border: "1px solid rgba(255, 184, 0, 0.4)",
                fontWeight: 600,
                cursor: searching || !newTitle.trim() ? "not-allowed" : "pointer",
                fontSize: "0.85rem",
              }}
            >
              {searching ? "Searching..." : "Add Title"}
            </button>
          </form>
          {searchError ? (
            <div role="alert" style={{ color: "#f87171", fontSize: "0.82rem", marginTop: "-12px", marginBottom: "14px" }}>
              {searchError}
            </div>
          ) : null}
          {submitError ? (
            <div
              role="alert"
              style={{
                color: "#fecaca",
                background: "rgba(239, 68, 68, 0.16)",
                border: "1px solid rgba(239, 68, 68, 0.45)",
                borderRadius: "8px",
                padding: "10px 12px",
                fontSize: "0.85rem",
                marginBottom: "14px",
              }}
            >
              {submitError}
            </div>
          ) : null}

          {/* Action List */}
          <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
            {items.map((item) => {
              const destructive = isDestructiveAction(item);
              const isMonitoring = item.action_type === "add_monitoring" || item.action_type === "update_monitoring";
              return (
                <div
                  key={item.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "12px",
                    padding: "12px 16px",
                    borderRadius: "10px",
                    background: !item.checked
                      ? "rgba(255, 255, 255, 0.03)"
                      : destructive
                        ? "rgba(239, 68, 68, 0.12)"
                        : "rgba(255, 184, 0, 0.08)",
                    border: !item.checked
                      ? "1px solid rgba(255, 255, 255, 0.08)"
                      : destructive
                        ? "1px solid rgba(239, 68, 68, 0.45)"
                        : "1px solid rgba(255, 184, 0, 0.3)",
                    opacity: item.checked ? 1 : 0.5,
                    transition: "all 0.2s ease",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "12px", flex: 1, minWidth: 0 }}>
                    <input
                      type="checkbox"
                      aria-label={`Select ${item.title} (${describeAction(item)})`}
                      checked={item.checked}
                      disabled={submitting}
                      onChange={() => handleToggleCheck(item.id)}
                      style={{
                        width: "18px",
                        height: "18px",
                        accentColor: destructive ? "#ef4444" : "#FFB800",
                        cursor: submitting ? "not-allowed" : "pointer",
                      }}
                    />
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                        <span
                          style={{
                            fontWeight: 600,
                            color: "#fff",
                            fontSize: "0.95rem",
                            whiteSpace: "nowrap",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                          }}
                        >
                          {item.title}
                        </span>
                        {destructive ? (
                          <span
                            style={{
                              fontSize: "0.7rem",
                              fontWeight: 700,
                              textTransform: "uppercase",
                              letterSpacing: "0.04em",
                              padding: "2px 6px",
                              borderRadius: "999px",
                              background: "rgba(239, 68, 68, 0.22)",
                              color: "#fca5a5",
                              border: "1px solid rgba(239, 68, 68, 0.45)",
                            }}
                          >
                            Destructive
                          </span>
                        ) : null}
                        {item.clear_target_rental_price ? (
                          <span
                            style={{
                              fontSize: "0.7rem",
                              fontWeight: 700,
                              textTransform: "uppercase",
                              letterSpacing: "0.04em",
                              padding: "2px 6px",
                              borderRadius: "999px",
                              background: "rgba(251, 146, 60, 0.2)",
                              color: "#fdba74",
                              border: "1px solid rgba(251, 146, 60, 0.45)",
                            }}
                          >
                            Clear Target
                          </span>
                        ) : null}
                      </div>
                      <div style={{ fontSize: "0.78rem", color: destructive ? "#fca5a5" : "#9ca3af", marginTop: "3px" }}>
                        {describeAction(item)}
                      </div>
                      {isMonitoring && typeof item.target_rental_price === "number" && !item.clear_target_rental_price ? (
                        <div style={{ fontSize: "0.72rem", color: "#94a3b8", marginTop: "2px" }}>
                          Saves target preference (live rental price-drop alerts not yet active)
                        </div>
                      ) : null}
                    </div>
                  </div>

                  {item.checked && item.action_type === "rate_movie" && (
                    <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                      <StarRating
                        rating={item.rating}
                        onRate={(r: number) => handleRatingChange(item.id, r)}
                        size="sm"
                      />
                      <span style={{ fontSize: "0.85rem", fontWeight: 700, color: "#FFB800", width: "24px" }}>
                        {item.rating}★
                      </span>
                    </div>
                  )}

                  {item.checked && trackPriceTargetsEnabled && isMonitoring && !item.clear_target_rental_price && (
                    <label style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "0.78rem", color: "#cbd5e1" }}>
                      <span>Target $</span>
                      <input
                        type="text"
                        inputMode="decimal"
                        aria-label={`Rental price target for ${item.title}`}
                        value={priceInputs[item.id] ?? (typeof item.target_rental_price === "number" ? item.target_rental_price.toFixed(2) : "")}
                        placeholder="Keep current"
                        disabled={submitting}
                        onChange={(e) => handlePriceInputChange(item.id, e.target.value)}
                        style={{
                          width: "68px",
                          padding: "4px 6px",
                          borderRadius: "6px",
                          background: "rgba(255, 255, 255, 0.08)",
                          border: "1px solid rgba(255, 255, 255, 0.2)",
                          color: "#fff",
                          fontSize: "0.82rem",
                          textAlign: "right",
                        }}
                      />
                    </label>
                  )}
                </div>
              );
            })}
          </div>
        </div>

        {/* Footer Actions */}
        <div
          style={{
            padding: "16px 24px",
            borderTop: "1px solid rgba(255, 255, 255, 0.1)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            background: "rgba(0, 0, 0, 0.2)",
          }}
        >
          <button
            type="button"
            onClick={onClose}
            disabled={submitting}
            style={{
              padding: "10px 18px",
              borderRadius: "8px",
              background: "rgba(255, 255, 255, 0.1)",
              color: "#e5e7eb",
              border: "none",
              fontWeight: 600,
              cursor: submitting ? "not-allowed" : "pointer",
            }}
          >
            Cancel All
          </button>
          <button
            type="button"
            onClick={handleConfirmAll}
            disabled={submitting || selectedCount === 0}
            style={{
              padding: "10px 24px",
              borderRadius: "8px",
              background: "#FFB800",
              color: "#000",
              border: "none",
              fontWeight: 700,
              cursor: submitting || selectedCount === 0 ? "not-allowed" : "pointer",
              boxShadow: "0 4px 12px rgba(255, 184, 0, 0.3)",
            }}
          >
            {submitting ? "Saving..." : `Confirm & Apply (${selectedCount})`}
          </button>
        </div>
      </div>
    </div>
  );
}
