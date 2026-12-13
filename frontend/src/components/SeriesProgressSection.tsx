import { useEffect, useMemo, useRef, useState } from "react";
import type {
  EffectiveSpoilerPolicy,
  MediaDetails,
  TvEpisodeCoord,
  TvSeriesOverride,
  TvSeriesProgress,
} from "../types";
import { useSpoilerContext } from "../context/SpoilerContext";
import { formatSeriesStatusLabel } from "../utils/spoilerPolicy";

interface Props {
  details: MediaDetails;
  onViewEpisodes: () => void;
  showEpisodesOpen: boolean;
}

function buildEpisodeNumbersForSeason(
  details: MediaDetails,
  progress: TvSeriesProgress | undefined,
  seasonNumber: number
): number[] {
  const fromProgress = progress?.season_progress?.find((s) => s.season_number === seasonNumber);
  const fromDetails = details.seasons?.find((s) => s.season_number === seasonNumber);
  const count = fromProgress?.released_episodes || fromProgress?.total_episodes || fromDetails?.episode_count || 1;
  const safeCount = Math.max(1, Math.min(count, 500));
  return Array.from({ length: safeCount }, (_, i) => i + 1);
}

function computePreviewNextEpisode(
  regularSeasons: Array<{ season_number: number; episode_count: number }>,
  finishedSeason: number,
  finishedEpisode: number
): TvEpisodeCoord | null {
  const currentSeason = regularSeasons.find((s) => s.season_number === finishedSeason);
  if (currentSeason && finishedEpisode < currentSeason.episode_count) {
    return { season_number: finishedSeason, episode_number: finishedEpisode + 1 };
  }
  const nextSeason = regularSeasons.find((s) => s.season_number > finishedSeason && s.episode_count > 0);
  if (nextSeason) {
    return { season_number: nextSeason.season_number, episode_number: 1 };
  }
  return null;
}

export function SeriesProgressSection({ details, onViewEpisodes, showEpisodesOpen }: Props) {
  const spoiler = useSpoilerContext();
  const tmdbId = details.id;

  const progress = spoiler?.getSeriesProgress(tmdbId);
  const isMutating = Boolean(spoiler?.mutatingShowIds[tmdbId]);
  const undoEntry = spoiler?.undoByTmdbId[tmdbId];
  const policy: EffectiveSpoilerPolicy = spoiler
    ? spoiler.getEffectivePolicy(tmdbId)
    : {
        active: true,
        hide_unwatched_images: true,
        hide_unwatched_titles: true,
        hide_future_summaries: true,
        hide_future_season_artwork: true,
        hide_future_cast: true,
        protect_ai_content: true,
        series_override: "default",
      };

  const regularSeasons = useMemo(() => {
    if (progress?.season_progress?.length) {
      return progress.season_progress
        .filter((s) => s.season_number > 0)
        .map((s) => ({
          season_number: s.season_number,
          name: s.name || `Season ${s.season_number}`,
          episode_count: Math.max(s.released_episodes || s.total_episodes || 0, 1),
        }));
    }
    return (details.seasons ?? [])
      .filter((s) => (s.season_number ?? 0) > 0)
      .sort((a, b) => (a.season_number ?? 0) - (b.season_number ?? 0))
      .map((s) => ({
        season_number: s.season_number as number,
        name: s.name || `Season ${s.season_number}`,
        episode_count: Math.max(s.episode_count ?? 1, 1),
      }));
  }, [details.seasons, progress?.season_progress]);

  const [editingSetup, setEditingSetup] = useState(false);
  const [setupMode, setSetupMode] = useState<"beginning" | "midway" | "completed">("beginning");
  const [midwaySeason, setMidwaySeason] = useState<number>(regularSeasons[0]?.season_number ?? 1);
  const [midwayEpisode, setMidwayEpisode] = useState<number>(1);
  const [showProtectionMenu, setShowProtectionMenu] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const protectionMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!showProtectionMenu) return;
    const handleOutside = (e: MouseEvent) => {
      if (protectionMenuRef.current && !protectionMenuRef.current.contains(e.target as Node)) {
        setShowProtectionMenu(false);
      }
    };
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setShowProtectionMenu(false);
      }
    };
    document.addEventListener("mousedown", handleOutside);
    window.addEventListener("keydown", handleEsc, true);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      window.removeEventListener("keydown", handleEsc, true);
    };
  }, [showProtectionMenu]);

  useEffect(() => {
    setEditingSetup(false);
    setShowProtectionMenu(false);
    setErrorMsg(null);
    if (spoiler) {
      void spoiler.loadSeriesProgress(tmdbId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tmdbId]);

  useEffect(() => {
    if (regularSeasons.length > 0 && !regularSeasons.some((s) => s.season_number === midwaySeason)) {
      setMidwaySeason(regularSeasons[0].season_number);
      setMidwayEpisode(1);
    }
  }, [midwaySeason, regularSeasons]);

  const episodeOptions = useMemo(
    () => buildEpisodeNumbersForSeason(details, progress, midwaySeason),
    [details, midwaySeason, progress]
  );

  useEffect(() => {
    if (midwayEpisode > episodeOptions.length) {
      setMidwayEpisode(episodeOptions.length);
    }
  }, [episodeOptions.length, midwayEpisode]);

  const previewNext = useMemo(
    () => computePreviewNextEpisode(regularSeasons, midwaySeason, midwayEpisode),
    [midwayEpisode, midwaySeason, regularSeasons]
  );

  const seasonCount =
    regularSeasons.length || details.number_of_seasons || (details.release_info?.number_of_seasons as number) || 0;
  const episodeCount =
    progress?.overall_progress?.total_episodes ||
    details.number_of_episodes ||
    (details.release_info?.number_of_episodes as number) ||
    0;

  const isTracked = Boolean(
    progress?.tracking_initialized ||
      (progress?.watched_episodes && progress.watched_episodes.length > 0) ||
      (progress?.skipped_episodes && progress.skipped_episodes.length > 0)
  );
  const showSetupCard = !isTracked || editingSetup;

  const handleSaveSetup = async () => {
    if (!spoiler || isMutating) return;
    setErrorMsg(null);
    try {
      await spoiler.initializeSeriesProgress(tmdbId, {
        mode: setupMode,
        season_number: setupMode === "midway" ? midwaySeason : undefined,
        episode_number: setupMode === "midway" ? midwayEpisode : undefined,
        series_title: details.title,
      });
      setEditingSetup(false);
    } catch (err: any) {
      setErrorMsg(err?.message || "Could not save progress right now.");
    }
  };

  const handleMarkNextWatched = async () => {
    if (!spoiler || isMutating || !progress?.next_episode) return;
    setErrorMsg(null);
    try {
      await spoiler.markEpisodeStatus(tmdbId, {
        season_number: progress.next_episode.season_number,
        episode_number: progress.next_episode.episode_number,
        status: "watched",
        series_title: details.title,
      });
    } catch (err: any) {
      setErrorMsg(err?.message || "Could not mark episode watched.");
    }
  };

  const handleOverrideChange = async (override: TvSeriesOverride) => {
    if (!spoiler || isMutating) return;
    setErrorMsg(null);
    try {
      await spoiler.updateSeriesSettings(tmdbId, {
        spoiler_override: override,
        series_title: details.title,
      });
      setShowProtectionMenu(false);
    } catch (err: any) {
      setErrorMsg(err?.message || "Could not update spoiler protection preference.");
    }
  };

  const handleToggleOnHold = async () => {
    if (!spoiler || isMutating) return;
    setErrorMsg(null);
    try {
      await spoiler.updateSeriesSettings(tmdbId, {
        on_hold: !progress?.on_hold,
        series_title: details.title,
      });
    } catch (err: any) {
      setErrorMsg(err?.message || "Could not update series status.");
    }
  };

  const handleStartRewatch = async () => {
    if (!spoiler || isMutating) return;
    setErrorMsg(null);
    try {
      await spoiler.startSeriesRewatch(tmdbId);
    } catch (err: any) {
      setErrorMsg(err?.message || "Could not start rewatch.");
    }
  };

  const seasonProg = progress?.current_season_progress;
  const seasonWatched = seasonProg?.watched_episodes ?? 0;
  const seasonReleased = seasonProg?.released_episodes ?? 0;
  const seasonPercent = seasonReleased > 0 ? Math.min(100, Math.round((seasonWatched / seasonReleased) * 100)) : 0;

  return (
    <section className="panel series-progress-section" aria-label="My Progress">
      <div className="series-progress-topbar">
        <div>
          <div className="series-progress-title-row">
            <h4 className="series-progress-heading">My Progress</h4>
            {seasonCount > 0 || episodeCount > 0 ? (
              <span className="series-progress-counts">
                {seasonCount > 0 ? `${seasonCount} Season${seasonCount === 1 ? "" : "s"}` : ""}
                {seasonCount > 0 && episodeCount > 0 ? " · " : ""}
                {episodeCount > 0 ? `${episodeCount} Episode${episodeCount === 1 ? "" : "s"}` : ""}
              </span>
            ) : null}
          </div>
        </div>

        <div className="series-protection-control" ref={protectionMenuRef}>
          <button
            type="button"
            className={`spoiler-status-pill ${policy.active ? "is-protected" : "is-unprotected"}`}
            onClick={() => setShowProtectionMenu((prev) => !prev)}
            aria-expanded={showProtectionMenu}
          >
            <span aria-hidden="true">{policy.active ? "🛡" : "👁"}</span>
            {policy.active ? "Spoiler protection on" : "Spoiler protection off"}
          </button>

          {showProtectionMenu ? (
            <div className="spoiler-override-popover" role="region" aria-label="Series spoiler protection">
              <p className="spoiler-override-help">
                Choose spoiler protection for <strong>{details.title}</strong>:
              </p>
              <div className="spoiler-override-options">
                {(
                  [
                    { id: "default", label: "Use account default" },
                    { id: "on", label: "Protection on" },
                    { id: "off", label: "Protection off (show all)" },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    disabled={isMutating}
                    className={`pill-button ${policy.series_override === opt.id ? "primary" : "secondary"}`}
                    onClick={() => void handleOverrideChange(opt.id)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
              {policy.series_override === "off" ? (
                <p className="spoiler-override-warning">
                  Spoiler protection is turned off for this series. Future titles, images, and summaries are visible.
                </p>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {errorMsg ? (
        <p className="episodes-error-msg" role="alert">
          {errorMsg}
        </p>
      ) : null}

      {undoEntry ? (
        <div className="progress-undo-banner" role="status">
          <span>{undoEntry.label}</span>
          <div className="progress-undo-actions">
            <button
              type="button"
              className="pill-button secondary"
              disabled={isMutating}
              onClick={() => {
                setErrorMsg(null);
                void spoiler?.undoLastProgressChange(tmdbId).catch((err: any) => {
                  setErrorMsg(err?.message || "Could not undo progress change.");
                });
              }}
            >
              Undo
            </button>
            <button
              type="button"
              className="icon-button"
              aria-label="Dismiss undo"
              onClick={() => spoiler?.dismissUndo(tmdbId)}
            >
              ×
            </button>
          </div>
        </div>
      ) : null}

      {showSetupCard ? (
        <div className="progress-setup-card">
          <h5 className="progress-setup-heading">Where are you in this series?</h5>
          <div className="progress-setup-choices" role="radiogroup" aria-label="Where are you in this series?">
            <label className={`progress-choice-card ${setupMode === "beginning" ? "selected" : ""}`}>
              <input
                type="radio"
                name={`setup-mode-${tmdbId}`}
                checked={setupMode === "beginning"}
                onChange={() => setSetupMode("beginning")}
              />
              <div>
                <strong>Starting from the beginning</strong>
                <span>Start at Season 1, Episode 1 with full spoiler protection.</span>
              </div>
            </label>

            <label className={`progress-choice-card ${setupMode === "midway" ? "selected" : ""}`}>
              <input
                type="radio"
                name={`setup-mode-${tmdbId}`}
                checked={setupMode === "midway"}
                onChange={() => setSetupMode("midway")}
              />
              <div>
                <strong>I&apos;m already watching</strong>
                <span>Jump right to where you left off without marking episodes one by one.</span>
              </div>
            </label>

            <label className={`progress-choice-card ${setupMode === "completed" ? "selected" : ""}`}>
              <input
                type="radio"
                name={`setup-mode-${tmdbId}`}
                checked={setupMode === "completed"}
                onChange={() => setSetupMode("completed")}
              />
              <div>
                <strong>I&apos;ve watched everything</strong>
                <span>Marks all currently released episodes as watched.</span>
              </div>
            </label>
          </div>

          {setupMode === "midway" && regularSeasons.length > 0 ? (
            <div className="progress-midway-picker">
              <div className="progress-midway-label">Last episode you finished</div>
              <div className="progress-midway-selects">
                <label>
                  <span>Season</span>
                  <select
                    aria-label="Last finished season"
                    value={midwaySeason}
                    onChange={(e) => {
                      setMidwaySeason(Number(e.target.value));
                      setMidwayEpisode(1);
                    }}
                  >
                    {regularSeasons.map((s) => (
                      <option key={s.season_number} value={s.season_number}>
                        Season {s.season_number}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <span>Episode</span>
                  <select
                    aria-label="Last finished episode"
                    value={midwayEpisode}
                    onChange={(e) => setMidwayEpisode(Number(e.target.value))}
                  >
                    {episodeOptions.map((epNum) => (
                      <option key={epNum} value={epNum}>
                        Episode {epNum}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <p className="progress-midway-preview" role="status">
                {previewNext
                  ? `Your next episode is Season ${previewNext.season_number}, Episode ${previewNext.episode_number}.`
                  : "You've finished all currently listed episodes."}
              </p>
            </div>
          ) : null}

          <div className="progress-setup-actions">
            <button
              type="button"
              className="pill-button primary"
              disabled={isMutating}
              onClick={() => void handleSaveSetup()}
            >
              {isMutating ? "Saving…" : "Save progress"}
            </button>
            {editingSetup ? (
              <button
                type="button"
                className="pill-button secondary"
                onClick={() => setEditingSetup(false)}
              >
                Cancel
              </button>
            ) : null}
            <button type="button" className="pill-button secondary" onClick={onViewEpisodes}>
              {showEpisodesOpen ? "Hide episodes" : "View episodes"}
            </button>
          </div>
        </div>
      ) : (
        <div className="progress-active-card">
          <div className="progress-active-header">
            <div>
              <span className={`progress-kicker status-${progress?.status ?? "watching"}`}>
                {progress?.next_episode ? "UP NEXT" : formatSeriesStatusLabel(progress?.status).toUpperCase()}
              </span>
              {progress?.next_episode ? (
                <div className="progress-up-next-title">
                  Season {progress.next_episode.season_number} · Episode {progress.next_episode.episode_number}
                </div>
              ) : progress?.status === "completed" ? (
                <div className="progress-up-next-title">Series Completed</div>
              ) : progress?.status === "on_hold" ? (
                <div className="progress-up-next-title">Series On Hold</div>
              ) : (
                <div className="progress-up-next-title">All released episodes watched</div>
              )}
            </div>
            <span className={`progress-status-chip status-${progress?.status ?? "watching"}`}>
              {formatSeriesStatusLabel(progress?.status)}
            </span>
          </div>

          {seasonProg ? (
            <div className="progress-bar-block">
              <div className="progress-bar-track" aria-hidden="true">
                <div className="progress-bar-fill" style={{ width: `${seasonPercent}%` }} />
              </div>
              <div className="progress-bar-caption">
                {seasonWatched} of {seasonReleased} episode{seasonReleased === 1 ? "" : "s"} watched this season
                {progress?.overall_progress?.released_episodes
                  ? ` · ${progress.overall_progress.watched_episodes} of ${progress.overall_progress.released_episodes} overall`
                  : ""}
              </div>
            </div>
          ) : null}

          <div className="progress-active-actions">
            {progress?.next_episode && !progress.on_hold ? (
              <button
                type="button"
                className="pill-button primary"
                disabled={isMutating}
                onClick={() => void handleMarkNextWatched()}
              >
                {isMutating
                  ? "Updating…"
                  : `Mark Episode ${progress.next_episode.episode_number} Watched`}
              </button>
            ) : null}
            <button
              type="button"
              className="pill-button secondary"
              onClick={() => setEditingSetup(true)}
            >
              Change my progress
            </button>
            <button type="button" className="pill-button secondary" onClick={onViewEpisodes}>
              {showEpisodesOpen ? "Hide episodes" : "View episodes"}
            </button>
            <button
              type="button"
              className="pill-button secondary"
              disabled={isMutating}
              onClick={() => void handleToggleOnHold()}
            >
              {progress?.on_hold ? "Resume watching" : "Put on hold"}
            </button>
            {progress && progress.overall_progress.watched_episodes > 0 ? (
              <button
                type="button"
                className="pill-button secondary"
                disabled={isMutating}
                onClick={() => void handleStartRewatch()}
              >
                Start rewatch{progress.rewatch_count > 0 ? ` (#${progress.rewatch_count + 1})` : ""}
              </button>
            ) : null}
          </div>
        </div>
      )}
    </section>
  );
}
