import { memo, useState, useRef, useEffect } from "react";
import type { MediaItem, WatchlistItem } from "../types";
import { StarRating } from "./StarRating";
import { formatPosterUrl } from "../utils/mediaUtils";
import { buildQueueAvailabilityStatus } from "../utils/queueStatusUtils";
import { launchStreamUrl, resolveMediaPlayTarget } from "../utils/streamingLauncher";
import { useSpoilerContext } from "../context/SpoilerContext";
import { canShowTvArtwork, canShowTvOverview, resolveEffectivePolicy } from "../utils/spoilerPolicy";
import { SpoilerSafeArtwork } from "./SpoilerSafeArtwork";

interface Props {
  item: MediaItem;
  onOpen: (item: MediaItem) => void;
  onAdd?: (item: MediaItem) => void;
  onRemove?: (item: MediaItem) => void;
  onRate?: (item: MediaItem, rating: number) => void;
  userRating?: number | null;
  isOnWatchlist?: boolean;
  isOnQueue?: boolean;
  isToWatch?: boolean;
  isFollowing?: boolean;
  isOwned?: boolean;
  ownedFormat?: "electronic" | "cloud" | "hard_copy" | null;
  onMoveToWatch?: (item: MediaItem) => void;
  onMoveToFollowing?: (item: MediaItem) => void;
  onMoveToQueue?: (item: MediaItem) => void;
  onDragStartItem?: (item: MediaItem) => void;
  onDragEndItem?: () => void;
  userServices?: Set<string>;
  eager?: boolean;
  showArtwork?: boolean;
  showOverview?: boolean;
}

function formatFormat(format?: string | null) {
  if (format === "electronic") return "Electronic";
  if (format === "cloud") return "Cloud";
  if (format === "hard_copy") return "Hard Copy";
  return "Owned";
}

function getStateIcon(state: string): string {
  switch (state) {
    case "available":
      return "✓";
    case "releasing_today":
      return "●";
    default:
      return "•";
  }
}

export const MediaCardBase = memo(function MediaCardBase({
  item,
  onOpen,
  onAdd,
  onRemove,
  onRate,
  userRating,
  isOnQueue,
  isToWatch,
  isFollowing,
  isOwned,
  ownedFormat,
  onMoveToWatch,
  onMoveToFollowing,
  onMoveToQueue,
  onDragStartItem,
  onDragEndItem,
  userServices,
  eager = false,
  showArtwork: showArtworkProp,
  showOverview: showOverviewProp,
}: Props) {
  const [imageError, setImageError] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  const watchItem = item as WatchlistItem;
  const isTv = item.media_type === "tv";
  const fallbackPolicy = isTv ? resolveEffectivePolicy(null, "default", item.spoiler_protection) : null;
  const showArtwork =
    showArtworkProp !== undefined
      ? showArtworkProp
      : !isTv || (fallbackPolicy ? canShowTvArtwork(fallbackPolicy, undefined, item.artwork_protected) : false);
  const showOverview =
    showOverviewProp !== undefined
      ? showOverviewProp
      : !isTv || (fallbackPolicy ? canShowTvOverview(fallbackPolicy, undefined, item.overview_protected) : false);

  const rawPoster = item.poster_url || watchItem.poster_path;
  const posterUrl = formatPosterUrl(rawPoster);

  const status = buildQueueAvailabilityStatus(item);
  const playTarget = resolveMediaPlayTarget(item, userServices);

  // Close overflow menu on outside click or Escape
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenuOpen(false);
      }
    }
    if (menuOpen) {
      document.addEventListener("mousedown", handleClickOutside);
      document.addEventListener("keydown", handleKeyDown);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen]);

  const yearStr = item.release_date ? item.release_date.slice(0, 4) : null;
  const mediaTypeLabel = item.media_type === "tv" ? "TV series" : "Movie";
  const seasonStr = status.seasonNumber ? `Season ${status.seasonNumber}` : null;
  const metaText = [mediaTypeLabel, seasonStr || yearStr].filter(Boolean).join(" · ");

  const canDrag = Boolean(onDragStartItem);

  return (
    <article
      className={`media-card ${isDragging ? "is-dragging" : ""} ${canDrag ? "is-draggable" : ""}`}
      aria-label={`${item.title}, ${status.accessibilityLabel}`}
      draggable={canDrag}
      onDragStart={
        canDrag
          ? (e) => {
              setIsDragging(true);
              try {
                e.dataTransfer.setData("application/x-cinequeue-item", JSON.stringify(item));
                e.dataTransfer.effectAllowed = "move";
              } catch {
                // Ignore dataTransfer errors in restricted environments
              }
              onDragStartItem?.(item);
            }
          : undefined
      }
      onDragEnd={
        canDrag
          ? () => {
              setIsDragging(false);
              onDragEndItem?.();
            }
          : undefined
      }
    >
      {/* 1. Poster Area */}
      <button
        className="card-hit"
        onClick={() => onOpen(item)}
        aria-label={`Open details for ${item.title}`}
      >
        <div className="poster-wrap">
          {posterUrl && !imageError ? (
            <img
              src={posterUrl}
              alt={`Poster for ${item.title}`}
              loading={eager ? "eager" : "lazy"}
              decoding="async"
              fetchPriority={eager ? "high" : undefined}
              draggable={false}
              onError={() => setImageError(true)}
            />
          ) : isTv && !showArtwork ? (
            <SpoilerSafeArtwork variant="poster" label={item.title} />
          ) : (
            <div className="poster-placeholder" aria-label={`Poster unavailable for ${item.title}`}>
              <div className="placeholder-icon" aria-hidden="true">🎬</div>
              <span className="placeholder-title">{item.title}</span>
            </div>
          )}
          <span className="badge">{item.media_type === "tv" ? "TV" : "Movie"}</span>
          {isOwned && (
            <span className="badge-owned" title={formatFormat(ownedFormat)}>
              {formatFormat(ownedFormat)}
            </span>
          )}
          {!isOwned && isToWatch && (
            <span className="badge-to-watch" title="Tagged To Watch">
              ▶ To Watch
            </span>
          )}
        </div>
      </button>

      {/* 2. Content Area */}
      <div className="card-body">
        {/* Single Authoritative Availability Section Directly Below Poster */}
        <div className={`availability-block state-${status.state}`} aria-label={status.accessibilityLabel}>
          <div className="availability-primary">
            <span className="status-state-icon" aria-hidden="true">
              {getStateIcon(status.state)}
            </span>
            <span className="status-primary-text">{status.primaryText}</span>
          </div>
          {status.secondaryText && (
            <div className="availability-secondary">{status.secondaryText}</div>
          )}
        </div>

        {/* 3. Title */}
        <h3 title={item.title} className="card-title" onClick={() => onOpen(item)}>
          {item.title}
        </h3>

        {/* 4. Metadata Row */}
        <div className="card-meta-row">
          <span className="meta-info">{metaText}</span>
          {item.vote_average ? (
            <span className="rating" aria-label={`Rating ${item.vote_average.toFixed(1)} out of 10`}>
              ★ {item.vote_average.toFixed(1)}
            </span>
          ) : null}
        </div>

        {/* 5. Optional Line-Clamped Overview */}
        {showOverview && item.overview ? <p className="overview-snippet">{item.overview}</p> : null}

        {/* Star Rating Control */}
        <div className="card-user-rating">
          <StarRating
            rating={watchItem.user_rating !== undefined ? watchItem.user_rating : userRating}
            onRate={(rating) => onRate?.(item, rating)}
            size="sm"
          />
        </div>

        {/* 6. Quick Action Row: 1-Click Add to Queue / To Watch + Play + Overflow */}
        <div className="card-actions-row">
          {!isOnQueue && !isToWatch && !isFollowing && !isOwned && onAdd ? (
            <button
              type="button"
              className="pill-button primary action-btn-primary"
              onClick={(e) => {
                e.stopPropagation();
                onAdd(item);
              }}
              title="Add directly to My Queue"
              aria-label={`Add ${item.title} to My Queue`}
            >
              + Queue
            </button>
          ) : !isOwned && !isToWatch && onMoveToWatch ? (
            <button
              type="button"
              className="pill-button quick-to-watch-btn"
              onClick={(e) => {
                e.stopPropagation();
                onMoveToWatch(item);
              }}
              title="Move directly to To Watch tab (or drag card onto tab)"
              aria-label={`Move ${item.title} to To Watch`}
            >
              ▶ To Watch
            </button>
          ) : !isOwned && isToWatch && onMoveToQueue ? (
            <button
              type="button"
              className="pill-button quick-to-watch-btn active"
              onClick={(e) => {
                e.stopPropagation();
                onMoveToQueue(item);
              }}
              title="Move back to My Queue (or drag card onto My Queue tab)"
              aria-label={`Move ${item.title} back to My Queue`}
            >
              ↩ Queue
            </button>
          ) : (
            <button
              className="pill-button primary action-btn-primary"
              onClick={() => onOpen(item)}
              aria-label={`View details for ${item.title}`}
            >
              View details
            </button>
          )}

          {/* Play on Streaming Service Button (greyed out when unavailable) */}
          <button
            type="button"
            className={`pill-button play-stream-btn ${playTarget.playable ? "is-playable" : "is-unavailable"}`}
            disabled={!playTarget.playable}
            onClick={(e) => {
              e.stopPropagation();
              launchStreamUrl(playTarget.url, playTarget.androidPackage);
            }}
            title={playTarget.reason}
            aria-label={
              playTarget.playable
                ? `Play ${item.title} on ${playTarget.serviceName}`
                : `${item.title}: ${playTarget.reason}`
            }
          >
            {playTarget.playable ? `▶ ${playTarget.serviceName}` : "▶ Play"}
          </button>

          {/* Kebab Overflow Menu */}
          <div className="overflow-menu-container" ref={menuRef}>
            <button
              className="icon-button overflow-menu-btn"
              onClick={() => setMenuOpen(!menuOpen)}
              aria-label={`Options for ${item.title}`}
              aria-expanded={menuOpen}
              type="button"
            >
              ⋮
            </button>

            {menuOpen && (
              <div className="overflow-dropdown-menu" role="menu">
                <button
                  className="dropdown-item"
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    onOpen(item);
                  }}
                >
                  View details
                </button>
                {!isOnQueue && !isToWatch && !isFollowing && !isOwned && onAdd && (
                  <button
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onAdd(item);
                    }}
                  >
                    + Add to Queue
                  </button>
                )}
                {!isToWatch && !isOwned && onMoveToWatch && (
                  <button
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onMoveToWatch(item);
                    }}
                  >
                    ▶ Move to To Watch
                  </button>
                )}
                {(isOnQueue || isToWatch) && onMoveToFollowing && (
                  <button
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onMoveToFollowing(item);
                    }}
                  >
                    Monitor Alerts
                  </button>
                )}
                {(isFollowing || isToWatch) && onMoveToQueue && (
                  <button
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onMoveToQueue(item);
                    }}
                  >
                    Move to Queue
                  </button>
                )}
                {onRemove && (
                  <button
                    className="dropdown-item danger"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onRemove(item);
                    }}
                  >
                    Remove
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </article>
  );
});

export const MediaCard = memo(function MediaCard(props: Props) {
  const spoiler = useSpoilerContext();
  const watchItem = props.item as WatchlistItem;
  const isTv = props.item.media_type === "tv";
  const tmdbId = watchItem.tmdb_id ?? props.item.id;
  const tvProgress = isTv ? spoiler?.getSeriesProgress(tmdbId) : undefined;
  const tvPolicy = isTv
    ? spoiler
      ? spoiler.getEffectivePolicy(tmdbId)
      : resolveEffectivePolicy(null, "default", props.item.spoiler_protection)
    : null;
  const showArtwork =
    props.showArtwork !== undefined
      ? props.showArtwork
      : !isTv || (tvPolicy ? canShowTvArtwork(tvPolicy, tvProgress, props.item.artwork_protected) : false);
  const showOverview =
    props.showOverview !== undefined
      ? props.showOverview
      : !isTv || (tvPolicy ? canShowTvOverview(tvPolicy, tvProgress, props.item.overview_protected) : false);

  return <MediaCardBase {...props} showArtwork={showArtwork} showOverview={showOverview} />;
});
