import type { MediaDetails, MediaItem, WatchlistItem } from "./types";
import { getApps } from "firebase/app";
import { getAuth } from "firebase/auth";
import {
  getActiveTrace,
  recordEvent,
  detectDuplicateMeRequest,
  detectPrematureMeRequest,
} from "./utils/authPerformanceMonitor";
import { authLog } from "./utils/authDebugLog";

export interface FirebaseConfig {
  apiKey: string;
  authDomain: string;
  projectId: string;
  appId: string;
  messagingSenderId?: string;
}

export interface CsrfResponse {
  csrf_token: string;
}

export interface UserMe {
  uid: string;
  email: string;
  display_name?: string;
  photo_url?: string;
}

export interface SessionStatusResponse {
  authenticated: boolean;
  user: UserMe | null;
  session_expires_at?: number | null;
  can_renew?: boolean;
  reason?: string;
  detail?: string;
}

function getCookie(name: string): string | null {
  const value = `; ${document.cookie}`;
  const parts = value.split(`; ${name}=`);
  if (parts.length === 2) return parts.pop()?.split(";").shift() || null;
  return null;
}

export function getCsrfCookie(): string | null {
  return getCookie("cinequeue_csrf");
}

let adminMeRequestCount = 0;

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const reqInit = { ...init };
  reqInit.credentials = "include"; // Ensure cookies are sent
  
  const method = reqInit.method?.toUpperCase() || "GET";
  if (["POST", "PUT", "DELETE", "PATCH"].includes(method)) {
    const csrfToken = getCookie("cinequeue_csrf");
    if (csrfToken) {
      const headers = { ...(reqInit.headers as Record<string, string>) };
      headers["X-CSRF-Token"] = csrfToken;
      reqInit.headers = headers;
    }
  }

  // Append X-Auth-Trace-Id if trace is active
  const activeTrace = getActiveTrace();
  if (activeTrace) {
    const headers = { ...(reqInit.headers as Record<string, string>) };
    headers["X-Auth-Trace-Id"] = activeTrace.traceId;
    reqInit.headers = headers;
  }

  const isAdminMe = path === "/api/admin/me";
  let requestStartTime = 0;
  let headersArrivedTime = 0;
  let jsonParsedTime = 0;

  if (isAdminMe) {
    adminMeRequestCount++;
    detectDuplicateMeRequest();
    
    let firebaseUserExists = false;
    let authInitializationComplete = false;
    try {
      if (getApps().length > 0) {
        const auth = getAuth();
        firebaseUserExists = !!auth.currentUser;
        authInitializationComplete = true;
      }
    } catch (e) {}

    detectPrematureMeRequest({
      firebaseUserExists,
      tokenExists: firebaseUserExists,
      authInitializationComplete,
      requestSequence: adminMeRequestCount,
    });

    recordEvent("admin_me_request_started", "start", {
      sequenceNumber: adminMeRequestCount,
      authAttached: !!reqInit.headers && ("Authorization" in reqInit.headers || "X-CSRF-Token" in reqInit.headers),
    });
    requestStartTime = performance.now();
  }

  const isAuthPath = path.startsWith("/api/auth/") || path.startsWith("/api/admin/me");
  if (isAuthPath) {
    authLog.debug(`fetch START: ${method} ${path}`);
  }

  let response: Response;
  try {
    response = await fetch(path, reqInit);
    if (isAdminMe) {
      headersArrivedTime = performance.now();
    }
    if (isAuthPath) {
      authLog.debug(`fetch HEADERS: ${method} ${path} → ${response.status}`);
    }
  } catch (err: any) {
    if (isAdminMe) {
      recordEvent("admin_me_request_failed", "failure", {
        error: err.message,
        aborted: err.name === "AbortError",
        durationMs: performance.now() - requestStartTime,
      });
    }
    throw err;
  }

  if (isAdminMe) {
    // Extract backend perf timings from headers
    const tvMs = response.headers.get("X-Auth-Perf-Token-Verification-Ms");
    const alMs = response.headers.get("X-Auth-Perf-Admin-Lookup-Ms");
    if (activeTrace) {
      activeTrace.backendTimings = {
        tokenVerificationMs: tvMs ? parseFloat(tvMs) : undefined,
        adminLookupMs: alMs ? parseFloat(alMs) : undefined,
        totalBackendMs: (tvMs ? parseFloat(tvMs) : 0) + (alMs ? parseFloat(alMs) : 0),
      };
    }
  }

  if (!response.ok) {
    if (
      response.status === 401 &&
      path !== "/api/auth/me" &&
      path !== "/api/auth/session-status" &&
      path !== "/api/auth/session" &&
      path !== "/api/admin/me"
    ) {
      window.dispatchEvent(new CustomEvent("cinequeue-unauthorized"));
    }
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    if (isAdminMe) {
      recordEvent("admin_me_request_failed", "failure", {
        status: response.status,
        detail: error.detail,
        durationMs: performance.now() - requestStartTime,
      });
    }
    const detailMsg =
      typeof error.detail === "string"
        ? error.detail
        : Array.isArray(error.detail)
        ? error.detail.map((d: any) => d.msg || JSON.stringify(d)).join(", ")
        : error.detail
        ? JSON.stringify(error.detail)
        : "Request failed";
    const reqError = new Error(detailMsg);
    (reqError as any).status = response.status;
    throw reqError;
  }


  const data = await response.json();
  if (isAdminMe) {
    jsonParsedTime = performance.now();
    recordEvent("admin_me_response_received", "success", {
      status: response.status,
      fetchDurationMs: headersArrivedTime - requestStartTime,
      jsonParseDurationMs: jsonParsedTime - headersArrivedTime,
      totalDurationMs: jsonParsedTime - requestStartTime,
    });
  }
  return data;
}

export const api = {
  // Auth endpoints
  firebaseConfig: () => request<FirebaseConfig>("/api/auth/config"),
  csrf: () => request<CsrfResponse>("/api/auth/csrf"),
  createSession: (idToken: string, csrfToken: string, isSessionRestore = false) =>
    request<{ status: string }>("/api/auth/session", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(isSessionRestore ? { "X-Session-Restore": "1" } : {}),
      },
      body: JSON.stringify({ id_token: idToken, csrf_token: csrfToken }),
    }),
  sessionStatus: () => request<SessionStatusResponse>("/api/auth/session-status"),
  me: () => request<UserMe>("/api/auth/me"),
  logout: (csrfToken: string) =>
    request<{ status: string }>("/api/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ csrf_token: csrfToken }),
    }),

  // Admin endpoints
  adminLogin: (username: string, password: string, csrfToken: string) =>
    request<{ status: string }>("/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password, csrf_token: csrfToken }),
    }),
  adminLogout: (csrfToken: string) =>
    request<{ status: string }>("/api/admin/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ csrf_token: csrfToken }),
    }),
  adminMe: (token: string) => {
    if (!token) {
      throw new Error("[AuthPerformance] /api/admin/me called without a token");
    }
    return request<{ username: string; is_admin?: boolean }>("/api/admin/me", {
      headers: {
        Authorization: `Bearer ${token}`,
        "X-Admin-Role-Check": "1",
      }
    });
  },
  adminRequests: (token?: string, signal?: AbortSignal) => {
    const headers: Record<string, string> = {};
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    return request<{ approvals: Array<{ email: string; status: string; requested_at: string; decided_at?: string; decided_by?: string }> }>(
      "/api/admin/requests",
      { headers, signal }
    );
  },
  adminApprove: (email: string, csrfToken: string, token?: string) => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    return request<{ status: string }>("/api/admin/approve", {
      method: "POST",
      headers,
      body: JSON.stringify({ email, csrf_token: csrfToken }),
    });
  },
  adminDeny: (email: string, csrfToken: string, token?: string) => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    return request<{ status: string }>("/api/admin/deny", {
      method: "POST",
      headers,
      body: JSON.stringify({ email, csrf_token: csrfToken }),
    });
  },
  adminInvite: (email: string, csrfToken: string, token?: string) => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    return request<{ status: string; email?: string; email_sent?: boolean; message?: string }>("/api/admin/invite", {
      method: "POST",
      headers,
      body: JSON.stringify({ email, csrf_token: csrfToken }),
    });
  },
  adminLoginLogs: (params?: { limit?: number; email?: string; status?: string; reason?: string }, token?: string, signal?: AbortSignal) => {
    const headers: Record<string, string> = {};
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    const query = new URLSearchParams();
    if (params?.limit) query.set("limit", String(params.limit));
    if (params?.email) query.set("email", params.email);
    if (params?.status) query.set("status", params.status);
    if (params?.reason) query.set("reason", params.reason);
    const qs = query.toString() ? `?${query.toString()}` : "";
    return request<{ logs: Array<{ id: string | number; email: string; timestamp: string; status: string; reason: string; ip_address?: string; user_agent?: string }> }>(
      `/api/admin/login-logs${qs}`,
      { headers, signal }
    );
  },

  // Agent Decisions Admin API
  adminAgentDecisionLogs: (params: { limit?: number; offset?: number; user_id?: string; candidate_type?: string; fallback_only?: boolean; model?: string; start_date?: string; end_date?: string }, token?: string, signal?: AbortSignal) => {
    const query = new URLSearchParams();
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    if (params.user_id) query.set("user_id", params.user_id);
    if (params.candidate_type) query.set("candidate_type", params.candidate_type);
    if (params.fallback_only) query.set("fallback_only", "true");
    if (params.model) query.set("model", params.model);
    if (params.start_date) query.set("start_date", params.start_date);
    if (params.end_date) query.set("end_date", params.end_date);

    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;

    return request<{ total: number; logs: any[]; limit: number; offset: number }>(
      `/api/admin/agent/decision-logs?${query.toString()}`,
      { headers, signal }
    );
  },

  adminAgentDecisionLogDetail: (logId: string, token?: string) => {
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>(`/api/admin/agent/decision-logs/${encodeURIComponent(logId)}`, { headers });
  },

  adminAgentDecisionConfig: (token?: string) => {
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>("/api/admin/agent/config", { headers });
  },

  adminUpdateAgentDecisionConfig: (config: any, changeNote: string, token?: string) => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>("/api/admin/agent/config", {
      method: "PUT",
      headers,
      body: JSON.stringify({ config, change_note: changeNote }),
    });
  },

  adminResetAgentDecisionConfig: (token?: string) => {
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>("/api/admin/agent/config/reset", {
      method: "POST",
      headers,
    });
  },

  adminAgentPromptVersions: (token?: string) => {
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<{ versions: any[]; active_version: any }>("/api/admin/agent/prompts", { headers });
  },

  adminSaveAgentPromptVersion: (systemInstruction: string, wordingInstruction: string, changeNote: string, token?: string) => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>("/api/admin/agent/prompts", {
      method: "POST",
      headers,
      body: JSON.stringify({
        system_instruction_template: systemInstruction,
        wording_instruction: wordingInstruction,
        change_note: changeNote,
      }),
    });
  },

  adminRestoreAgentPromptVersion: (version: number, token?: string) => {
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>(`/api/admin/agent/prompts/${version}/restore`, {
      method: "POST",
      headers,
    });
  },

  adminPreviewAgentDecision: (params: any, token?: string) => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (token) headers["Authorization"] = `Bearer ${token}`;
    return request<any>("/api/admin/agent/preview", {
      method: "POST",
      headers,
      body: JSON.stringify(params),
    });
  },


  // Watchlist & movies endpoints
  search: (
    params: string | import("./types").SearchFilterState,
    options?: { signal?: AbortSignal }
  ) => {
    if (typeof params === "string") {
      return request<MediaItem[]>(`/api/search?q=${encodeURIComponent(params)}`, {
        signal: options?.signal,
      });
    }
    const searchParams = new URLSearchParams();
    if (params.query?.trim()) searchParams.set("q", params.query.trim());
    if (params.director?.trim()) searchParams.set("director", params.director.trim());
    if (params.actors && params.actors.length > 0) {
      params.actors.forEach((actor) => {
        if (actor.trim()) searchParams.append("actor", actor.trim());
      });
    }
    if (params.yearType === "exact" && params.year) {
      searchParams.set("year", String(params.year));
    } else if (params.yearType === "before" && params.yearBefore) {
      searchParams.set("year_before", String(params.yearBefore));
    } else if (params.yearType === "after" && params.yearAfter) {
      searchParams.set("year_after", String(params.yearAfter));
    } else if (params.yearType === "range") {
      if (params.yearFrom) searchParams.set("year_from", String(params.yearFrom));
      if (params.yearTo) searchParams.set("year_to", String(params.yearTo));
    }
    if (params.mediaType && params.mediaType !== "all") {
      searchParams.set("media_type", params.mediaType);
    }
    return request<MediaItem[]>(`/api/search?${searchParams.toString()}`, {
      signal: options?.signal,
    });
  },
  upcoming: (options?: { signal?: AbortSignal }) =>
    request<MediaItem[]>("/api/upcoming", { signal: options?.signal }),
  nowPlaying: (options?: { signal?: AbortSignal }) =>
    request<MediaItem[]>("/api/now-playing", { signal: options?.signal }),
  trending: (options?: { signal?: AbortSignal }) =>
    request<MediaItem[]>("/api/trending", { signal: options?.signal }),
  onAir: (options?: { signal?: AbortSignal }) =>
    request<MediaItem[]>("/api/on-air", { signal: options?.signal }),
  details: (mediaType: string, id: number, options?: { signal?: AbortSignal }) =>
    request<MediaDetails>(`/api/${mediaType}/${id}`, { signal: options?.signal }),
  watchlist: () => request<WatchlistItem[]>("/api/watchlist"),
  addToWatchlist: (item: Partial<WatchlistItem>) =>
    request<WatchlistItem>("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(item),
    }),
  updateWatchlistItem: (
    mediaType: string,
    tmdbId: number,
    isOwned?: boolean,
    ownedFormat?: string | null,
    status?: string,
    watchFreeStreaming?: boolean,
    watchOnSaleBuy?: boolean,
    userRating?: number | null
  ) =>
    request<{
      status: string;
      is_owned: boolean;
      owned_format: string | null;
      status_value?: string;
      watch_free_streaming?: boolean;
      watch_on_sale_buy?: boolean;
      user_rating?: number | null;
    }>(`/api/watchlist/${mediaType}/${tmdbId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        is_owned: isOwned,
        owned_format: ownedFormat,
        status,
        watch_free_streaming: watchFreeStreaming,
        watch_on_sale_buy: watchOnSaleBuy,
        user_rating: userRating,
      }),
    }),
  removeFromWatchlist: (mediaType: string, tmdbId: number) =>
    request<{ status: string }>(`/api/watchlist/${mediaType}/${tmdbId}`, {
      method: "DELETE",
    }),

  // AI Agent Endpoints
  agentBriefing: (sessionId?: string, forceRefresh: boolean = false, options?: { signal?: AbortSignal }) => {
    const params = new URLSearchParams();
    if (sessionId) params.set("session_id", sessionId);
    if (forceRefresh) params.set("force_refresh", "true");
    const q = params.toString();
    return request<import("./types").AgentBriefing>(`/api/agent/briefing${q ? `?${q}` : ""}`, {
      signal: options?.signal,
    });
  },
  agentSettings: () => request<import("./types").AgentSettings>("/api/agent/settings"),
  saveAgentSettings: (settings: Partial<import("./types").AgentSettings>) =>
    request<import("./types").AgentSettings>("/api/agent/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    }),
  agentChatHistory: () => request<import("./types").ChatMessage[]>("/api/agent/chat"),
  sendAgentChatMessage: (message: string, proposeActions = false) =>
    request<{
      message: import("./types").ChatMessage;
      actions_taken: import("./types").ChatAction[];
      proposed_actions?: import("./types").ChatAction[];
    }>("/api/agent/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, propose_actions: proposeActions }),
    }),
  clearAgentChatHistory: () =>
    request<{ status: string }>("/api/agent/chat", {
      method: "DELETE",
    }),
  getAgentLogs: (limit = 50) =>
    request<import("./types").AgentLogsResponse>(`/api/agent/logs?limit=${limit}`),

  // Ratings endpoints
  getRatings: () => request<import("./types").RatedMovie[]>("/api/ratings"),
  sportsCatalog: () => request<import("./types").SportsCatalog>("/api/sports/catalog"),
  sportsSchedule: (trackedTeams?: string[], forceRefresh = false) => {
    const params = new URLSearchParams();
    if (trackedTeams && trackedTeams.length > 0) {
      params.set("teams", trackedTeams.join(","));
    }
    if (forceRefresh) {
      params.set("force_refresh", "true");
    }
    const qs = params.toString();
    return request<{ games: import("./types").SportsGame[] }>(
      `/api/sports/schedule${qs ? `?${qs}` : ""}`
    );
  },
  sportsPreferences: () => request<import("./types").SportsPreferences>("/api/sports/preferences"),
  saveSportsPreferences: (prefs: Partial<import("./types").SportsPreferences>) =>
    request<import("./types").SportsPreferences>("/api/sports/preferences", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(prefs),
    }),
  rateMovie: (item: {
    media_type: string;
    tmdb_id: number;
    title: string;
    poster_path?: string | null;
    release_date?: string | null;
    rating: number;
  }) =>
    request<import("./types").RatedMovie>("/api/ratings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(item),
    }),
  deleteRating: (mediaType: string, tmdbId: number) =>
    request<{ success: boolean }>(`/api/ratings/${mediaType}/${tmdbId}`, {
      method: "DELETE",
    }),
  rateMoviesBatch: async (items: Array<{
    media_type: string;
    tmdb_id: number;
    title: string;
    poster_path?: string | null;
    release_date?: string | null;
    rating: number;
  }>) => {
    return Promise.all(items.map((item) => api.rateMovie(item)));
  },

  // TV Episodes Viewer endpoints (database-cached)
  tvSeasons: (tmdbId: number, forceRefresh = false) =>
    request<{
      tmdb_id: number;
      seasons: import("./types").TvSeasonSummary[];
      cached?: boolean;
      spoiler_protection?: import("./types").EffectiveSpoilerPolicy;
    }>(
      `/api/tv/${tmdbId}/seasons${forceRefresh ? "?force_refresh=true" : ""}`
    ),
  tvSeasonEpisodes: (tmdbId: number, seasonNumber: number, forceRefresh = false) =>
    request<import("./types").TvSeasonResponse>(
      `/api/tv/${tmdbId}/seasons/${seasonNumber}${forceRefresh ? "?force_refresh=true" : ""}`
    ),
  tvEpisodeDetail: (
    tmdbId: number,
    seasonNumber: number,
    episodeNumber: number,
    forceRefresh = false,
    reveal = false
  ) => {
    const params = new URLSearchParams();
    if (forceRefresh) params.set("force_refresh", "true");
    if (reveal) params.set("reveal", "true");
    const qs = params.toString();
    return request<import("./types").TvEpisodeDetail>(
      `/api/tv/${tmdbId}/seasons/${seasonNumber}/episodes/${episodeNumber}${qs ? `?${qs}` : ""}`
    );
  },
  episodeByKey: (
    canonicalKey: string,
    options?: { showId?: number; showTitle?: string; userApiKey?: string; signal?: AbortSignal }
  ) => {
    const params = new URLSearchParams();
    if (options?.showId !== undefined) params.set("show_id", String(options.showId));
    if (options?.showTitle) params.set("show_title", options.showTitle);
    const qs = params.toString();
    const headers: Record<string, string> = {};
    if (options?.userApiKey) {
      headers["X-User-Api-Key"] = options.userApiKey;
    }
    return request<Record<string, unknown>>(
      `/api/episodes/${encodeURIComponent(canonicalKey)}${qs ? `?${qs}` : ""}`,
      { headers, signal: options?.signal }
    );
  },
  episodeMetadataStatus: (
    canonicalKey: string,
    options?: { userApiKey?: string; signal?: AbortSignal }
  ) => {
    const headers: Record<string, string> = {};
    if (options?.userApiKey) {
      headers["X-User-Api-Key"] = options.userApiKey;
    }
    return request<import("./types").EpisodeMetadataStatusResponse>(
      `/api/episodes/${encodeURIComponent(canonicalKey)}/metadata-status`,
      { headers, signal: options?.signal }
    );
  },
  showEpisodeIndex: (showSlug: string, options?: { signal?: AbortSignal }) =>
    request<import("./types").ShowIndexResponse>(
      `/api/episodes/shows/${encodeURIComponent(showSlug)}`,
      { signal: options?.signal }
    ),

  // TV Progress & Spoiler Protection endpoints
  getSpoilerPreferences: () =>
    request<import("./types").SpoilerPreferences>("/api/spoiler-preferences"),
  saveSpoilerPreferences: (prefs: Partial<import("./types").SpoilerPreferences>) =>
    request<import("./types").SpoilerPreferences>("/api/spoiler-preferences", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(prefs),
    }),
  getContinueWatching: () =>
    request<{ items: import("./types").ContinueWatchingItem[] }>("/api/tv/continue-watching"),
  getTvProgress: (tmdbId: number) =>
    request<import("./types").TvSeriesProgress>(`/api/tv/${tmdbId}/progress`),
  initializeTvProgress: (
    tmdbId: number,
    payload: {
      mode: "beginning" | "midway" | "completed";
      season_number?: number;
      episode_number?: number;
      series_title?: string;
    }
  ) =>
    request<import("./types").TvProgressMutationResponse>(`/api/tv/${tmdbId}/progress/initialize`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  setTvEpisodeStatus: (
    tmdbId: number,
    payload: {
      season_number: number;
      episode_number: number;
      status: "watched" | "unwatched" | "skipped";
      series_title?: string;
      idempotency_key?: string;
    }
  ) =>
    request<import("./types").TvProgressMutationResponse>(`/api/tv/${tmdbId}/progress/episode`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  markTvWatchedThrough: (
    tmdbId: number,
    payload: { season_number: number; episode_number: number; series_title?: string }
  ) =>
    request<import("./types").TvProgressMutationResponse>(`/api/tv/${tmdbId}/progress/mark-through`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  undoTvProgress: (tmdbId: number, previous_state: Record<string, unknown>) =>
    request<{ progress: import("./types").TvSeriesProgress }>(`/api/tv/${tmdbId}/progress/undo`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ previous_state }),
    }),
  startTvRewatch: (tmdbId: number) =>
    request<import("./types").TvProgressMutationResponse>(`/api/tv/${tmdbId}/progress/rewatch`, {
      method: "POST",
    }),
  updateTvSeriesSettings: (
    tmdbId: number,
    payload: {
      on_hold?: boolean;
      spoiler_override?: import("./types").TvSeriesOverride;
      series_title?: string;
    }
  ) =>
    request<import("./types").TvSeriesProgress>(`/api/tv/${tmdbId}/progress/settings`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
};
