import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { syncService, type SyncStatusInfo } from "../services/syncService";
import { DEFAULT_STREAMING_SERVICES } from "../services/sportsService";
import { DeviceDataPanel } from "./DeviceDataPanel";
import { syncStatusLabel } from "../utils/syncStatusLabel";
import { useSpoilerContext } from "../context/SpoilerContext";
import type { SpoilerPreferences, StreamingServiceInfo } from "../types";

interface AccountSheetProps {
  isOpen: boolean;
  onClose: () => void;
  user?: { email?: string | null; display_name?: string | null; photo_url?: string | null } | null;
  onLogout?: () => void;
  onOpenAgentModal?: (tab: "chat" | "settings" | "logs") => void;
  ownerId: string;
  onDataCleared?: () => void;
  onRequestInstall?: () => void;
  availableStreamingServices?: StreamingServiceInfo[];
  selectedStreamingServices?: string[];
  onToggleStreamingService?: (serviceId: string) => void;
  onOpenSportsSetup?: () => void;
}

export function AccountSheet({
  isOpen,
  onClose,
  user,
  onLogout,
  onOpenAgentModal,
  ownerId,
  onDataCleared,
  onRequestInstall,
  availableStreamingServices = DEFAULT_STREAMING_SERVICES,
  selectedStreamingServices = [],
  onToggleStreamingService,
  onOpenSportsSetup,
}: AccountSheetProps) {
  const [syncStatus, setSyncStatus] = useState<SyncStatusInfo>(syncService.getStatus());
  const [showClearModal, setShowClearModal] = useState(false);
  const [clearAccepted, setClearAccepted] = useState(false);
  const [clearError, setClearError] = useState("");
  const [showAdvancedSpoilers, setShowAdvancedSpoilers] = useState(false);
  const [spoilerSaving, setSpoilerSaving] = useState(false);
  const [spoilerError, setSpoilerError] = useState("");
  const spoiler = useSpoilerContext();

  const handleToggleSpoilerPref = async (key: keyof SpoilerPreferences, value: boolean) => {
    if (!spoiler || spoilerSaving) return;
    setSpoilerSaving(true);
    setSpoilerError("");
    try {
      await spoiler.updatePreferences({ [key]: value });
    } catch (err: any) {
      setSpoilerError(err?.message || "Could not update spoiler protection settings.");
    } finally {
      setSpoilerSaving(false);
    }
  };

  useEffect(() => {
    const unsubscribe = syncService.subscribe((newStatus) => {
      setSyncStatus(newStatus);
    });
    return unsubscribe;
  }, []);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && isOpen) {
        onClose();
      }
    };
    if (isOpen) {
      document.addEventListener("keydown", handleKeyDown);
    }
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const handleSyncClick = () => {
    void syncService.retryNow(ownerId);
  };

  const handleClearConfirm = async () => {
    try {
      await syncService.clearWorkspace(ownerId);
      setShowClearModal(false);
      onClose();
      if (onDataCleared) onDataCleared();
    } catch (err) { setClearError(String(err)); }
  };

  const getSyncBadgeStyle = () => {
    switch (syncStatus.state) {
      case "synced":
        return { color: "#34d399", bg: "rgba(52, 211, 153, 0.1)" };
      case "syncing":
        return { color: "#38bdf8", bg: "rgba(56, 189, 248, 0.1)" };
      case "offline":
        return { color: "#facc15", bg: "rgba(250, 204, 21, 0.1)" };
      case "sync_error":
        return { color: "#f87171", bg: "rgba(248, 113, 113, 0.1)" };
      default:
        return { color: "#94a3b8", bg: "rgba(148, 163, 184, 0.1)" };
    }
  };

  const badge = getSyncBadgeStyle();

  const content = (
    <div
      className="account-sheet-overlay"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="account-sheet-title"
    >
      <div
        className="account-sheet-container"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="account-sheet-drag-handle" aria-hidden="true" />

        {/* Top Header */}
        <div className="account-sheet-header">
          <div className="account-user-avatar-lg">
            {user?.photo_url ? (
              <img src={user.photo_url} alt={user.display_name || user.email || "User"} />
            ) : (
              <span>{((user?.display_name || user?.email || "U")[0]).toUpperCase()}</span>
            )}
          </div>
          <div className="account-user-details">
            <h3 id="account-sheet-title">{user?.display_name || "CineQueue User"}</h3>
            <p className="account-user-email">{user?.email}</p>
          </div>
          <button
            type="button"
            className="account-sheet-close-btn"
            onClick={onClose}
            aria-label="Close Account Menu"
          >
            ✕
          </button>
        </div>

        {/* Sync Status Section */}
        <div className="account-section sync-section">
          <div className="section-row">
            <span className="section-label">Data Sync Status</span>
            <span className="sync-badge" style={{ color: badge.color, background: badge.bg }}>
              ● {syncStatusLabel(syncStatus.state)}
            </span>
          </div>
          {syncStatus.lastSyncTime && (
            <p className="sync-subtext">
              Last synced: {new Date(syncStatus.lastSyncTime).toLocaleTimeString()}
            </p>
          )}
          <p>{syncStatus.pendingCount} pending changes; {syncStatus.conflictCount ?? 0} conflicting titles.</p>
          {syncStatus.error && <p role="alert">{syncStatus.error}</p>}
          {!!syncStatus.failedCount && <button type="button" onClick={() => void syncService.retryFailed(ownerId)}>Retry rejected changes</button>}
          <button
            type="button"
            className="pill-button secondary full-width"
            onClick={handleSyncClick}
            disabled={syncStatus.state === "syncing" || !navigator.onLine}
          >
            {syncStatus.state === "syncing" ? "Syncing changes..." : "🔄 Sync Now"}
          </button>
        </div>

        {/* My Streaming Services & Sports Preferences */}
        {(onToggleStreamingService || onOpenSportsSetup) && (
          <div className="account-section">
            <div className="section-row" style={{ marginBottom: "6px" }}>
              <span className="section-heading" style={{ margin: 0 }}>
                📺 My Streaming Services ({selectedStreamingServices.length})
              </span>
            </div>
            <p className="sync-subtext" style={{ marginBottom: "10px" }}>
              Tap to add or remove services you have. My Queue only shows games you can watch.
            </p>
            {onToggleStreamingService && (
              <div className="sports-active-pills" style={{ marginBottom: "12px" }}>
                {availableStreamingServices.map((svc) => {
                  const isSelected = selectedStreamingServices.includes(svc.id);
                  return (
                    <button
                      key={svc.id}
                      type="button"
                      className={`sports-service-toggle-chip ${isSelected ? "active" : ""}`}
                      onClick={() => onToggleStreamingService(svc.id)}
                      aria-pressed={isSelected}
                      title={isSelected ? `Remove ${svc.name}` : `Add ${svc.name}`}
                    >
                      {isSelected ? "✓ " : "+ "}
                      {svc.short_name}
                    </button>
                  );
                })}
              </div>
            )}
            {onOpenSportsSetup && (
              <button
                type="button"
                className="account-menu-btn"
                onClick={() => {
                  onClose();
                  onOpenSportsSetup();
                }}
              >
                <span className="menu-btn-icon">🏈</span>
                <span className="menu-btn-text">Manage Streaming Services &amp; Tracked Teams</span>
              </button>
            )}
          </div>
        )}

        {/* Spoiler Protection Settings */}
        {spoiler && (
          <div className="account-section spoiler-settings-section" aria-label="Spoiler Protection Settings">
            <div className="section-row" style={{ marginBottom: "6px" }}>
              <span className="section-heading" style={{ margin: 0 }}>
                🛡 Spoiler Protection
              </span>
              <label className="spoiler-master-toggle">
                <input
                  type="checkbox"
                  aria-label="Enable spoiler protection"
                  checked={spoiler.preferences.enabled}
                  disabled={spoilerSaving}
                  onChange={(e) => void handleToggleSpoilerPref("enabled", e.target.checked)}
                />
                <span>{spoiler.preferences.enabled ? "On" : "Off"}</span>
              </label>
            </div>
            <p className="sync-subtext" style={{ marginBottom: "8px" }}>
              Hides future episode titles, stills, summaries, cast changes, and AI spoilers until you watch.
            </p>
            {!spoiler.preferences.enabled ? (
              <p className="spoiler-override-warning" role="status">
                Spoiler protection is disabled. Unwatched TV series details may be visible.
              </p>
            ) : null}
            {spoilerError ? (
              <p className="episodes-error-msg" role="alert">
                {spoilerError}
              </p>
            ) : null}
            <button
              type="button"
              className="account-menu-btn spoiler-advanced-toggle"
              aria-expanded={showAdvancedSpoilers}
              onClick={() => setShowAdvancedSpoilers((prev) => !prev)}
            >
              <span className="menu-btn-icon">🎛</span>
              <span className="menu-btn-text">
                {showAdvancedSpoilers ? "Hide Advanced Spoiler Preferences" : "Advanced Spoiler Preferences"}
              </span>
            </button>
            {showAdvancedSpoilers && (
              <div className="spoiler-advanced-list">
                {(
                  [
                    { key: "hide_unwatched_images", label: "Hide unwatched episode images" },
                    { key: "hide_unwatched_titles", label: "Hide unwatched episode titles" },
                    { key: "hide_future_summaries", label: "Hide future summaries and recaps" },
                    { key: "hide_future_season_artwork", label: "Hide future season artwork" },
                    { key: "hide_future_cast", label: "Hide future cast information" },
                    { key: "protect_ai_content", label: "Protect AI-generated content" },
                  ] as const
                ).map((item) => (
                  <label key={item.key} className="spoiler-pref-row">
                    <input
                      type="checkbox"
                      checked={spoiler.preferences[item.key]}
                      disabled={!spoiler.preferences.enabled || spoilerSaving}
                      onChange={(e) => void handleToggleSpoilerPref(item.key, e.target.checked)}
                    />
                    <span>{item.label}</span>
                  </label>
                ))}
              </div>
            )}
          </div>
        )}

        {/* AI Agent Features */}
        {onOpenAgentModal && (
          <div className="account-section">
            <span className="section-heading">CineQueue AI Assistant <span style={{ fontSize: "0.75rem", opacity: 0.7, fontWeight: "normal" }}>(AI Calls Disabled in Dev)</span></span>
            <div className="account-menu-list">
              <button
                type="button"
                className="account-menu-btn"
                onClick={() => {
                  onClose();
                  onOpenAgentModal("chat");
                }}
              >
                <span className="menu-btn-icon">💬</span>
                <span className="menu-btn-text">Chat with AI Agent</span>
              </button>
              <button
                type="button"
                className="account-menu-btn"
                onClick={() => {
                  onClose();
                  onOpenAgentModal("settings");
                }}
              >
                <span className="menu-btn-icon">⚙️</span>
                <span className="menu-btn-text">AI Personality & Voice Settings</span>
              </button>
              <button
                type="button"
                className="account-menu-btn"
                onClick={() => {
                  onClose();
                  onOpenAgentModal("logs");
                }}
              >
                <span className="menu-btn-icon">📊</span>
                <span className="menu-btn-text">AI Debugging Logs & Cost</span>
              </button>
            </div>
          </div>
        )}

        {/* Storage & Account Actions */}
        <div className="account-section danger-section">
          <span className="section-heading">Data & Storage</span>
          <DeviceDataPanel ownerId={ownerId} />
          {onRequestInstall && (
            <button
              type="button"
              className="account-menu-btn"
              onClick={onRequestInstall}
            >
              <span className="menu-btn-icon">📲</span>
              <span className="menu-btn-text">Add CineQueue to Home Screen</span>
            </button>
          )}
          <button
            type="button"
            className="account-menu-btn danger"
            onClick={() => { setClearAccepted(false); setClearError(""); setShowClearModal(true); }}
          >
            <span className="menu-btn-icon">🗑️</span>
            <span className="menu-btn-text">Clear Local Data...</span>
          </button>

          {onLogout && (
            <button
              type="button"
              className="account-menu-btn logout"
              onClick={() => {
                onClose();
                onLogout();
              }}
            >
              <span className="menu-btn-icon">🚪</span>
              <span className="menu-btn-text">Sign Out</span>
            </button>
          )}
        </div>
      </div>

      {/* Clear Confirmation Modal */}
      {showClearModal && (
        <div
          className="clear-modal-overlay"
          onClick={() => setShowClearModal(false)}
          role="dialog"
          aria-modal="true"
          aria-labelledby="clear-modal-title"
        >
          <div className="clear-modal-content" onClick={(e) => e.stopPropagation()}>
            <h3 id="clear-modal-title" className="clear-modal-title">
              ⚠️ Clear Local Data?
            </h3>
            <p className="clear-modal-text">
              This removes this workspace's saved titles, ratings and pending edits.
              Device-only data has no cloud copy. Export a backup first.
              {syncStatus.pendingCount > 0 && (
                <strong className="clear-warning">
                  Warning: You have {syncStatus.pendingCount} un-synced local changes that will be lost!
                </strong>
              )}
            </p>
            <label><input type="checkbox" checked={clearAccepted} onChange={(event) => setClearAccepted(event.target.checked)} />
              I have exported a backup or accept losing this workspace's local data.
            </label>
            {clearError && <p role="alert">{clearError}</p>}
            <div className="clear-modal-actions">
              <button
                type="button"
                className="pill-button secondary"
                onClick={() => setShowClearModal(false)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="pill-button danger"
                disabled={!clearAccepted}
                onClick={handleClearConfirm}
              >
                Clear Data
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );

  return typeof document !== "undefined" ? createPortal(content, document.body) : content;
}
