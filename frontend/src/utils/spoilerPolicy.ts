import type {
  EffectiveSpoilerPolicy,
  SpoilerPreferences,
  TvEpisodeSummary,
  TvSeriesOverride,
  TvSeriesProgress,
} from "../types";

export const DEFAULT_SPOILER_PREFERENCES: SpoilerPreferences = {
  enabled: true,
  hide_unwatched_images: true,
  hide_unwatched_titles: true,
  hide_future_summaries: true,
  hide_future_season_artwork: true,
  hide_future_cast: true,
  protect_ai_content: true,
};

export function resolveEffectivePolicy(
  globalPrefs?: Partial<SpoilerPreferences> | null,
  seriesOverride: TvSeriesOverride = "default",
  serverPolicy?: EffectiveSpoilerPolicy | null
): EffectiveSpoilerPolicy {
  // Always fail closed (protected) if preferences or override state are unknown or loading
  const override: TvSeriesOverride =
    seriesOverride === "on" || seriesOverride === "off" || seriesOverride === "default"
      ? seriesOverride
      : "default";

  if (serverPolicy && serverPolicy.series_override === override && !globalPrefs) {
    return serverPolicy;
  }

  if (override === "off") {
    return {
      active: false,
      hide_unwatched_images: false,
      hide_unwatched_titles: false,
      hide_future_summaries: false,
      hide_future_season_artwork: false,
      hide_future_cast: false,
      protect_ai_content: false,
      series_override: "off",
    };
  }

  const prefs = globalPrefs ?? DEFAULT_SPOILER_PREFERENCES;
  const globalEnabled = prefs.enabled ?? true;
  const active = override === "on" ? true : globalEnabled;

  if (!active) {
    return {
      active: false,
      hide_unwatched_images: false,
      hide_unwatched_titles: false,
      hide_future_summaries: false,
      hide_future_season_artwork: false,
      hide_future_cast: false,
      protect_ai_content: false,
      series_override: override,
    };
  }

  return {
    active: true,
    hide_unwatched_images: prefs.hide_unwatched_images ?? true,
    hide_unwatched_titles: prefs.hide_unwatched_titles ?? true,
    hide_future_summaries: prefs.hide_future_summaries ?? true,
    hide_future_season_artwork: prefs.hide_future_season_artwork ?? true,
    hide_future_cast: prefs.hide_future_cast ?? true,
    protect_ai_content: prefs.protect_ai_content ?? true,
    series_override: override,
  };
}

export function isEpisodeWatchedInProgress(
  progress: TvSeriesProgress | null | undefined,
  seasonNumber: number,
  episodeNumber: number
): boolean {
  if (!progress?.watched_episodes) return false;
  return progress.watched_episodes.some(
    (ep) => ep.season_number === seasonNumber && ep.episode_number === episodeNumber
  );
}

export function isEpisodeSkippedInProgress(
  progress: TvSeriesProgress | null | undefined,
  seasonNumber: number,
  episodeNumber: number
): boolean {
  if (!progress?.skipped_episodes) return false;
  return progress.skipped_episodes.some(
    (ep) => ep.season_number === seasonNumber && ep.episode_number === episodeNumber
  );
}

export function isEpisodeReleased(airDate?: string | null, todayStr?: string): boolean {
  if (!airDate || typeof airDate !== "string") return false;
  const trimmed = airDate.trim().slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) return false;
  const today = todayStr ?? new Date().toISOString().slice(0, 10);
  return trimmed <= today;
}

export function canShowTvArtwork(
  policy: EffectiveSpoilerPolicy,
  progress?: TvSeriesProgress | null,
  artworkProtectedFlag?: boolean
): boolean {
  if (!policy.active || !policy.hide_future_season_artwork) return true;
  if (artworkProtectedFlag) return false;
  return Boolean(progress?.is_series_completed);
}

export function canShowTvOverview(
  policy: EffectiveSpoilerPolicy,
  progress?: TvSeriesProgress | null,
  overviewProtectedFlag?: boolean
): boolean {
  if (!policy.active || !policy.hide_future_summaries) return true;
  if (overviewProtectedFlag) return false;
  return Boolean(progress?.is_series_completed);
}

export function canShowEpisodeContent(
  policy: EffectiveSpoilerPolicy,
  watched: boolean,
  revealed = false
): boolean {
  if (!policy.active) return true;
  return watched || revealed;
}

export function getSafeEpisodeTitle(
  ep: Pick<TvEpisodeSummary, "episode_number" | "name" | "spoiler_protected">,
  policy: EffectiveSpoilerPolicy,
  watched: boolean,
  revealed = false
): string {
  if (!policy.active || !policy.hide_unwatched_titles || watched || revealed) {
    return ep.name || `Episode ${ep.episode_number}`;
  }
  return `Episode ${ep.episode_number}`;
}

export function formatSeasonEpisodeLabel(seasonNumber: number, episodeNumber: number): string {
  return `Season ${seasonNumber} · Episode ${episodeNumber}`;
}

export function formatSeriesStatusLabel(status?: TvSeriesProgress["status"]): string {
  switch (status) {
    case "new_episode_available":
      return "New episode available";
    case "watching":
      return "Watching";
    case "caught_up":
      return "Caught up";
    case "completed":
      return "Completed";
    case "on_hold":
      return "On hold";
    default:
      return "Not started";
  }
}
