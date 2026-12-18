import { memo, useState } from "react";
import { useSpoilerContext } from "../context/SpoilerContext";
import type { ContinueWatchingItem, MediaItem } from "../types";
import { formatPosterUrl } from "../utils/mediaUtils";
import {
  canShowTvArtwork,
  formatSeasonEpisodeLabel,
  formatSeriesStatusLabel,
} from "../utils/spoilerPolicy";
import { SpoilerSafeArtwork } from "./SpoilerSafeArtwork";

interface Props {
  onSelectShow: (item: MediaItem) => void;
}

export const ContinueWatchingSection = memo(function ContinueWatchingSection({ onSelectShow }: Props) {
  const spoiler = useSpoilerContext();
  const [actionError, setActionError] = useState<string | null>(null);
  if (!spoiler || spoiler.continueWatching.length === 0) {
    return null;
  }

  const handleQuickMarkWatched = async (item: ContinueWatchingItem) => {
    const nextEp = item.progress.next_episode;
    if (!nextEp || spoiler.mutatingShowIds[item.tmdb_id]) return;
    setActionError(null);
    try {
      await spoiler.markEpisodeStatus(item.tmdb_id, {
        season_number: nextEp.season_number,
        episode_number: nextEp.episode_number,
        status: "watched",
        series_title: item.title,
      });
    } catch (err: any) {
      setActionError(err?.message || "Could not update episode progress.");
    }
  };

  const handleUndo = async (tmdbId: number) => {
    setActionError(null);
    try {
      await spoiler.undoLastProgressChange(tmdbId);
    } catch (err: any) {
      setActionError(err?.message || "Could not undo progress change.");
    }
  };

  return (
    <section className="continue-watching-section" aria-label="Continue Watching">
      <div className="continue-watching-header">
        <div>
          <h3 className="continue-watching-heading">Continue Watching</h3>
          <p className="continue-watching-subtext">
            Your active TV series with spoiler-protected episode progress.
          </p>
        </div>
      </div>

      {actionError ? (
        <p className="episodes-error-msg" role="alert">
          {actionError}
        </p>
      ) : null}

      <div className="continue-watching-rail">
        {spoiler.continueWatching.map((item) => {
          const policy = spoiler.getEffectivePolicy(item.tmdb_id);
          const showArtwork = canShowTvArtwork(policy, item.progress, item.artwork_protected);
          const posterUrl = formatPosterUrl(item.poster_url || item.poster_path, "w185");
          const nextEp = item.progress.next_episode;
          const overall = item.progress.overall_progress;
          const isMutating = Boolean(spoiler.mutatingShowIds[item.tmdb_id]);
          const undoEntry = spoiler.undoByTmdbId[item.tmdb_id];

          return (
            <article className="continue-watching-card" key={item.tmdb_id}>
              <button
                type="button"
                className="continue-watching-card-main"
                onClick={() =>
                  onSelectShow({
                    id: item.tmdb_id,
                    media_type: "tv",
                    title: item.title,
                    poster_url: posterUrl,
                    poster_path: item.poster_path ?? null,
                    artwork_protected: !showArtwork,
                  })
                }
              >
                <div className="continue-watching-thumb">
                  {posterUrl ? (
                    <img src={posterUrl} alt={`Poster for ${item.title}`} loading="lazy" />
                  ) : (
                    <SpoilerSafeArtwork label={item.title} variant="compact" />
                  )}
                </div>
                <div className="continue-watching-info">
                  <div className="continue-watching-badges">
                    <span className={`progress-status-chip status-${item.progress.status}`}>
                      {formatSeriesStatusLabel(item.progress.status)}
                    </span>
                  </div>
                  <h4 className="continue-watching-title">{item.title}</h4>
                  <div className="continue-watching-next">
                    {nextEp
                      ? formatSeasonEpisodeLabel(nextEp.season_number, nextEp.episode_number)
                      : item.progress.status === "completed"
                      ? "Series complete"
                      : item.progress.status === "on_hold"
                      ? "On hold"
                      : "All caught up"}
                  </div>
                  <div className="continue-watching-progress-row">
                    <div className="progress-bar-track" aria-hidden="true">
                      <div
                        className="progress-bar-fill"
                        style={{ width: `${overall.percent_released}%` }}
                      />
                    </div>
                    <span className="continue-watching-count">
                      {overall.watched_episodes}/{overall.released_episodes} eps
                    </span>
                  </div>
                </div>
              </button>

              <div className="continue-watching-actions">
                {nextEp && item.progress.status !== "on_hold" ? (
                  <button
                    type="button"
                    className="pill-button primary continue-watching-mark-btn"
                    disabled={isMutating}
                    onClick={() => void handleQuickMarkWatched(item)}
                  >
                    {isMutating ? "Saving…" : `Mark S${nextEp.season_number}E${nextEp.episode_number} Watched`}
                  </button>
                ) : null}
                {undoEntry ? (
                  <button
                    type="button"
                    className="pill-button secondary"
                    disabled={isMutating}
                    onClick={() => void handleUndo(item.tmdb_id)}
                  >
                    Undo
                  </button>
                ) : null}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
});
