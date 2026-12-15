export type MediaType = "movie" | "tv";

export type QueueAvailabilityState =
  | "available"
  | "partially_available"
  | "upcoming"
  | "releasing_today"
  | "confirmed_tbd"
  | "complete"
  | "unknown";

export interface QueueAvailabilityStatus {
  state: QueueAvailabilityState;
  primaryText: string;
  secondaryText?: string;
  tertiaryText?: string;
  date?: string;
  availableEpisodeCount?: number;
  totalEpisodeCount?: number;
  nextEpisodeDate?: string;
  seasonNumber?: number;
  accessibilityLabel: string;
}

export interface NextSeasonInfo {
  name: string;
  season_number: number;
  air_date?: string | null;
  days_away?: number | null;
  days_label?: string;
}

export interface TVEpisodeDetails {
  name?: string | null;
  season?: number | null;
  season_number?: number | null;
  episode?: number | null;
  episode_number?: number | null;
  air_date?: string | null;
  days_away?: number | null;
  days_label?: string | null;
}

export interface ReleaseInfo {
  theatrical?: string | null;
  digital?: string | null;
  theatrical_days_away?: number | null;
  digital_days_away?: number | null;
  next_episode?: TVEpisodeDetails | null;
  last_episode?: TVEpisodeDetails | null;
  number_of_episodes?: number | null;
  number_of_seasons?: number | null;
  status?: string | null;
}

export interface CastChangeItem {
  character: string;
  actor?: string;
  old_actor?: string;
  new_actor?: string;
}

export interface CastChanges {
  prev_season: number;
  next_season: number;
  returning_with_new_actors: CastChangeItem[];
  written_out: CastChangeItem[];
}

export interface MediaItem {
  id: number;
  media_type: MediaType;
  title: string;
  overview?: string;
  poster_path?: string | null;
  poster_url?: string | null;
  backdrop_url?: string | null;
  release_date?: string | null;
  theatrical_release_date?: string | null;
  digital_release_date?: string | null;
  days_away?: number | null;
  days_label?: string;
  vote_average?: number;
  vote_count?: number;
  popularity?: number;
  next_season?: NextSeasonInfo | null;
  release_info?: ReleaseInfo | null;
  watch_providers?: WatchProviders | null;
  user_rating?: number | null;
  number_of_episodes?: number | null;
  number_of_seasons?: number | null;
  status?: string | null;
  next_episode_to_air?: TVEpisodeDetails | null;
  last_episode_to_air?: TVEpisodeDetails | null;
  artwork_protected?: boolean;
  overview_protected?: boolean;
  spoiler_protection?: EffectiveSpoilerPolicy;
  seasons?: Array<{
    id?: number;
    name?: string;
    season_number?: number;
    episode_count?: number;
    air_date?: string | null;
  }> | null;
}

export interface WatchlistItem extends MediaItem {
  tmdb_id: number;
  poster_path?: string;
  added_at?: string;
  status?: string | null;
  is_owned?: boolean;
  owned_format?: "electronic" | "cloud" | "hard_copy" | null;
  watch_free_streaming?: boolean;
  watch_on_sale_buy?: boolean;
  target_rental_price?: number | null;
  is_free_streaming_alert?: boolean;
  is_on_sale_alert?: boolean;
  buy_original_price?: string | null;
  buy_current_price?: string | null;
}

export type PersonalityPreset = "cinephile" | "noir" | "scifi" | "sarcastic" | "custom";


export interface AgentSettings {
  user_id?: string;
  personality_preset: PersonalityPreset;
  custom_prompt?: string;
  location?: string;
  notify_on_login: boolean;
  auto_add_mentioned: boolean;
  track_price_drops: boolean;
  auto_speak_briefing?: boolean;
  ai_calls_enabled?: boolean;
  gemini_provider_enabled?: boolean;
  gemini_api_key_configured?: boolean;
  updated_at?: string;
}

export interface RatedMovie {
  id?: number | string;
  user_id?: string;
  media_type: MediaType;
  tmdb_id: number;
  title: string;
  poster_path?: string | null;
  poster_url?: string | null;
  release_date?: string | null;
  rating: number;
  rated_at?: string;
  updated_at?: string;
  rated_ago?: string;
  overview?: string;
}

export interface ChatAction {
  action: string;
  title?: string;
  media_type?: string;
  tmdb_id?: number;
  rating?: number;
  status?: string;
  is_owned?: boolean;
  owned_format?: "electronic" | "cloud" | "hard_copy" | null;
  target_rental_price?: number | null;
  clear_target_rental_price?: boolean;
  destructive?: boolean;
  movies?: RatedMovie[];
  query?: string;
  results?: RatedMovie[];
  poster_path?: string | null;
  poster_url?: string | null;
  release_date?: string | null;
  availability_type?: "free" | "rent" | "buy";
  provider_name?: string;
  price?: string;
  details_text?: string;
  overview?: string;
}

export interface ChatMessage {
  id?: number | string;
  user_id?: string;
  role: "user" | "assistant" | "system";
  content: string;
  actions?: ChatAction[];
  created_at?: string;
}


export interface AgentBriefingUpdate {
  title: string;
  type: string;
  message: string;
  summary?: string;
  category?: string;
  published_at?: string;
  item?: WatchlistItem;
}

export interface AgentBriefing {
  enabled: boolean;
  briefing: string | null;
  updates_count?: number;
  updates?: AgentBriefingUpdate[];
  personality_preset?: string;
  auto_speak_briefing?: boolean;
}

export interface AgentLogEntry {
  log_id: string;
  event_type: string;
  timestamp: string;
  user_id: string;
  session_id?: string | null;
  model_requested?: string | null;
  model_used?: string | null;
  gemini_called: boolean;
  fallback_used: boolean;
  fallback_reason?: string | null;
  selection_summary?: string;
  sanitized_prompt?: string;
  raw_model_response?: string;
  final_response?: string;
  request_duration_ms?: number;
  selected_candidates?: any[];
  excluded_candidates?: any[];
  cooldowns_applied?: string[];
  prompt_char_count?: number;
  prompt_token_count?: number;
  response_char_count?: number;
  response_token_count?: number;
  total_token_count?: number;
  estimated_cost_usd?: number;
  daily_cache_key?: string | null;
  daily_cache_result?: string | null;
  served_from?: string | null;
  content_origin?: string | null;
  result_source?: string | null;
  user_timezone?: string | null;
  configured_user_timezone?: string | null;
  resolved_user_timezone?: string | null;
  timezone_resolution_source?: string | null;
  timezone_resolution_error?: string | null;
  resolved_local_date?: string | null;
  attempt_number?: number;
  is_fallback_attempt?: boolean;
  http_status?: number | null;
  success?: boolean;
  error_type?: string | null;
  gemini_request_id?: string | null;
}

export interface AgentLogsResponse {
  total: number;
  limit: number;
  logs: AgentLogEntry[];
  summary: {
    total_calls: number;
    avg_duration_ms: number;
    fallback_count: number;
    success_rate_percent: number;
  };
}


export interface Provider {
  name: string;
  logo_url?: string | null;
  current_price?: string;
  original_price?: string;
  is_on_sale?: boolean;
}

export interface WatchProviders {
  link?: string;
  categories: {
    streaming?: Provider[];
    free?: Provider[];
    rent?: Provider[];
    buy?: Provider[];
    theatres?: Provider[];
  };
  is_free_streaming?: boolean;
  is_on_sale?: boolean;
  buy_original_price?: string | null;
  buy_current_price?: string | null;
}

export interface Review {
  author: string;
  rating?: number | null;
  content: string;
  url?: string;
  created_at?: string;
}

export interface NewsArticle {
  title: string;
  url: string;
  published?: string;
  source?: string | null;
}

export interface Trailer {
  key: string;
  name: string;
}

export interface MediaDetails extends MediaItem {
  tagline?: string;
  genres?: string[];
  runtime_minutes?: number;
  status?: string | null;
  homepage?: string;
  watch_providers: WatchProviders;
  reviews: Review[];
  release_info: Record<string, unknown>;
  news: NewsArticle[];
  trailers?: Trailer[];
  cast_changes?: CastChanges | null;
  cast_changes_protected?: boolean;
  trailers_protected?: boolean;
  reviews_protected?: boolean;
  news_protected?: boolean;
}

export type YearFilterType = "any" | "exact" | "before" | "after" | "range";

export interface SearchFilterState {
  query: string;
  actors: string[];
  director: string;
  yearType: YearFilterType;
  year?: number;
  yearBefore?: number;
  yearAfter?: number;
  yearFrom?: number;
  yearTo?: number;
  mediaType: "all" | "movie" | "tv";
}


export type SportsLeague = "NFL" | "NBA";

export interface StreamingServiceInfo {
  id: string;
  name: string;
  short_name: string;
  color: string;
  badge_bg: string;
  description: string;
  watch_url?: string;
}

export interface SportsTeam {
  id: string;
  league: SportsLeague;
  abbr: string;
  name: string;
  short_name: string;
  logo: string;
  score?: string | number | null;
  record?: string;
  linescores?: string[];
  color?: string | null;
  alt_color?: string | null;
}

export interface SportsGame {
  id: string;
  league: SportsLeague;
  title: string;
  short_title: string;
  start_time: string;
  status: "scheduled" | "live" | "completed";
  status_detail: string;
  is_live: boolean;
  is_completed: boolean;
  period?: number | null;
  clock?: string | null;
  last_play?: string | null;
  venue?: string;
  home_team: SportsTeam;
  away_team: SportsTeam;
  broadcasts: string[];
  streaming_service_ids: string[];
  streaming_services: StreamingServiceInfo[];
}

export interface SportsCatalog {
  leagues: SportsLeague[];
  streaming_services: StreamingServiceInfo[];
  teams: SportsTeam[];
}

export interface SportsPreferences {
  user_id?: string;
  streaming_services: string[];
  tracked_teams: string[];
  show_in_queue: boolean;
  setup_completed: boolean;
  updated_at?: string | null;
}

export interface TvSeasonSummary {
  season_number: number;
  name: string;
  air_date?: string | null;
  year?: string | null;
  episode_count: number;
  poster_url?: string | null;
}

export interface EpisodeCastMember {
  id?: number | null;
  name: string;
  character?: string | null;
  profile_url?: string | null;
  order?: number | null;
}

export interface TvEpisodeSummary {
  episode_number: number;
  season_number: number;
  name: string;
  overview?: string;
  air_date?: string | null;
  runtime?: number | null;
  vote_average?: number | null;
  still_url?: string | null;
  guest_stars?: EpisodeCastMember[];
  watched?: boolean;
  skipped?: boolean;
  released?: boolean;
  is_up_next?: boolean;
  spoiler_protected?: boolean;
}

export interface TvSeasonResponse {
  tmdb_id: number;
  season_number: number;
  name: string;
  air_date?: string | null;
  year?: string | null;
  episode_count: number;
  poster_url?: string | null;
  artwork_protected?: boolean;
  episodes: TvEpisodeSummary[];
  cached?: boolean;
  spoiler_protection?: EffectiveSpoilerPolicy;
}

export type EpisodeCacheStatus = "fresh" | "refreshing" | "created" | "missing";

export interface EpisodeExternalMetadata {
  synopsis?: string;
  poster_url?: string | null;
  still_url?: string | null;
  streaming_providers?: Array<{
    name: string;
    type?: string;
    logo_url?: string | null;
  }>;
  citations_html?: string | null;
  search_suggestions_html?: string | null;
  provider_name?: string;
  fetched_at?: string;
  expires_at?: string;
}

export interface EpisodeMetadataStatusResponse {
  canonical_key: string;
  cache_status: "fresh" | "refreshing" | "missing";
  external_metadata: EpisodeExternalMetadata | null;
}

export interface ShowEpisodeIndexEntry {
  canonical_key: string;
  season_number: number;
  episode_number: number;
  episode_title: string;
  air_date?: string | null;
}

export interface ShowIndexResponse {
  show_slug: string;
  show_id?: number | string | null;
  show_title: string;
  episodes: ShowEpisodeIndexEntry[];
  updated_at?: string;
}

export interface TvEpisodeDetail {
  tmdb_id: number;
  season_number: number;
  episode_number: number;
  name: string;
  air_date?: string | null;
  runtime?: number | null;
  vote_average?: number | null;
  still_url?: string | null;
  summary: string;
  expanded_description: string;
  canonical_key?: string;
  extended_summary_own?: string;
  cache_status?: EpisodeCacheStatus;
  external_metadata?: EpisodeExternalMetadata | null;
  easter_eggs: string[];
  funny_lines?: string[];
  future_references?: string[];
  contradictions?: string[];
  production_notes?: string;
  enrichment_version?: number;
  cast: EpisodeCastMember[];
  guest_stars: EpisodeCastMember[];
  ai_enriched?: boolean;
  cached?: boolean;
  watched?: boolean;
  spoiler_protected?: boolean;
  can_reveal?: boolean;
  revealed?: boolean;
  future_ai_suppressed?: boolean;
  spoiler_protection?: EffectiveSpoilerPolicy;
}

export type TvSeriesOverride = "default" | "on" | "off";

export type TvSeriesProgressStatus =
  | "not_started"
  | "watching"
  | "caught_up"
  | "new_episode_available"
  | "completed"
  | "on_hold";

export interface SpoilerPreferences {
  user_id?: string;
  enabled: boolean;
  hide_unwatched_images: boolean;
  hide_unwatched_titles: boolean;
  hide_future_summaries: boolean;
  hide_future_season_artwork: boolean;
  hide_future_cast: boolean;
  protect_ai_content: boolean;
  updated_at?: string | null;
}

export interface EffectiveSpoilerPolicy {
  active: boolean;
  hide_unwatched_images: boolean;
  hide_unwatched_titles: boolean;
  hide_future_summaries: boolean;
  hide_future_season_artwork: boolean;
  hide_future_cast: boolean;
  protect_ai_content: boolean;
  series_override: TvSeriesOverride;
}

export interface TvEpisodeCoord {
  season_number: number;
  episode_number: number;
  air_date?: string | null;
  runtime?: number | null;
}

export interface TvSeasonProgress {
  season_number: number;
  name: string;
  total_episodes: number;
  released_episodes: number;
  watched_episodes: number;
  skipped_episodes: number;
  completed: boolean;
}

export interface TvSeriesProgress {
  tmdb_id: number;
  series_title?: string | null;
  show_status?: string | null;
  tracking_initialized: boolean;
  status: TvSeriesProgressStatus;
  on_hold: boolean;
  spoiler_override: TvSeriesOverride;
  rewatch_count: number;
  current_rewatch_number: number;
  revision: number;
  last_completed_episode: TvEpisodeCoord | null;
  next_episode: TvEpisodeCoord | null;
  current_season_progress: TvSeasonProgress | null;
  season_progress: TvSeasonProgress[];
  overall_progress: {
    total_episodes: number;
    released_episodes: number;
    watched_episodes: number;
    skipped_episodes: number;
    unreleased_episodes: number;
    percent_released: number;
  };
  specials_progress: {
    total_episodes: number;
    released_episodes: number;
    watched_episodes: number;
  };
  watched_episodes: TvEpisodeCoord[];
  skipped_episodes: TvEpisodeCoord[];
  ever_watched_episodes: TvEpisodeCoord[];
  is_series_completed: boolean;
  effective_spoiler_policy?: EffectiveSpoilerPolicy;
  updated_at?: string | null;
}

export interface TvProgressMutationResponse {
  progress: TvSeriesProgress;
  previous_state?: Record<string, unknown>;
}

export interface ContinueWatchingItem {
  tmdb_id: number;
  media_type: "tv";
  title: string;
  poster_url?: string | null;
  poster_path?: string | null;
  artwork_protected?: boolean;
  spoiler_protection?: EffectiveSpoilerPolicy;
  progress: TvSeriesProgress;
}
