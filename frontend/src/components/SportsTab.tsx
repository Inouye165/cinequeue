import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SportsCatalog, SportsGame, SportsLeague, SportsPreferences, SportsTeam } from "../types";
import { DEFAULT_TEAMS, smallLogo, toLocalDateKey } from "../services/sportsService";
import { SportsGameDetailModal } from "./SportsGameDetailModal";
import { launchStreamUrl, resolveGamePlayTarget } from "../utils/streamingLauncher";

interface SportsTabProps {
  catalog: SportsCatalog;
  games: SportsGame[];
  preferences: SportsPreferences;
  loading: boolean;
  onSavePreferences: (patch: Partial<SportsPreferences>) => Promise<void>;
  onRefreshSchedule: () => Promise<void>;
  isSetupModalOpen?: boolean;
  onSetSetupModalOpen?: (open: boolean) => void;
  onSelectGame?: (game: SportsGame) => void;
}

const CATALOG_LOGO_BY_ID: Record<string, string> = Object.fromEntries(
  DEFAULT_TEAMS.map((t) => [t.id, t.logo])
);

export function resolveTeamLogo(team: SportsTeam): string {
  if (team.logo && team.logo.trim()) return team.logo;
  if (team.id && CATALOG_LOGO_BY_ID[team.id]) return CATALOG_LOGO_BY_ID[team.id];
  const fallbackKey = `${team.league.toLowerCase()}_${team.abbr.toLowerCase()}`;
  return CATALOG_LOGO_BY_ID[fallbackKey] || "";
}

export function resolveTeamRecord(team: SportsTeam): string {
  if (!team.record) return "0-0";
  if (typeof team.record === "object") {
    const val = (team.record as any).displayValue ?? (team.record as any).summary ?? (team.record as any).value;
    return val ? String(val) : "0-0";
  }
  const clean = String(team.record).trim();
  return clean || "0-0";
}

export function formatGameTime(isoString: string, statusDetail?: string): string {
  try {
    const dt = new Date(isoString);
    if (isNaN(dt.getTime())) return statusDetail || "Scheduled";
    const now = new Date();
    const isToday = toLocalDateKey(dt) === toLocalDateKey(now);
    const datePart = dt.toLocaleDateString(undefined, {
      weekday: "short",
      month: "short",
      day: "numeric",
    });
    const timePart = dt.toLocaleTimeString(undefined, {
      hour: "numeric",
      minute: "2-digit",
    });
    return isToday ? `Today · ${timePart}` : `${datePart} · ${timePart}`;
  } catch {
    return statusDetail || "Scheduled";
  }
}

export function formatDayBadge(
  isoString: string,
  statusDetail?: string
): { text: string; timeText: string; isToday: boolean } {
  try {
    const dt = new Date(isoString);
    if (isNaN(dt.getTime())) {
      return { text: "GAME DAY", timeText: statusDetail || "TBD", isToday: false };
    }
    const now = new Date();
    const timePart = dt.toLocaleTimeString(undefined, {
      hour: "numeric",
      minute: "2-digit",
    });
    if (toLocalDateKey(dt) === toLocalDateKey(now)) {
      return { text: "TODAY", timeText: timePart, isToday: true };
    }
    return {
      text: dt.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" }).toUpperCase(),
      timeText: timePart,
      isToday: false,
    };
  } catch {
    return { text: "GAME DAY", timeText: statusDetail || "TBD", isToday: false };
  }
}

interface SportsGameCardProps {
  game: SportsGame;
  userServices: Set<string>;
  trackedTeams: Set<string>;
  onToggleTrackTeam?: (teamId: string) => void;
  onToggleService?: (serviceId: string) => void;
  onOpenSetupModal?: () => void;
  compactQueueMode?: boolean;
  onOpenSportsTab?: () => void;
  onSelectGame?: (game: SportsGame) => void;
}

export const SportsGameCard: React.FC<SportsGameCardProps> = memo(({
  game,
  userServices,
  trackedTeams,
  onToggleTrackTeam,
  onOpenSetupModal,
  compactQueueMode = false,
  onOpenSportsTab,
  onSelectGame,
}) => {
  const [awayLogoErr, setAwayLogoErr] = useState(false);
  const [homeLogoErr, setHomeLogoErr] = useState(false);

  const matchingServices = game.streaming_services.filter((s) => userServices.has(s.id));
  const isAvailableOnUserServices = matchingServices.length > 0;
  const awayTracked = trackedTeams.has(game.away_team.id);
  const homeTracked = trackedTeams.has(game.home_team.id);

  const awayLogo = resolveTeamLogo(game.away_team);
  const homeLogo = resolveTeamLogo(game.home_team);
  const awayRecord = resolveTeamRecord(game.away_team);
  const homeRecord = resolveTeamRecord(game.home_team);

  const awayScore =
    (game.is_live || game.is_completed) && game.away_team.score !== null && game.away_team.score !== undefined
      ? typeof game.away_team.score === "object"
        ? (game.away_team.score as any).displayValue ?? (game.away_team.score as any).value ?? ""
        : String(game.away_team.score)
      : null;

  const homeScore =
    (game.is_live || game.is_completed) && game.home_team.score !== null && game.home_team.score !== undefined
      ? typeof game.home_team.score === "object"
        ? (game.home_team.score as any).displayValue ?? (game.home_team.score as any).value ?? ""
        : String(game.home_team.score)
      : null;

  const dayBadge = formatDayBadge(game.start_time, game.status_detail);

  const requiredServiceNames =
    game.streaming_services.length > 0
      ? game.streaming_services.map((s) => s.short_name).join(", ")
      : game.broadcasts.length > 0
      ? game.broadcasts.join(" / ")
      : `${game.league} Broadcast`;

  const availabilityState = game.is_live
    ? "releasing_today"
    : isAvailableOnUserServices
    ? "available"
    : game.is_completed
    ? "complete"
    : userServices.size > 0
    ? "confirmed_tbd"
    : "partially_available";

  const availabilityIcon = game.is_live
    ? "●"
    : isAvailableOnUserServices
    ? "✓"
    : userServices.size > 0
    ? "✕"
    : "📺";

  const availabilityPrimaryText = game.is_live
    ? isAvailableOnUserServices
      ? `LIVE · Watch on ${matchingServices.map((s) => s.short_name).join(", ")}`
      : `LIVE NOW · ${game.status_detail}`
    : isAvailableOnUserServices
    ? `Watch on ${matchingServices.map((s) => s.short_name).join(", ")}`
    : game.is_completed
    ? "Final Score"
    : userServices.size > 0
    ? `Needs ${requiredServiceNames}`
    : `Streams on ${requiredServiceNames}`;

  const playTarget = resolveGamePlayTarget(game, userServices);
  const trackedScoreBadge = awayTracked || homeTracked;

  return (
    <article
      className={`sports-scoreboard-card sports-game-card league-theme-${game.league.toLowerCase()} ${
        game.is_live ? "is-live" : ""
      } ${game.is_completed ? "is-final" : ""} ${trackedScoreBadge ? "has-tracked-team" : ""} ${
        compactQueueMode ? "queue-sports-card" : ""
      } ${onSelectGame ? "is-clickable" : ""}`}
      aria-label={`${game.league}: ${game.away_team.name} at ${game.home_team.name}`}
      onClick={onSelectGame ? () => onSelectGame(game) : undefined}
      onKeyDown={
        onSelectGame
          ? (e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onSelectGame(game);
              }
            }
          : undefined
      }
      tabIndex={onSelectGame ? 0 : undefined}
      role={onSelectGame ? "button" : undefined}
    >
      {/* Top Status & Broadcast Strip */}
      <div className="sports-sb-top">
        <div className="sports-sb-top-left">
          <span className={`sports-sb-league league-${game.league.toLowerCase()}`}>
            {game.league === "NFL" ? "🏈 NFL" : "🏀 NBA"}
          </span>
          <span
            className={`sports-poster-kickoff-time sports-sb-time ${
              game.is_live ? "is-live" : game.is_completed ? "is-final" : dayBadge.isToday ? "is-today" : ""
            }`}
          >
            {game.is_live
              ? `● ${game.status_detail || "LIVE"}`
              : game.is_completed
              ? "FINAL"
              : dayBadge.isToday
              ? `Tonight · ${dayBadge.timeText}`
              : `${dayBadge.text} · ${dayBadge.timeText}`}
          </span>
        </div>
        {game.broadcasts.length > 0 && (
          <span className="sports-sb-broadcast" title={`TV: ${game.broadcasts.join(" / ")}`}>
            📺 {game.broadcasts.slice(0, 2).join(" / ")}
          </span>
        )}
      </div>

      {/* Scannable Matchup Rows */}
      <div className="sports-sb-matchup">
        {/* Away Team Row */}
        <div className={`sports-sb-team-row ${awayTracked ? "is-tracked" : ""}`}>
          <div className="sports-sb-team-left">
            {awayLogo && !awayLogoErr ? (
              <img
                src={smallLogo(awayLogo)}
                alt={`${game.away_team.name} logo`}
                className="sports-sb-logo"
                width={26}
                height={26}
                loading="lazy"
                decoding="async"
                onError={() => setAwayLogoErr(true)}
              />
            ) : (
              <span className="sports-team-logo-fallback sports-sb-logo-fallback">{game.away_team.abbr}</span>
            )}
            <div className="sports-sb-team-names">
              <span className="sports-sb-team-name">{game.away_team.name}</span>
              <span className="sports-sb-team-record">{awayRecord}</span>
            </div>
            {onToggleTrackTeam && (
              <button
                type="button"
                className={`sports-star-team-btn ${awayTracked ? "active" : ""}`}
                onClick={(e) => {
                  e.stopPropagation();
                  onToggleTrackTeam(game.away_team.id);
                }}
                title={awayTracked ? `Stop tracking ${game.away_team.name}` : `Track ${game.away_team.name}`}
                aria-label={awayTracked ? `Stop tracking ${game.away_team.name}` : `Track ${game.away_team.name}`}
              >
                {awayTracked ? "★" : "☆"}
              </button>
            )}
          </div>
          {awayScore !== null ? <span className="sports-sb-score">{awayScore}</span> : null}
        </div>

        {/* Home Team Row */}
        <div className={`sports-sb-team-row ${homeTracked ? "is-tracked" : ""}`}>
          <div className="sports-sb-team-left">
            {homeLogo && !homeLogoErr ? (
              <img
                src={smallLogo(homeLogo)}
                alt={`${game.home_team.name} logo`}
                className="sports-sb-logo"
                width={26}
                height={26}
                loading="lazy"
                decoding="async"
                onError={() => setHomeLogoErr(true)}
              />
            ) : (
              <span className="sports-team-logo-fallback sports-sb-logo-fallback">{game.home_team.abbr}</span>
            )}
            <div className="sports-sb-team-names">
              <span className="sports-sb-team-name">
                {game.home_team.name} <span className="sports-home-tag">HOME</span>
              </span>
              <span className="sports-sb-team-record">{homeRecord}</span>
            </div>
            {onToggleTrackTeam && (
              <button
                type="button"
                className={`sports-star-team-btn ${homeTracked ? "active" : ""}`}
                onClick={(e) => {
                  e.stopPropagation();
                  onToggleTrackTeam(game.home_team.id);
                }}
                title={homeTracked ? `Stop tracking ${game.home_team.name}` : `Track ${game.home_team.name}`}
                aria-label={homeTracked ? `Stop tracking ${game.home_team.name}` : `Track ${game.home_team.name}`}
              >
                {homeTracked ? "★" : "☆"}
              </button>
            )}
          </div>
          {homeScore !== null ? <span className="sports-sb-score">{homeScore}</span> : null}
        </div>
      </div>

      {/* Bottom Watchability & Play Footer */}
      <div className="sports-sb-footer">
        <div className="sports-sb-watch-info">
          <span className={`sports-sb-avail state-${availabilityState}`}>
            <span aria-hidden="true">{availabilityIcon}</span> {availabilityPrimaryText}
          </span>
          <div className="sports-services-list">
            {game.streaming_services.slice(0, 3).map((svc) => {
              const owned = userServices.has(svc.id);
              return (
                <span
                  key={svc.id}
                  className={`sports-service-badge ${owned ? "owned" : "unowned"}`}
                  title={
                    owned
                      ? `Available on your ${svc.name} subscription`
                      : `Streaming on ${svc.name} (${svc.description})`
                  }
                >
                  {owned ? "✓ " : ""}
                  {svc.short_name}
                </span>
              );
            })}
          </div>
        </div>

        <div className="sports-sb-actions">
          <button
            type="button"
            className={`pill-button play-stream-btn ${playTarget.playable ? "is-playable" : "is-unavailable"}`}
            disabled={!playTarget.playable}
            onClick={(e) => {
              e.stopPropagation();
              launchStreamUrl(playTarget.url, playTarget.androidPackage);
            }}
            title={playTarget.reason}
            aria-label={playTarget.playable ? `${playTarget.label} in new browser tab` : playTarget.reason}
          >
            {playTarget.label}
          </button>
          {compactQueueMode && onOpenSetupModal && (
            <button
              type="button"
              className="sports-card-link-btn"
              onClick={onOpenSetupModal}
              title="Add or remove streaming services"
            >
              ⚙️ Services
            </button>
          )}
          {compactQueueMode && onOpenSportsTab && (
            <button
              type="button"
              className="sports-card-link-btn"
              onClick={onOpenSportsTab}
              title="Open Sports tab to see all games"
            >
              All Games →
            </button>
          )}
        </div>
      </div>
    </article>
  );
});

export interface SportsSetupModalProps {
  isOpen: boolean;
  catalog: SportsCatalog;
  preferences: SportsPreferences;
  onSavePreferences: (patch: Partial<SportsPreferences>) => Promise<void>;
  onClose: () => void;
}

export const SportsSetupModal: React.FC<SportsSetupModalProps> = ({
  isOpen,
  catalog,
  preferences,
  onSavePreferences,
  onClose,
}) => {
  const [teamSearchQuery, setTeamSearchQuery] = useState("");
  const [modalLeagueTab, setModalLeagueTab] = useState<SportsLeague>("NFL");
  const [draftServices, setDraftServices] = useState<string[]>(preferences.streaming_services);
  const [draftTeams, setDraftTeams] = useState<string[]>(preferences.tracked_teams);
  const [draftShowInQueue, setDraftShowInQueue] = useState<boolean>(preferences.show_in_queue);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (isOpen) {
      setDraftServices(preferences.streaming_services);
      setDraftTeams(preferences.tracked_teams);
      setDraftShowInQueue(preferences.show_in_queue);
    }
  }, [isOpen, preferences]);

  const userServicesSet = useMemo(() => new Set(draftServices), [draftServices]);
  const trackedTeamsSet = useMemo(() => new Set(draftTeams), [draftTeams]);

  const modalTeams = useMemo(() => {
    const q = teamSearchQuery.trim().toLowerCase();
    return catalog.teams.filter((t) => {
      if (t.league !== modalLeagueTab) return false;
      if (!q) return true;
      return (
        t.name.toLowerCase().includes(q) ||
        t.abbr.toLowerCase().includes(q) ||
        t.short_name.toLowerCase().includes(q)
      );
    });
  }, [catalog.teams, modalLeagueTab, teamSearchQuery]);

  if (!isOpen) return null;

  const handleToggleService = (serviceId: string) => {
    setDraftServices((prev) =>
      prev.includes(serviceId) ? prev.filter((id) => id !== serviceId) : [...prev, serviceId]
    );
  };

  const handleToggleTeam = (teamId: string) => {
    setDraftTeams((prev) =>
      prev.includes(teamId) ? prev.filter((id) => id !== teamId) : [...prev, teamId]
    );
  };

  const handleToggleShowInQueue = () => {
    setDraftShowInQueue((prev) => !prev);
  };

  const handleDone = async () => {
    if (saving) return;
    setSaving(true);
    try {
      await onSavePreferences({
        streaming_services: draftServices,
        tracked_teams: draftTeams,
        show_in_queue: draftShowInQueue,
        setup_completed: true,
      });
    } finally {
      setSaving(false);
      onClose();
    }
  };

  return (
    <div className="modal-backdrop" onClick={() => void handleDone()}>
      <div
        className="modal sports-setup-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="sports-setup-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="sports-modal-header">
          <div>
            <h2 id="sports-setup-title" style={{ margin: 0 }}>
              🏈🏀 Set Up Your Sports &amp; Streaming Services
            </h2>
            <p style={{ margin: "4px 0 0", color: "var(--text-muted)", fontSize: "0.9rem" }}>
              Select the streaming services you subscribe to and the teams you follow. Your teams&apos; tonight games stay pinned at the top of <strong>My Queue</strong> and <strong>Sports</strong>.
            </p>
          </div>
          <button
            type="button"
            className="close-btn"
            onClick={() => void handleDone()}
            aria-label="Close setup"
          >
            ✕
          </button>
        </div>

        <div className="sports-modal-section">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "8px", marginBottom: "10px" }}>
            <h3 style={{ margin: 0 }}>
              1. My Streaming Services ({draftServices.length} active)
            </h3>
            <span style={{ fontSize: "0.8rem", color: "var(--text-muted)" }}>
              Tap a card to add (+ Add) or remove (✓ Added)
            </span>
          </div>
          <div className="sports-services-setup-grid">
            {catalog.streaming_services.map((svc) => {
              const selected = userServicesSet.has(svc.id);
              return (
                <button
                  key={svc.id}
                  type="button"
                  className={`sports-service-card-btn ${selected ? "selected" : ""}`}
                  onClick={() => handleToggleService(svc.id)}
                  aria-pressed={selected}
                >
                  <div className="sports-service-card-top">
                    <strong>{svc.name}</strong>
                    <span className="sports-service-check">{selected ? "✓ Added" : "+ Add"}</span>
                  </div>
                  <span className="sports-service-desc">{svc.description}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="sports-modal-section">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "8px", marginBottom: "10px" }}>
            <h3 style={{ margin: 0 }}>2. Follow Your Teams ({draftTeams.length} selected)</h3>
            <div style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }}>
              <div className="queue-filter-chips">
                {(["NFL", "NBA"] as const).map((lg) => (
                  <button
                    key={lg}
                    type="button"
                    className={`filter-chip ${modalLeagueTab === lg ? "active" : ""}`}
                    onClick={() => setModalLeagueTab(lg)}
                  >
                    {lg === "NFL" ? "🏈 NFL (32)" : "🏀 NBA (30)"}
                  </button>
                ))}
              </div>
              <input
                type="search"
                placeholder="Filter teams..."
                value={teamSearchQuery}
                onChange={(e) => setTeamSearchQuery(e.target.value)}
                className="sports-team-search-input"
              />
            </div>
          </div>

          <div className="sports-teams-setup-grid">
            {modalTeams.map((team) => {
              const isTracked = trackedTeamsSet.has(team.id);
              return (
                <button
                  key={team.id}
                  type="button"
                  className={`sports-team-select-btn ${isTracked ? "selected" : ""}`}
                  onClick={() => handleToggleTeam(team.id)}
                  aria-pressed={isTracked}
                >
                  {team.logo ? (
                    <img
                      src={smallLogo(team.logo)}
                      alt=""
                      className="sports-team-setup-logo"
                      width={22}
                      height={22}
                      loading="lazy"
                      decoding="async"
                    />
                  ) : (
                    <span className="sports-team-logo-fallback">{team.abbr}</span>
                  )}
                  <span className="sports-team-setup-name">{team.name}</span>
                  <span className="sports-team-setup-star">{isTracked ? "★" : "+"}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="sports-modal-footer">
          <label className="sports-queue-toggle">
            <input
              type="checkbox"
              checked={draftShowInQueue}
              onChange={handleToggleShowInQueue}
            />
            <span>Show my teams&apos; tonight games at top of <strong>My Queue</strong></span>
          </label>
          <button
            type="button"
            className="pill-button primary"
            disabled={saving}
            onClick={() => void handleDone()}
          >
            {saving ? "Saving..." : "Done & Save"}
          </button>
        </div>
      </div>
    </div>
  );
};

const SPORTS_FILTERS_STORAGE_KEY = "cinequeue_sports_filters";

function readStoredSportsFilters(): {
  serviceFilter: "all" | "my_services";
  teamFilter: "all" | "my_teams";
  leagueFilter: "ALL" | SportsLeague;
} {
  try {
    if (typeof localStorage === "undefined") {
      return { serviceFilter: "all", teamFilter: "all", leagueFilter: "ALL" };
    }
    const raw = localStorage.getItem(SPORTS_FILTERS_STORAGE_KEY);
    if (!raw) return { serviceFilter: "all", teamFilter: "all", leagueFilter: "ALL" };
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    return {
      serviceFilter: parsed.serviceFilter === "my_services" ? "my_services" : "all",
      teamFilter: parsed.teamFilter === "my_teams" ? "my_teams" : "all",
      leagueFilter: parsed.leagueFilter === "NFL" || parsed.leagueFilter === "NBA" ? parsed.leagueFilter : "ALL",
    };
  } catch {
    return { serviceFilter: "all", teamFilter: "all", leagueFilter: "ALL" };
  }
}

export const SportsTab: React.FC<SportsTabProps> = memo(function SportsTab({
  catalog,
  games,
  preferences,
  loading,
  onSavePreferences,
  onRefreshSchedule,
  isSetupModalOpen: externalSetupModalOpen,
  onSetSetupModalOpen,
  onSelectGame,
}: SportsTabProps) {
  const initialFilters = useMemo(() => readStoredSportsFilters(), []);
  const [serviceFilter, setServiceFilter] = useState<"all" | "my_services">(initialFilters.serviceFilter);
  const [teamFilter, setTeamFilter] = useState<"all" | "my_teams">(initialFilters.teamFilter);
  const [leagueFilter, setLeagueFilter] = useState<"ALL" | SportsLeague>(initialFilters.leagueFilter);
  const [dayFilter, setDayFilter] = useState<string>("ALL");
  const [showManager, setShowManager] = useState(false);
  const [bannerDismissed, setBannerDismissed] = useState(false);
  const [internalSetupModalOpen, setInternalSetupModalOpen] = useState(false);
  const [internalSelectedGameId, setInternalSelectedGameId] = useState<string | null>(null);

  useEffect(() => {
    try {
      if (typeof localStorage !== "undefined") {
        localStorage.setItem(
          SPORTS_FILTERS_STORAGE_KEY,
          JSON.stringify({ serviceFilter, teamFilter, leagueFilter })
        );
      }
    } catch {
      // Ignore storage errors
    }
  }, [serviceFilter, teamFilter, leagueFilter]);

  const isSetupModalOpen =
    externalSetupModalOpen !== undefined ? externalSetupModalOpen : internalSetupModalOpen;
  const setIsSetupModalOpen = onSetSetupModalOpen || setInternalSetupModalOpen;

  const userServicesSet = useMemo(
    () => new Set(preferences.streaming_services),
    [preferences.streaming_services]
  );

  const trackedTeamsSet = useMemo(
    () => new Set(preferences.tracked_teams),
    [preferences.tracked_teams]
  );

  // Extract distinct local days available in the current game window (Today, or Fri/Sat/Sun on Friday)
  const availableDayTabs = useMemo(() => {
    const map = new Map<string, string>();
    const todayKey = toLocalDateKey(new Date());
    for (const g of games) {
      const dt = new Date(g.start_time);
      if (isNaN(dt.getTime())) continue;
      const key = toLocalDateKey(dt);
      if (!map.has(key)) {
        const label =
          key === todayKey
            ? `Today (${dt.toLocaleDateString(undefined, { weekday: "short" })})`
            : dt.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
        map.set(key, label);
      }
    }
    return Array.from(map.entries()).map(([key, label]) => ({ key, label }));
  }, [games]);

  const isWeekendSlate = new Date().getDay() === 5 || availableDayTabs.length > 1;
  const tabPrefsRef = useRef(preferences);
  useEffect(() => {
    tabPrefsRef.current = preferences;
  }, [preferences]);

  const handleToggleService = async (serviceId: string) => {
    const curr = tabPrefsRef.current;
    const next = new Set(curr.streaming_services);
    if (next.has(serviceId)) {
      next.delete(serviceId);
    } else {
      next.add(serviceId);
    }
    const streaming_services = Array.from(next);
    tabPrefsRef.current = { ...curr, streaming_services, setup_completed: true };
    await onSavePreferences({
      streaming_services,
      setup_completed: true,
    });
  };

  const handleToggleTeam = useCallback(async (teamId: string) => {
    const curr = tabPrefsRef.current;
    const next = new Set(curr.tracked_teams);
    if (next.has(teamId)) {
      next.delete(teamId);
    } else {
      next.add(teamId);
    }
    const tracked_teams = Array.from(next);
    tabPrefsRef.current = { ...curr, tracked_teams, setup_completed: true };
    await onSavePreferences({
      tracked_teams,
      setup_completed: true,
    });
  }, [onSavePreferences]);

  const handleToggleTeamCard = useCallback((teamId: string) => {
    void handleToggleTeam(teamId);
  }, [handleToggleTeam]);

  const handleToggleShowInQueue = async () => {
    const curr = tabPrefsRef.current;
    const show_in_queue = !curr.show_in_queue;
    tabPrefsRef.current = { ...curr, show_in_queue, setup_completed: true };
    await onSavePreferences({
      show_in_queue,
      setup_completed: true,
    });
  };

  const filteredGames = useMemo(() => {
    return games.filter((game) => {
      if (leagueFilter !== "ALL" && game.league !== leagueFilter) {
        return false;
      }
      if (dayFilter !== "ALL") {
        const dt = new Date(game.start_time);
        if (!isNaN(dt.getTime()) && toLocalDateKey(dt) !== dayFilter) {
          return false;
        }
      }
      if (serviceFilter === "my_services") {
        const hasService = game.streaming_service_ids.some((id) => userServicesSet.has(id));
        if (!hasService) return false;
      }
      if (teamFilter === "my_teams") {
        const hasTeam =
          trackedTeamsSet.has(game.home_team.id) || trackedTeamsSet.has(game.away_team.id);
        if (!hasTeam) return false;
      }
      return true;
    });
  }, [games, leagueFilter, dayFilter, serviceFilter, teamFilter, userServicesSet, trackedTeamsSet]);

  const { liveGames, trackedUpcomingGames, otherUpcomingGames, finalGames } = useMemo(() => {
    const live: SportsGame[] = [];
    const trackedUpcoming: SportsGame[] = [];
    const otherUpcoming: SportsGame[] = [];
    const completed: SportsGame[] = [];

    for (const g of filteredGames) {
      if (g.is_live) {
        live.push(g);
      } else if (g.is_completed) {
        completed.push(g);
      } else {
        const isTracked =
          trackedTeamsSet.has(g.home_team.id) || trackedTeamsSet.has(g.away_team.id);
        if (isTracked) {
          trackedUpcoming.push(g);
        } else {
          otherUpcoming.push(g);
        }
      }
    }
    return {
      liveGames: live,
      trackedUpcomingGames: trackedUpcoming,
      otherUpcomingGames: otherUpcoming,
      finalGames: completed,
    };
  }, [filteredGames, trackedTeamsSet]);

  const trackedTeamObjects = useMemo(
    () => catalog.teams.filter((t) => trackedTeamsSet.has(t.id)),
    [catalog.teams, trackedTeamsSet]
  );

  const openGameHandler = useCallback(
    (g: SportsGame) => {
      if (onSelectGame) onSelectGame(g);
      else setInternalSelectedGameId(g.id);
    },
    [onSelectGame]
  );

  const renderSection = (title: string, sectionGames: SportsGame[], badgeClass = "") => {
    if (!sectionGames.length) return null;
    return (
      <section className="sports-slate-section" aria-label={title}>
        <h3 className={`sports-slate-heading ${badgeClass}`}>
          <span>{title}</span>
          <span className="sports-slate-count">{sectionGames.length}</span>
        </h3>
        <div className="sports-scoreboard-grid">
          {sectionGames.map((game) => (
            <SportsGameCard
              key={game.id}
              game={game}
              userServices={userServicesSet}
              trackedTeams={trackedTeamsSet}
              onToggleTrackTeam={handleToggleTeamCard}
              onSelectGame={openGameHandler}
            />
          ))}
        </div>
      </section>
    );
  };

  return (
    <div className="sports-hub-container">
      {/* Slim Non-Blocking First-Visit Setup Prompt */}
      {!preferences.setup_completed && !bannerDismissed && (
        <div className="sports-inline-onboarding" role="region" aria-label="Sports quick setup prompt">
          <span>
            ⭐ Pick your favorite NFL/NBA teams &amp; streaming services to highlight what you can watch tonight.
          </span>
          <div className="sports-inline-onboarding-actions">
            <button
              type="button"
              className="pill-button primary"
              onClick={() => setIsSetupModalOpen(true)}
            >
              Set Up
            </button>
            <button
              type="button"
              className="pill-button secondary"
              onClick={() => setBannerDismissed(true)}
              aria-label="Dismiss setup prompt"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* Compact Top Header + Filter Bar */}
      <div className="sports-control-panel sports-control-panel--compact">
        <div className="sports-window-banner">
          <div className="sports-window-info">
            <span className="sports-window-eyebrow">
              {isWeekendSlate ? "📅 FRIDAY & WEEKEND SLATE" : "📅 TONIGHT'S SLATE"}
            </span>
            <span className="sports-window-sub">
              {filteredGames.length} {filteredGames.length === 1 ? "game" : "games"}
              {liveGames.length > 0 ? ` · ${liveGames.length} live` : ""}
            </span>
          </div>

          <div className="sports-actions-right">
            <button
              type="button"
              className={`pill-button secondary sports-manage-btn ${showManager ? "active" : ""}`}
              onClick={() => setShowManager((prev) => !prev)}
              aria-expanded={showManager}
            >
              ⚙ Teams &amp; Services ({preferences.tracked_teams.length} · {preferences.streaming_services.length})
            </button>
            <button
              type="button"
              className="pill-button secondary sports-refresh-btn"
              onClick={() => void onRefreshSchedule()}
              disabled={loading}
              title="Refresh live scores and schedule"
            >
              {loading ? "Refreshing..." : "↻ Refresh"}
            </button>
          </div>
        </div>

        {/* Collapsible Services & Teams Manager (collapsed by default so games sit above the fold) */}
        {showManager && (
          <div className="sports-manager-drawer">
            <div className="sports-summary-group">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "8px" }}>
                <span className="sports-summary-label">
                  📺 Streaming Services ({preferences.streaming_services.length} active):
                </span>
                <div style={{ display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap" }}>
                  <label className="sports-queue-toggle">
                    <input
                      type="checkbox"
                      checked={preferences.show_in_queue}
                      onChange={() => void handleToggleShowInQueue()}
                    />
                    <span>Show in My Queue</span>
                  </label>
                  <button
                    type="button"
                    className="sports-add-team-inline-btn"
                    onClick={() => setIsSetupModalOpen(true)}
                  >
                    Full Teams &amp; Services Setup
                  </button>
                </div>
              </div>
              <div className="sports-active-pills">
                {catalog.streaming_services.map((svc) => {
                  const isSelected = userServicesSet.has(svc.id);
                  return (
                    <button
                      key={svc.id}
                      type="button"
                      className={`sports-service-toggle-chip ${isSelected ? "active" : ""}`}
                      onClick={() => void handleToggleService(svc.id)}
                      aria-pressed={isSelected}
                      title={isSelected ? `Click to remove ${svc.name}` : `Click to add ${svc.name}`}
                    >
                      {isSelected ? "✓ " : "+ "}
                      {svc.short_name}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="sports-tracked-teams-bar">
              <span className="sports-summary-label">Tracked Teams:</span>
              {trackedTeamObjects.length > 0 ? (
                <div className="sports-tracked-team-chips">
                  {trackedTeamObjects.map((team) => (
                    <span key={team.id} className="sports-tracked-team-pill">
                      {team.logo && (
                        <img
                          src={smallLogo(team.logo)}
                          alt=""
                          className="sports-mini-logo"
                          width={16}
                          height={16}
                          loading="lazy"
                          decoding="async"
                        />
                      )}
                      <span>{team.abbr}</span>
                      <button
                        type="button"
                        className="sports-pill-remove"
                        onClick={() => void handleToggleTeam(team.id)}
                        aria-label={`Remove ${team.name}`}
                        title={`Stop tracking ${team.name}`}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                  <button
                    type="button"
                    className="sports-add-team-inline-btn"
                    onClick={() => setIsSetupModalOpen(true)}
                  >
                    + Add/Edit Teams
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className="sports-add-team-inline-btn"
                  onClick={() => setIsSetupModalOpen(true)}
                >
                  + Pick Favorite Teams
                </button>
              )}
            </div>
          </div>
        )}

        {/* Slim Single Filter Bar */}
        <div className="sports-filters-bar">
          <div className="queue-filter-chips" role="group" aria-label="Teams Filter">
            <button
              type="button"
              className={`filter-chip ${teamFilter === "all" ? "active" : ""}`}
              onClick={() => setTeamFilter("all")}
              aria-pressed={teamFilter === "all"}
            >
              All Teams
            </button>
            <button
              type="button"
              className={`filter-chip ${teamFilter === "my_teams" ? "active" : ""}`}
              onClick={() => setTeamFilter("my_teams")}
              aria-pressed={teamFilter === "my_teams"}
            >
              My Teams Only ({preferences.tracked_teams.length})
            </button>
          </div>

          <div className="queue-filter-chips" role="group" aria-label="Streaming Service Filter">
            <button
              type="button"
              className={`filter-chip ${serviceFilter === "all" ? "active" : ""}`}
              onClick={() => setServiceFilter("all")}
              aria-pressed={serviceFilter === "all"}
            >
              All Streaming Services
            </button>
            <button
              type="button"
              className={`filter-chip ${serviceFilter === "my_services" ? "active" : ""}`}
              onClick={() => setServiceFilter("my_services")}
              aria-pressed={serviceFilter === "my_services"}
            >
              My Services Only ({preferences.streaming_services.length})
            </button>
          </div>

          <div className="queue-filter-chips" role="group" aria-label="League Filter">
            {(["ALL", "NFL", "NBA"] as const).map((lg) => (
              <button
                key={lg}
                type="button"
                className={`filter-chip ${leagueFilter === lg ? "active" : ""}`}
                onClick={() => setLeagueFilter(lg)}
                aria-pressed={leagueFilter === lg}
              >
                {lg === "ALL" ? "All Leagues" : lg === "NFL" ? "🏈 NFL" : "🏀 NBA"}
              </button>
            ))}
          </div>

          {availableDayTabs.length > 1 && (
            <div className="queue-filter-chips" role="group" aria-label="Day Filter">
              <button
                type="button"
                className={`filter-chip ${dayFilter === "ALL" ? "active" : ""}`}
                onClick={() => setDayFilter("ALL")}
                aria-pressed={dayFilter === "ALL"}
              >
                All Weekend
              </button>
              {availableDayTabs.map((d) => (
                <button
                  key={d.key}
                  type="button"
                  className={`filter-chip ${dayFilter === d.key ? "active" : ""}`}
                  onClick={() => setDayFilter(d.key)}
                  aria-pressed={dayFilter === d.key}
                >
                  {d.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Loading Skeleton when fetching initial slate */}
      {loading && games.length === 0 ? (
        <div className="sports-scoreboard-grid" aria-label="Loading tonight's games" role="status">
          {Array.from({ length: 6 }).map((_, idx) => (
            <div key={idx} className="sports-scoreboard-skeleton" />
          ))}
        </div>
      ) : filteredGames.length > 0 ? (
        <div className="sports-sections-stack">
          {renderSection("● LIVE NOW", liveGames, "is-live")}
          {renderSection("★ YOUR TEAMS TONIGHT", trackedUpcomingGames, "is-tracked")}
          {renderSection(
            isWeekendSlate ? "📅 UPCOMING SLATE" : "📅 TONIGHT'S SLATE",
            otherUpcomingGames
          )}
          {renderSection("✓ FINAL", finalGames, "is-final")}
        </div>
      ) : (
        <div className="empty-state">
          {serviceFilter === "my_services" && preferences.streaming_services.length === 0 ? (
            <div>
              <p>You haven&apos;t selected any streaming services yet.</p>
              <button
                type="button"
                className="pill-button primary"
                onClick={() => setIsSetupModalOpen(true)}
                style={{ marginTop: "8px" }}
              >
                Select My Streaming Services
              </button>
            </div>
          ) : teamFilter === "my_teams" && preferences.tracked_teams.length === 0 ? (
            <div>
              <p>You haven&apos;t tracked any NFL or NBA teams yet.</p>
              <button
                type="button"
                className="pill-button primary"
                onClick={() => setIsSetupModalOpen(true)}
                style={{ marginTop: "8px" }}
              >
                Choose My Teams
              </button>
            </div>
          ) : (
            <div>
              <p>No games in the active slate match your current filters.</p>
              <button
                type="button"
                className="pill-button secondary"
                onClick={() => {
                  setServiceFilter("all");
                  setTeamFilter("all");
                  setLeagueFilter("ALL");
                  setDayFilter("ALL");
                }}
                style={{ marginTop: "8px" }}
              >
                Reset Filters
              </button>
            </div>
          )}
        </div>
      )}

      {/* Manage Services & Teams Modal (opened explicitly, never auto-blocking) */}
      <SportsSetupModal
        isOpen={isSetupModalOpen}
        catalog={catalog}
        preferences={preferences}
        onSavePreferences={onSavePreferences}
        onClose={() => setIsSetupModalOpen(false)}
      />

      {!onSelectGame && (
        <SportsGameDetailModal
          game={games.find((g) => g.id === internalSelectedGameId) ?? null}
          onClose={() => setInternalSelectedGameId(null)}
          userServices={userServicesSet}
          trackedTeams={trackedTeamsSet}
          onToggleTrackTeam={(teamId) => void handleToggleTeam(teamId)}
          onToggleService={(serviceId) => void handleToggleService(serviceId)}
          onRefreshScores={onRefreshSchedule}
          isRefreshing={loading}
        />
      )}
    </div>
  );
});
