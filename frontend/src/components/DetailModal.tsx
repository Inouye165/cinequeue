import { useEffect, useRef, useState } from "react";
import type { MediaDetails, Trailer } from "../types";
import { StarRating } from "./StarRating";
import { formatPosterUrl } from "../utils/mediaUtils";
import { launchStreamUrl, resolveMediaPlayTarget } from "../utils/streamingLauncher";
import { useSpoilerContext } from "../context/SpoilerContext";
import {
  canShowTvArtwork,
  canShowTvOverview,
  isEpisodeWatchedInProgress,
  resolveEffectivePolicy,
} from "../utils/spoilerPolicy";
import { EpisodesViewer } from "./EpisodesViewer";
import { SeriesProgressSection } from "./SeriesProgressSection";
import { SpoilerSafeArtwork } from "./SpoilerSafeArtwork";

interface Props {
  details: MediaDetails;
  isOnQueue: boolean;
  isToWatch?: boolean;
  isFollowing: boolean;
  isOwned: boolean;
  ownedFormat: "electronic" | "cloud" | "hard_copy" | null;
  watchFreeStreaming: boolean;
  watchOnSaleBuy: boolean;
  userRating?: number | null;
  onClose: () => void;
  onAdd: () => void;
  onRemove: () => void;
  onRate?: (rating: number) => void;
  onUpdateOwned: (item: MediaDetails, isOwned: boolean, format?: "electronic" | "cloud" | "hard_copy") => void;
  onMoveToWatch?: () => void;
  onMoveToFollowing: () => void;
  onMoveToQueue: () => void;
  onUpdateWatchOptions: (watchFreeStreaming: boolean, watchOnSaleBuy: boolean) => void;
  userServices?: Set<string>;
  isCloudActive?: boolean;
  onSignIn?: () => void;
}

const TRAILER_KEY_RE = /^[A-Za-z0-9_-]{6,20}$/;

export function toSafeHttpUrl(rawUrl?: string | null): string | null {
  if (!rawUrl) return null;
  const trimmed = rawUrl.trim();
  if (!trimmed || /["'()<>\s\r\n]/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
      return null;
    }
    return parsed.href;
  } catch {
    return null;
  }
}

export function isValidTrailerKey(key?: string | null): boolean {
  return Boolean(key && TRAILER_KEY_RE.test(key.trim()));
}

function TrailerPlayer({ trailer }: { trailer: Trailer }) {
  const [isExpanded, setIsExpanded] = useState(false);
  if (!isValidTrailerKey(trailer.key)) {
    return null;
  }
  const safeKey = encodeURIComponent(trailer.key.trim());

  return (
    <div
      className={`trailer-card ${isExpanded ? "expanded" : ""}`}
      onClick={() => !isExpanded && setIsExpanded(true)}
    >
      {isExpanded ? (
        <div className="trailer-player-wrapper">
          <button
            className="trailer-collapse-btn"
            onClick={(e) => {
              e.stopPropagation();
              setIsExpanded(false);
            }}
          >
            <svg
              width="12"
              height="12"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <line x1="18" y1="6" x2="6" y2="18"></line>
              <line x1="6" y1="6" x2="18" y2="18"></line>
            </svg>
            Collapse
          </button>
          <iframe
            src={`https://www.youtube-nocookie.com/embed/${safeKey}?autoplay=1&rel=0`}
            title="Official trailer"
            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
            allowFullScreen
            referrerPolicy="strict-origin-when-cross-origin"
          />
        </div>
      ) : (
        <div
          className="trailer-thumbnail-wrapper"
          style={{ backgroundImage: `url(https://img.youtube.com/vi/${safeKey}/hqdefault.jpg)` }}
        >
          <div className="trailer-play-btn" />
          <div className="trailer-title">{trailer.name}</div>
        </div>
      )}
    </div>
  );
}

export function DetailModal({
  details,
  isOnQueue,
  isToWatch = false,
  isFollowing,
  isOwned,
  ownedFormat,
  watchFreeStreaming,
  watchOnSaleBuy,
  userRating,
  onClose,
  onAdd,
  onRemove,
  onRate,
  onUpdateOwned,
  onMoveToWatch,
  onMoveToFollowing,
  onMoveToQueue,
  onUpdateWatchOptions,
  userServices,
  isCloudActive,
  onSignIn,
}: Props) {
  const providers = details.watch_providers?.categories ?? {};
  const playTarget = resolveMediaPlayTarget(details, userServices);
  const releaseInfo = details.release_info as Record<string, string | number | null | undefined>;
  const touchStartYRef = useRef<number | null>(null);
  const [dragOffsetY, setDragOffsetY] = useState(0);
  const [showEpisodes, setShowEpisodes] = useState(false);
  const episodesSectionRef = useRef<HTMLDivElement | null>(null);

  const spoiler = useSpoilerContext();
  const isTv = details.media_type === "tv";
  const tvProgress = isTv ? spoiler?.getSeriesProgress(details.id) : undefined;
  const tvPolicy = isTv
    ? spoiler
      ? spoiler.getEffectivePolicy(details.id)
      : resolveEffectivePolicy(null, "default", details.spoiler_protection)
    : null;
  const showTvArtwork = !isTv || (tvPolicy ? canShowTvArtwork(tvPolicy, tvProgress, details.artwork_protected) : false);
  const showTvOverview = !isTv || (tvPolicy ? canShowTvOverview(tvPolicy, tvProgress, details.overview_protected) : false);
  const showTvCastChanges = !isTv || Boolean(!tvPolicy?.active || !tvPolicy.hide_future_cast || tvProgress?.is_series_completed);
  const showTvTrailers = !isTv || Boolean(!tvPolicy?.active || !tvPolicy.hide_future_season_artwork || tvProgress?.is_series_completed);
  const showTvReviewsNews = !isTv || Boolean(!tvPolicy?.active || !tvPolicy.hide_future_summaries || tvProgress?.is_series_completed);
  const safeBackdropUrl = showTvArtwork ? toSafeHttpUrl(details.backdrop_url) : null;
  const safePosterUrl = formatPosterUrl(details.poster_url || details.poster_path, "w342");

  const nextEpObj = releaseInfo.next_episode as { name?: string; season?: number; season_number?: number; episode?: number; episode_number?: number; days_label?: string } | undefined;
  const nextEpSeason = nextEpObj?.season_number ?? nextEpObj?.season;
  const nextEpNum = nextEpObj?.episode_number ?? nextEpObj?.episode;
  const nextEpWatched = Boolean(
    nextEpSeason !== undefined &&
      nextEpNum !== undefined &&
      isEpisodeWatchedInProgress(tvProgress, Number(nextEpSeason), Number(nextEpNum))
  );
  const safeNextEpName =
    nextEpObj && (!isTv || !tvPolicy?.active || !tvPolicy.hide_unwatched_titles || nextEpWatched)
      ? nextEpObj.name
      : nextEpNum
      ? `Episode ${nextEpNum}`
      : "Upcoming Episode";

  useEffect(() => {
    setShowEpisodes(false);
  }, [details.id, details.media_type]);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      }
    };
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [onClose]);

  const handleTouchStart = (e: React.TouchEvent) => {
    if (e.touches.length === 1) {
      touchStartYRef.current = e.touches[0].clientY;
    }
  };

  const handleTouchMove = (e: React.TouchEvent) => {
    if (touchStartYRef.current === null) return;
    const deltaY = e.touches[0].clientY - touchStartYRef.current;
    if (deltaY > 0) {
      setDragOffsetY(Math.min(deltaY, 180));
    }
  };

  const handleTouchEnd = () => {
    if (dragOffsetY > 72) {
      setDragOffsetY(0);
      touchStartYRef.current = null;
      onClose();
      return;
    }
    setDragOffsetY(0);
    touchStartYRef.current = null;
  };

  const handleFormatChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    onUpdateOwned(details, true, e.target.value as any);
  };

  return (
    <div className="detail-overlay" onClick={onClose}>
      <div
        className="detail-panel"
        role="dialog"
        aria-modal="true"
        aria-label={`${details.title} details`}
        onClick={(e) => e.stopPropagation()}
        style={dragOffsetY > 0 ? { transform: `translateY(${dragOffsetY}px)`, transition: "none" } : undefined}
      >
        <div
          className="detail-sheet-topbar"
          onTouchStart={handleTouchStart}
          onTouchMove={handleTouchMove}
          onTouchEnd={handleTouchEnd}
        >
          <div className="mobile-sheet-handle" aria-hidden="true" />
          <button
            type="button"
            className="icon-button close-button"
            onClick={onClose}
            aria-label="Close details"
          >
            <svg
              className="close-button-icon"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.5"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
            <span className="close-button-text">Close</span>
          </button>
        </div>
        <div
          className="detail-hero"
          style={
            safeBackdropUrl
              ? { backgroundImage: `url(${safeBackdropUrl})` }
              : undefined
          }
        >
          <div className="detail-hero-content">
            {safePosterUrl ? (
              <img src={safePosterUrl} alt="" />
            ) : isTv && !showTvArtwork ? (
              <SpoilerSafeArtwork variant="poster" label={details.title} className="detail-poster-protected" />
            ) : null}
            <div>
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 }}>
                <p style={{ margin: 0, fontSize: "0.82rem", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--text-muted)" }}>
                  {details.media_type === "tv" ? "TV Series" : "Movie"}
                </p>
                {isOwned && (
                  <span className="badge-owned" style={{ position: "static", boxShadow: "none" }}>
                    Owned
                  </span>
                )}
                {!isOwned && isToWatch && (
                  <span className="badge-to-watch" style={{ position: "static", boxShadow: "none" }}>
                    ▶ To Watch
                  </span>
                )}
                {!isOwned && isFollowing && (
                  <span className="badge-monitoring" style={{ position: "static", boxShadow: "none", background: "var(--accent)", color: "#0b0d12" }}>
                    Monitoring
                  </span>
                )}
                {!isOwned && (isOnQueue || isFollowing) && watchFreeStreaming && details.watch_providers?.is_free_streaming && (
                  <span className="badge-alert-active free-streaming" style={{ position: "static", boxShadow: "none", background: "var(--success)", color: "#0b0d12", padding: "4px 8px", borderRadius: "4px", fontSize: "0.75rem", fontWeight: "bold" }}>
                    🎉 Free to Stream
                  </span>
                )}
                {!isOwned && (isOnQueue || isFollowing) && watchOnSaleBuy && details.watch_providers?.is_on_sale && (
                  <span className="badge-alert-active buy-sale" style={{ position: "static", boxShadow: "none", background: "var(--danger)", color: "#fff", padding: "4px 8px", borderRadius: "4px", fontSize: "0.75rem", fontWeight: "bold" }}>
                    🔥 On Sale: {details.watch_providers.buy_current_price}
                  </span>
                )}
              </div>
              <h2>{details.title}</h2>
              {details.tagline && showTvOverview ? <p className="detail-tagline">{details.tagline}</p> : null}
              <div className="meta-row">
                {details.media_type === "tv" && details.next_season ? (
                  <div className="tv-seasons-info">
                    <span className="first-episode-date">First Episode: {details.release_date}</span>
                    <span className="next-season-date">
                      Next Season: {details.next_season.name} ({details.next_season.air_date})
                      {details.next_season.days_label && (
                        <span className="countdown" style={{ marginLeft: "6px" }}>
                          {details.next_season.days_label}
                        </span>
                      )}
                    </span>
                  </div>
                ) : (
                  <>
                    {details.days_label ? <span className="countdown">{details.days_label}</span> : null}
                    {details.release_date ? <span>{details.release_date}</span> : null}
                  </>
                )}
                {details.vote_average ? <span className="rating">★ {details.vote_average.toFixed(1)}</span> : null}
                {details.runtime_minutes ? <span>{details.runtime_minutes} min</span> : null}
              </div>
              <div className="chip-list" style={{ marginTop: 12 }}>
                {details.genres?.map((genre: string) => (
                  <span className="chip" key={genre}>
                    {genre}
                  </span>
                ))}
              </div>

              <div className="detail-rating-row" style={{ marginTop: 14, display: "flex", alignItems: "center", gap: 10 }}>
                <span style={{ fontSize: "0.9rem", color: "var(--text-muted)", fontWeight: 600 }}>Your Rating:</span>
                <StarRating
                  rating={details.user_rating !== undefined ? details.user_rating : userRating}
                  onRate={onRate}
                  size="md"
                />
              </div>
              
              <div className="detail-owned-section">
                <button
                  type="button"
                  className={`pill-button play-stream-btn ${playTarget.playable ? "is-playable" : "is-unavailable"}`}
                  disabled={!playTarget.playable}
                  onClick={() => launchStreamUrl(playTarget.url, playTarget.androidPackage)}
                  title={playTarget.reason}
                  aria-label={
                    playTarget.playable
                      ? `${playTarget.label} in new browser tab`
                      : `${details.title}: ${playTarget.reason}`
                  }
                >
                  {playTarget.label}
                </button>

                {details.media_type === "tv" && (
                  <button
                    type="button"
                    className={`pill-button ${showEpisodes ? "primary" : "secondary"} episodes-toggle-pill`}
                    aria-expanded={showEpisodes}
                    onClick={() => {
                      setShowEpisodes((prev) => {
                        const next = !prev;
                        if (next) {
                          requestAnimationFrame(() => {
                            episodesSectionRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
                          });
                        }
                        return next;
                      });
                    }}
                  >
                    📺 Episodes
                  </button>
                )}

                {/* Queue / Following buttons */}
                {!isOwned && (
                  <>
                    {isOnQueue && (
                      <>
                        {onMoveToWatch && (
                          <button type="button" className="pill-button primary" onClick={onMoveToWatch}>
                            ▶ Move to To Watch
                          </button>
                        )}
                        <button type="button" className="pill-button secondary" onClick={onMoveToFollowing}>
                          Monitor Alerts
                        </button>
                        <button type="button" className="pill-button danger" onClick={onRemove}>
                          Remove from queue
                        </button>
                      </>
                    )}
                    {isToWatch && (
                      <>
                        <button type="button" className="pill-button primary" onClick={onMoveToQueue}>
                          Move to Queue
                        </button>
                        <button type="button" className="pill-button secondary" onClick={onMoveToFollowing}>
                          Monitor Alerts
                        </button>
                        <button type="button" className="pill-button danger" onClick={onRemove}>
                          Remove from To Watch
                        </button>
                      </>
                    )}
                    {isFollowing && (
                      <>
                        {onMoveToWatch && (
                          <button type="button" className="pill-button primary" onClick={onMoveToWatch}>
                            ▶ Move to To Watch
                          </button>
                        )}
                        <button type="button" className="pill-button secondary" onClick={onMoveToQueue}>
                          Move to Queue
                        </button>
                        <button type="button" className="pill-button danger" onClick={onRemove}>
                          Remove from monitoring
                        </button>
                      </>
                    )}
                    {!isOnQueue && !isToWatch && !isFollowing && (
                      <>
                        <button type="button" className="pill-button primary" onClick={onAdd}>
                          Add to queue
                        </button>
                        {onMoveToWatch && (
                          <button type="button" className="pill-button secondary" onClick={onMoveToWatch}>
                            ▶ To Watch
                          </button>
                        )}
                      </>
                    )}
                  </>
                )}

                {/* Library controls */}
                {isOwned ? (
                  <div className="owned-controls">
                    <span style={{ fontSize: "0.85rem", color: "var(--text-muted)", fontWeight: 500 }}>Format:</span>
                    <select
                      value={ownedFormat || "electronic"}
                      onChange={handleFormatChange}
                      className="owned-select"
                    >
                      <option value="electronic">Electronic</option>
                      <option value="cloud">Cloud based</option>
                      <option value="hard_copy">Hard copy</option>
                    </select>
                    <button
                      type="button"
                      className="pill-button danger"
                      onClick={() => onUpdateOwned(details, false)}
                    >
                      Remove from library
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="pill-button success"
                    onClick={() => onUpdateOwned(details, true, "electronic")}
                  >
                    + Mark as Owned
                  </button>
                )}

                {toSafeHttpUrl(details.homepage) ? (
                  <a className="pill-button secondary" href={toSafeHttpUrl(details.homepage)!} target="_blank" rel="noopener noreferrer">
                    Official site
                  </a>
                ) : null}
              </div>
              
              {!isOwned && (isOnQueue || isToWatch || isFollowing) && (
                <div className="watch-alerts-container" style={{ marginTop: 20, padding: "12px 16px", background: "var(--bg-elevated)", borderRadius: "var(--radius)", border: "1px solid var(--border)" }}>
                  <span style={{ fontSize: "0.85rem", color: "var(--text-muted)", fontWeight: 600, display: "block", marginBottom: 8, textTransform: "uppercase", letterSpacing: "0.5px" }}>
                    Watch Alerts
                  </span>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 16 }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", fontSize: "0.9rem", userSelect: "none" }}>
                      <input
                        type="checkbox"
                        checked={watchFreeStreaming}
                        onChange={(e) => onUpdateWatchOptions(e.target.checked, watchOnSaleBuy)}
                        style={{ cursor: "pointer" }}
                      />
                      Watch for free streaming
                    </label>
                    <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", fontSize: "0.9rem", userSelect: "none" }}>
                      <input
                        type="checkbox"
                        checked={watchOnSaleBuy}
                        onChange={(e) => onUpdateWatchOptions(watchFreeStreaming, e.target.checked)}
                        style={{ cursor: "pointer" }}
                      />
                      Watch for buy sales
                    </label>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="detail-content">
          {isTv && (
            <SeriesProgressSection
              details={details}
              showEpisodesOpen={showEpisodes}
              onViewEpisodes={() => {
                setShowEpisodes((prev) => {
                  const next = !prev;
                  if (next) {
                    requestAnimationFrame(() => {
                      episodesSectionRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
                    });
                  }
                  return next;
                });
              }}
            />
          )}
          {details.media_type === "tv" && showEpisodes ? (
            <div ref={episodesSectionRef}>
              <EpisodesViewer
                tmdbId={details.id}
                showTitle={details.title}
                initialSeasons={details.seasons}
                isCloudActive={isCloudActive}
                onSignIn={onSignIn}
              />
            </div>
          ) : null}
          {showTvOverview && details.overview ? (
            <p>{details.overview}</p>
          ) : isTv && !showTvOverview ? (
            <p className="detail-spoiler-note">
              🛡 Series description is hidden while spoiler protection is on.
            </p>
          ) : null}

          {showTvCastChanges && details.cast_changes && (
            (details.cast_changes.written_out?.length > 0 || details.cast_changes.returning_with_new_actors?.length > 0)
          ) ? (
            <section className="panel" style={{ padding: "20px" }}>
              <h4 className="cast-changes-title">Season {details.cast_changes.next_season} Cast Changes</h4>
              <p className="cast-changes-subtitle">
                Comparing to Season {details.cast_changes.prev_season} main cast
              </p>
              
              {details.cast_changes.returning_with_new_actors?.length > 0 && (
                <div className="cast-changes-group">
                  <h5 className="cast-changes-group-title recast">Main Characters Returning with New Actors</h5>
                  <ul className="cast-changes-list">
                    {details.cast_changes.returning_with_new_actors.map((change, idx) => (
                      <li key={idx}>
                        <strong>{change.character}</strong>: formerly played by {change.old_actor}, now played by <strong>{change.new_actor}</strong>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {details.cast_changes.written_out?.length > 0 && (
                <div className="cast-changes-group">
                  <h5 className="cast-changes-group-title written-out">Main Characters Written Out of the Show</h5>
                  <ul className="cast-changes-list">
                    {details.cast_changes.written_out.map((change, idx) => (
                      <li key={idx}>
                        <strong>{change.character}</strong> (played by {change.actor})
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </section>
          ) : null}

          {showTvTrailers && details.trailers && details.trailers.length > 0 ? (
            <section className="panel" style={{ padding: "20px" }}>
              <h4 style={{ margin: "0 0 16px" }}>Official Trailer</h4>
              <div className="trailers-container">
                {details.trailers.map((trailer) => (
                  <TrailerPlayer key={trailer.key} trailer={trailer} />
                ))}
              </div>
            </section>
          ) : null}

          <div className="detail-grid">
            <section className="panel">
              <h4>Where to watch</h4>
              {providers.theatres?.length ? (
                <>
                  <strong>Theatres</strong>
                  <div className="provider-list">
                    {providers.theatres.map((p) => (
                      <span className="provider" key={p.name}>
                        {p.name}
                      </span>
                    ))}
                  </div>
                </>
              ) : null}
              {providers.streaming?.length || providers.free?.length ? (
                <>
                  {providers.streaming?.length ? (
                    <>
                      <strong>Streaming (Subscription)</strong>
                      <div className="provider-list">
                        {providers.streaming.map((p) => {
                          const logoUrl = toSafeHttpUrl(p.logo_url);
                          return (
                            <span className="provider" key={p.name}>
                              {logoUrl ? <img src={logoUrl} alt="" width={22} height={22} loading="lazy" decoding="async" /> : null}
                              {p.name}
                            </span>
                          );
                        })}
                      </div>
                    </>
                  ) : null}
                  {providers.free?.length ? (
                    <>
                      <strong>Streaming (Free / Ads)</strong>
                      <div className="provider-list">
                        {providers.free.map((p) => {
                          const logoUrl = toSafeHttpUrl(p.logo_url);
                          return (
                            <span className="provider" key={p.name}>
                              {logoUrl ? <img src={logoUrl} alt="" width={22} height={22} loading="lazy" decoding="async" /> : null}
                              {p.name}
                            </span>
                          );
                        })}
                      </div>
                    </>
                  ) : null}
                </>
              ) : (
                <>
                  <strong>Streaming</strong>
                  <p style={{ color: "var(--text-muted)", fontSize: "0.9rem", margin: "4px 0 12px" }}>
                    No subscription or free streaming options found in the US.
                  </p>
                </>
              )}
              {providers.rent?.length ? (
                <>
                  <strong>Rent</strong>
                  <div className="provider-list">
                    {providers.rent.map((p) => {
                      const logoUrl = toSafeHttpUrl(p.logo_url);
                      return (
                        <span className="provider" key={p.name}>
                          {logoUrl ? <img src={logoUrl} alt="" /> : null}
                          {p.name}
                        </span>
                      );
                    })}
                  </div>
                </>
              ) : null}
              {providers.buy?.length ? (
                <>
                  <strong>Buy</strong>
                  <div className="provider-list">
                    {providers.buy.map((p) => {
                      const logoUrl = toSafeHttpUrl(p.logo_url);
                      return (
                        <span className="provider" key={p.name}>
                          {logoUrl ? <img src={logoUrl} alt="" /> : null}
                          {p.name}
                          {p.current_price ? (
                            <span style={{ fontSize: "0.8rem", marginLeft: "4px", color: p.is_on_sale ? "var(--danger)" : "var(--text-muted)", fontWeight: p.is_on_sale ? "bold" : "normal" }}>
                              ({p.is_on_sale ? <span style={{ textDecoration: "line-through", marginRight: "4px", color: "var(--text-muted)", fontWeight: "normal" }}>{p.original_price}</span> : null}
                              {p.current_price})
                            </span>
                          ) : null}
                        </span>
                      );
                    })}
                  </div>
                </>
              ) : null}
              {!providers.streaming?.length &&
              !providers.free?.length &&
              !providers.rent?.length &&
              !providers.buy?.length &&
              !providers.theatres?.length ? (
                <p>No US provider data yet.</p>
              ) : null}
              {toSafeHttpUrl(details.watch_providers?.link) ? (
                <p>
                  <a href={toSafeHttpUrl(details.watch_providers?.link)!} target="_blank" rel="noopener noreferrer">
                    View all options on JustWatch
                  </a>
                </p>
              ) : null}
            </section>

            <section className="panel">
              <h4>Release timing</h4>
              {details.media_type === "movie" ? (
                <div className="meta-row">
                  {releaseInfo.theatrical ? (
                    <span>Theatrical: {String(releaseInfo.theatrical)}</span>
                  ) : null}
                  {releaseInfo.digital ? <span>Digital: {String(releaseInfo.digital)}</span> : null}
                </div>
              ) : null}
              {details.media_type === "tv" && nextEpObj ? (
                <p>
                  Next episode: {safeNextEpName} (
                  {nextEpObj.days_label})
                </p>
              ) : null}
              <p className="countdown">{details.days_label}</p>
            </section>
          </div>

          <section className="panel">
            <h4>Reviews</h4>
            {!showTvReviewsNews ? (
              <p className="detail-spoiler-note">🛡 Reviews are hidden while spoiler protection is on.</p>
            ) : details.reviews.length ? (
              details.reviews.map((review) => (
                <article className="review" key={`${review.author}-${review.created_at}`}>
                  <strong>
                    {review.author}
                    {review.rating ? ` · ${review.rating}/10` : ""}
                  </strong>
                  <p>{review.content.slice(0, 320)}{review.content.length > 320 ? "…" : ""}</p>
                  {toSafeHttpUrl(review.url) ? (
                    <a href={toSafeHttpUrl(review.url)!} target="_blank" rel="noopener noreferrer">
                      Read full review
                    </a>
                  ) : null}
                </article>
              ))
            ) : (
              <p>No TMDB reviews yet.</p>
            )}
          </section>

          <section className="panel">
            <h4>Latest news</h4>
            {!showTvReviewsNews ? (
              <p className="detail-spoiler-note">🛡 News headlines are hidden while spoiler protection is on.</p>
            ) : details.news.length ? (
              details.news.map((article) => {
                const safeArticleUrl = toSafeHttpUrl(article.url);
                return (
                  <div className="news-item" key={article.url}>
                    {safeArticleUrl ? (
                      <a href={safeArticleUrl} target="_blank" rel="noopener noreferrer">
                        <strong>{article.title}</strong>
                      </a>
                    ) : (
                      <strong>{article.title}</strong>
                    )}
                    <div className="meta-row">
                      {article.source ? <span>{article.source}</span> : null}
                      {article.published ? <span>{article.published}</span> : null}
                    </div>
                  </div>
                );
              })
            ) : (
              <p>No recent headlines found.</p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
