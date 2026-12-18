import { memo } from "react";
import type { MediaItem, RatedMovie, WatchProviders } from "../types";
import { formatPosterUrl } from "../utils/mediaUtils";
import { launchStreamUrl, resolveMediaPlayTarget } from "../utils/streamingLauncher";
import { SpoilerSafeArtwork } from "./SpoilerSafeArtwork";
import { StarRating } from "./StarRating";

interface RatedCardProps {
  movie: RatedMovie;
  showArtwork: boolean;
  watchProviders?: WatchProviders | null;
  userServices?: Set<string>;
  eager?: boolean;
  onOpen: (item: MediaItem) => void;
  onRate: (movie: RatedMovie, rating: number) => void;
}

export const RatedCard = memo(function RatedCard({
  movie,
  showArtwork,
  watchProviders,
  userServices,
  eager = false,
  onOpen,
  onRate,
}: RatedCardProps) {
  const isTvRated = movie.media_type === "tv";
  const posterUrl = showArtwork ? formatPosterUrl(movie.poster_url || movie.poster_path) : null;
  const playTarget = resolveMediaPlayTarget(
    {
      id: movie.tmdb_id,
      media_type: movie.media_type,
      title: movie.title,
      watch_providers: watchProviders,
    },
    userServices
  );

  const handleOpen = () => {
    onOpen({ id: movie.tmdb_id, media_type: movie.media_type, title: movie.title });
  };

  return (
    <div className="media-card rated-card" style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      <div className="poster-wrap" onClick={handleOpen} style={{ cursor: "pointer" }}>
        {isTvRated && !showArtwork ? (
          <SpoilerSafeArtwork variant="poster" label={movie.title} />
        ) : posterUrl ? (
          <img
            src={posterUrl}
            alt={movie.title}
            className="poster-img"
            loading={eager ? "eager" : "lazy"}
            decoding="async"
          />
        ) : (
          <div className="poster-fallback">
            <span>{movie.title}</span>
          </div>
        )}
        {isTvRated ? <span className="media-type-badge">TV</span> : null}
      </div>
      <div className="card-info" style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
        <h3 className="card-title" onClick={handleOpen} style={{ cursor: "pointer" }}>
          {movie.title}
        </h3>
        {movie.release_date ? <span className="card-year">{movie.release_date.slice(0, 4)}</span> : null}
        <div style={{ margin: "4px 0" }}>
          <StarRating
            rating={movie.rating}
            onRate={(r) => onRate(movie, r)}
            size="md"
          />
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "4px", gap: "8px" }}>
          <span style={{ fontSize: "0.75rem", color: "rgba(255, 255, 255, 0.5)" }}>
            Rated {movie.rated_ago || "recently"}
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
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
                  ? `Play ${movie.title} on ${playTarget.serviceName}`
                  : `${movie.title}: ${playTarget.reason}`
              }
            >
              {playTarget.playable ? `▶ ${playTarget.serviceName}` : "▶ Play"}
            </button>
            <button
              type="button"
              title="Remove rating"
              onClick={(e) => {
                e.stopPropagation();
                onRate(movie, 0);
              }}
              style={{
                background: "none",
                border: "none",
                color: "rgba(255, 99, 132, 0.8)",
                cursor: "pointer",
                fontSize: "0.85rem",
                padding: "2px 6px",
              }}
            >
              🗑️
            </button>
          </div>
        </div>
      </div>
    </div>
  );
});
