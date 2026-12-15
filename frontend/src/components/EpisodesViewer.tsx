import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { useOptionalAuth } from "../context/AuthContext";
import { useSpoilerContext } from "../context/SpoilerContext";
import type {
  EffectiveSpoilerPolicy,
  EpisodeCastMember,
  MediaItem,
  TvEpisodeDetail,
  TvEpisodeSummary,
  TvSeasonResponse,
  TvSeasonSummary,
} from "../types";
import {
  canShowEpisodeContent,
  getSafeEpisodeTitle,
  isEpisodeReleased,
  isEpisodeSkippedInProgress,
  isEpisodeWatchedInProgress,
  resolveEffectivePolicy,
} from "../utils/spoilerPolicy";
import { sanitizeAttributionHtml } from "../utils/attributionSanitizer";
import { SpoilerSafeArtwork } from "./SpoilerSafeArtwork";

interface Props {
  tmdbId: number;
  showTitle: string;
  initialSeasons?: MediaItem["seasons"];
  isCloudActive?: boolean;
  onSignIn?: () => void;
}

function safeImageUrl(rawUrl?: string | null): string | null {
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

function normalizeInitialSeasons(raw?: MediaItem["seasons"]): TvSeasonSummary[] {
  if (!Array.isArray(raw) || raw.length === 0) return [];
  const regular: TvSeasonSummary[] = [];
  const specials: TvSeasonSummary[] = [];
  for (const s of raw) {
    if (s.season_number === undefined || s.season_number === null) continue;
    const epCount = Number(s.episode_count ?? 0);
    if (s.season_number === 0 && epCount <= 0) continue;
    const airDate = s.air_date ?? null;
    const year = airDate && /^\d{4}/.test(airDate) ? airDate.slice(0, 4) : null;
    const entry: TvSeasonSummary = {
      season_number: s.season_number,
      name: s.name || (s.season_number === 0 ? "Specials" : `Season ${s.season_number}`),
      air_date: airDate,
      year,
      episode_count: epCount,
      poster_url: null,
    };
    if (s.season_number === 0) {
      specials.push(entry);
    } else if (s.season_number > 0) {
      regular.push(entry);
    }
  }
  regular.sort((a, b) => a.season_number - b.season_number);
  return [...regular, ...specials];
}

function formatCode(seasonNumber: number, episodeNumber: number): string {
  return `S${String(seasonNumber).padStart(2, "0")}E${String(episodeNumber).padStart(2, "0")}`;
}

function getInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function CastAvatarGrid({ members }: { members: EpisodeCastMember[] }) {
  return (
    <div className="episode-cast-grid">
      {members.map((member, idx) => {
        const photo = safeImageUrl(member.profile_url);
        return (
          <div className="episode-cast-card" key={`${member.id ?? member.name}-${member.character ?? idx}-${idx}`}>
            {photo ? (
              <img className="episode-cast-photo" src={photo} alt={member.name} loading="lazy" />
            ) : (
              <div className="episode-cast-avatar-fallback" aria-hidden="true">
                {getInitials(member.name)}
              </div>
            )}
            <div className="episode-cast-info">
              <div className="episode-cast-name">{member.name}</div>
              {member.character ? <div className="episode-cast-role">{member.character}</div> : null}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function EpisodesViewer({ tmdbId, showTitle, initialSeasons, isCloudActive, onSignIn }: Props) {
  const auth = useOptionalAuth();
  const cloudActive = isCloudActive ?? (auth ? Boolean(auth.user && auth.sessionReady) : true);
  const spoiler = useSpoilerContext();
  const progress = spoiler?.getSeriesProgress(tmdbId);
  const policy: EffectiveSpoilerPolicy = spoiler
    ? spoiler.getEffectivePolicy(tmdbId)
    : resolveEffectivePolicy(null, "default");
  const isMutating = Boolean(spoiler?.mutatingShowIds[tmdbId]);

  const seededSeasons = useMemo(() => normalizeInitialSeasons(initialSeasons), [initialSeasons]);
  const [seasons, setSeasons] = useState<TvSeasonSummary[]>(seededSeasons);
  const [seasonsLoading, setSeasonsLoading] = useState(seededSeasons.length === 0);
  const [seasonsError, setSeasonsError] = useState<string | null>(null);

  const [selectedSeasonNum, setSelectedSeasonNum] = useState<number | null>(null);
  const [seasonData, setSeasonData] = useState<TvSeasonResponse | null>(null);
  const [seasonLoading, setSeasonLoading] = useState(false);
  const [seasonError, setSeasonError] = useState<string | null>(null);

  const [selectedEpisodeNum, setSelectedEpisodeNum] = useState<number | null>(null);
  const [episodeDetail, setEpisodeDetail] = useState<TvEpisodeDetail | null>(null);
  const [episodeLoading, setEpisodeLoading] = useState(false);
  const [episodeError, setEpisodeError] = useState<string | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [showExpanded, setShowExpanded] = useState(false);
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [confirmMarkThrough, setConfirmMarkThrough] = useState<{
    seasonNumber: number;
    episodeNumber: number;
  } | null>(null);

  const seasonCacheRef = useRef<Map<number, TvSeasonResponse>>(new Map());
  const episodeCacheRef = useRef<Map<string, TvEpisodeDetail>>(new Map());
  const seasonReqIdRef = useRef(0);
  const episodeReqIdRef = useRef(0);

  useEffect(() => {
    seasonCacheRef.current.clear();
    episodeCacheRef.current.clear();
  }, [
    policy.active,
    policy.hide_unwatched_images,
    policy.hide_unwatched_titles,
    policy.hide_future_summaries,
    policy.hide_future_season_artwork,
    policy.hide_future_cast,
    policy.protect_ai_content,
    progress?.revision,
  ]);

  useEffect(() => {
    seasonCacheRef.current.clear();
    episodeCacheRef.current.clear();
    setSelectedSeasonNum(null);
    setSeasonData(null);
    setSeasonError(null);
    setSelectedEpisodeNum(null);
    setEpisodeDetail(null);
    setEpisodeError(null);
    setMutationError(null);
    setShowExpanded(false);
    setRevealedKey(null);
    setConfirmMarkThrough(null);
    setSeasons(seededSeasons);
    setSeasonsError(null);

    let cancelled = false;
    if (!cloudActive || !navigator.onLine) {
      setSeasonsLoading(false);
      return;
    }

    setSeasonsLoading(seededSeasons.length === 0);
    api
      .tvSeasons(tmdbId)
      .then((res) => {
        if (cancelled) return;
        if (Array.isArray(res.seasons)) {
          setSeasons(res.seasons);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        if (seededSeasons.length === 0) {
          setSeasonsError(err?.message || "Failed to load seasons.");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setSeasonsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [tmdbId, seededSeasons, cloudActive]);

  const handleSelectSeason = async (seasonNumber: number, bypassCache = false) => {
    const reqId = ++seasonReqIdRef.current;
    setSelectedSeasonNum(seasonNumber);
    setSelectedEpisodeNum(null);
    setEpisodeDetail(null);
    setEpisodeError(null);
    setMutationError(null);
    setShowExpanded(false);
    setRevealedKey(null);
    setConfirmMarkThrough(null);
    setSeasonError(null);

    const memCached = !bypassCache ? seasonCacheRef.current.get(seasonNumber) : undefined;
    if (memCached) {
      setSeasonData(memCached);
      setSeasonLoading(false);
      return;
    }

    if (!cloudActive) {
      setSeasonData(null);
      setSeasonLoading(false);
      setSeasonError("Sign in to sync to load episode lists and guides.");
      return;
    }
    if (!navigator.onLine) {
      setSeasonData(null);
      setSeasonLoading(false);
      setSeasonError("Connect to the internet to load episodes for this season.");
      return;
    }

    setSeasonData(null);
    setSeasonLoading(true);
    try {
      const data = await api.tvSeasonEpisodes(tmdbId, seasonNumber);
      if (seasonReqIdRef.current !== reqId) return;
      seasonCacheRef.current.set(seasonNumber, data);
      setSeasonData(data);
    } catch (err: any) {
      if (seasonReqIdRef.current !== reqId) return;
      setSeasonError(err?.message || "Failed to load episodes for this season.");
    } finally {
      if (seasonReqIdRef.current === reqId) {
        setSeasonLoading(false);
      }
    }
  };

  const refreshSeasonQuietly = async (seasonNumber: number) => {
    if (!cloudActive || !navigator.onLine) return;
    const reqId = ++seasonReqIdRef.current;
    try {
      const data = await api.tvSeasonEpisodes(tmdbId, seasonNumber);
      if (seasonReqIdRef.current !== reqId) return;
      seasonCacheRef.current.set(seasonNumber, data);
      setSeasonData(data);
    } catch {
      // Non-fatal background refresh after episode mutation
    }
  };

  const loadEpisodeDetail = async (sNum: number, epNum: number, watchedHint?: boolean) => {
    const cacheKey = `${sNum}:${epNum}`;
    const reqId = ++episodeReqIdRef.current;

    setSelectedEpisodeNum(epNum);
    setShowExpanded(false);
    setConfirmMarkThrough(null);
    setEpisodeError(null);
    setMutationError(null);
    if (revealedKey && revealedKey !== cacheKey) {
      setRevealedKey(null);
    }

    const memCached = episodeCacheRef.current.get(cacheKey);
    const epWatched = progress
      ? isEpisodeWatchedInProgress(progress, sNum, epNum)
      : Boolean(watchedHint);
    const shouldBeProtected = policy.active && !epWatched;
    if (memCached && Boolean(memCached.spoiler_protected) === shouldBeProtected) {
      setEpisodeDetail(memCached);
      setEpisodeLoading(false);
      return;
    }

    if (!cloudActive) {
      setEpisodeDetail(null);
      setEpisodeLoading(false);
      setEpisodeError("Sign in to sync to load episode details.");
      return;
    }
    if (!navigator.onLine) {
      setEpisodeDetail(null);
      setEpisodeLoading(false);
      setEpisodeError("Connect to the internet to load episode details.");
      return;
    }

    setEpisodeDetail(null);
    setEpisodeLoading(true);
    try {
      const detail = await api.tvEpisodeDetail(tmdbId, sNum, epNum);
      if (episodeReqIdRef.current !== reqId) return;
      episodeCacheRef.current.set(cacheKey, detail);
      setEpisodeDetail(detail);
    } catch (err: any) {
      if (episodeReqIdRef.current !== reqId) return;
      setEpisodeError(err?.message || "Failed to load episode details.");
    } finally {
      if (episodeReqIdRef.current === reqId) {
        setEpisodeLoading(false);
      }
    }
  };

  const handleSelectEpisode = async (ep: TvEpisodeSummary) => {
    const sNum = ep.season_number ?? selectedSeasonNum;
    if (sNum === null || sNum === undefined) return;
    await loadEpisodeDetail(sNum, ep.episode_number, ep.watched);
  };

  const handleRevealEpisode = async () => {
    const sNum = episodeDetail?.season_number ?? selectedSeasonNum;
    const epNum = episodeDetail?.episode_number ?? selectedEpisodeNum;
    if (sNum === null || sNum === undefined || epNum === null || epNum === undefined) return;
    if (!cloudActive) {
      setEpisodeError("Sign in to sync to load episode details.");
      return;
    }
    if (!navigator.onLine) {
      setEpisodeError("Connect to the internet to load episode details.");
      return;
    }
    const key = `${sNum}:${epNum}`;
    const reqId = ++episodeReqIdRef.current;
    setEpisodeError(null);
    setMutationError(null);
    setEpisodeLoading(true);
    try {
      const detail = await api.tvEpisodeDetail(tmdbId, sNum, epNum, false, true);
      if (episodeReqIdRef.current !== reqId) return;
      setRevealedKey(key);
      setEpisodeDetail(detail);
    } catch (err: any) {
      if (episodeReqIdRef.current !== reqId) return;
      if (episodeDetail) {
        setMutationError(err?.message || "Failed to reveal episode details.");
      } else {
        setEpisodeError(err?.message || "Failed to reveal episode details.");
      }
    } finally {
      if (episodeReqIdRef.current === reqId) {
        setEpisodeLoading(false);
      }
    }
  };

  const handleRefreshEpisode = async () => {
    const sNum = episodeDetail?.season_number ?? selectedSeasonNum;
    const epNum = episodeDetail?.episode_number ?? selectedEpisodeNum;
    if (sNum === null || sNum === undefined || epNum === null || epNum === undefined) return;
    if (!cloudActive) {
      if (episodeDetail) {
        setMutationError("Sign in to sync to refresh episode details.");
      } else {
        setEpisodeError("Sign in to sync to refresh episode details.");
      }
      return;
    }
    if (!navigator.onLine) {
      if (episodeDetail) {
        setMutationError("Connect to the internet to refresh episode details.");
      } else {
        setEpisodeError("Connect to the internet to refresh episode details.");
      }
      return;
    }
    const cacheKey = `${sNum}:${epNum}`;
    const isRevealed = revealedKey === cacheKey;
    const reqId = ++episodeReqIdRef.current;
    setEpisodeError(null);
    setMutationError(null);
    setEpisodeLoading(true);
    try {
      const detail = await api.tvEpisodeDetail(tmdbId, sNum, epNum, true, isRevealed);
      if (episodeReqIdRef.current !== reqId) return;
      episodeCacheRef.current.set(cacheKey, detail);
      setEpisodeDetail(detail);
    } catch (err: any) {
      if (episodeReqIdRef.current !== reqId) return;
      if (episodeDetail) {
        setMutationError(err?.message || "Failed to refresh episode details.");
      } else {
        setEpisodeError(err?.message || "Failed to refresh episode details.");
      }
    } finally {
      if (episodeReqIdRef.current === reqId) {
        setEpisodeLoading(false);
      }
    }
  };

  const handleToggleEpisodeStatus = async (
    sNum: number,
    epNum: number,
    status: "watched" | "unwatched" | "skipped"
  ) => {
    if (!spoiler || isMutating) return;
    setMutationError(null);
    try {
      await spoiler.markEpisodeStatus(tmdbId, {
        season_number: sNum,
        episode_number: epNum,
        status,
        series_title: showTitle,
      });
    } catch (err: any) {
      setMutationError(err?.message || "Could not update episode progress.");
      return;
    }

    seasonCacheRef.current.delete(sNum);
    episodeCacheRef.current.delete(`${sNum}:${epNum}`);
    if (selectedSeasonNum === sNum) {
      void refreshSeasonQuietly(sNum);
    }
    if (selectedEpisodeNum === epNum && (episodeDetail?.season_number ?? selectedSeasonNum) === sNum) {
      const reqId = ++episodeReqIdRef.current;
      try {
        const refreshed = await api.tvEpisodeDetail(
          tmdbId,
          sNum,
          epNum,
          false,
          revealedKey === `${sNum}:${epNum}`
        );
        if (episodeReqIdRef.current !== reqId) return;
        episodeCacheRef.current.set(`${sNum}:${epNum}`, refreshed);
        setEpisodeDetail(refreshed);
      } catch {
        // Progress mutation already succeeded; keep current popup detail rendered.
      }
    }
  };

  const handleConfirmMarkThrough = async () => {
    if (!spoiler || !confirmMarkThrough || isMutating) return;
    const { seasonNumber: sNum, episodeNumber: epNum } = confirmMarkThrough;
    setMutationError(null);
    try {
      await spoiler.markWatchedThrough(tmdbId, {
        season_number: sNum,
        episode_number: epNum,
        series_title: showTitle,
      });
    } catch (err: any) {
      setMutationError(err?.message || "Could not mark episodes watched.");
      return;
    }

    setConfirmMarkThrough(null);
    seasonCacheRef.current.clear();
    episodeCacheRef.current.clear();
    if (selectedSeasonNum !== null) {
      void refreshSeasonQuietly(selectedSeasonNum);
    }
    if (selectedEpisodeNum !== null && selectedSeasonNum !== null) {
      const reqId = ++episodeReqIdRef.current;
      const targetSeason = selectedSeasonNum;
      const targetEp = selectedEpisodeNum;
      try {
        const refreshed = await api.tvEpisodeDetail(
          tmdbId,
          targetSeason,
          targetEp,
          false,
          revealedKey === `${targetSeason}:${targetEp}`
        );
        if (episodeReqIdRef.current !== reqId) return;
        episodeCacheRef.current.set(`${targetSeason}:${targetEp}`, refreshed);
        setEpisodeDetail(refreshed);
      } catch {
        // Progress mutation already succeeded; keep current popup detail rendered.
      }
    }
  };

  useEffect(() => {
    if (selectedEpisodeNum === null) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        episodeReqIdRef.current++;
        setSelectedEpisodeNum(null);
        setRevealedKey(null);
        setConfirmMarkThrough(null);
        setMutationError(null);
      }
    };
    window.addEventListener("keydown", handleKeyDown, true);
    return () => {
      window.removeEventListener("keydown", handleKeyDown, true);
    };
  }, [selectedEpisodeNum]);

  const closeEpisodePopup = () => {
    episodeReqIdRef.current++;
    setSelectedEpisodeNum(null);
    setRevealedKey(null);
    setConfirmMarkThrough(null);
    setMutationError(null);
  };

  const activePopupSeason = episodeDetail?.season_number ?? selectedSeasonNum;
  const activePopupEpisode = episodeDetail?.episode_number ?? selectedEpisodeNum;
  const activePopupKey =
    activePopupSeason !== null && activePopupEpisode !== null
      ? `${activePopupSeason}:${activePopupEpisode}`
      : "";
  const popupWatched =
    activePopupSeason !== null && activePopupEpisode !== null
      ? progress
        ? isEpisodeWatchedInProgress(progress, activePopupSeason, activePopupEpisode)
        : Boolean(episodeDetail?.watched)
      : false;
  const popupSkipped =
    activePopupSeason !== null && activePopupEpisode !== null
      ? isEpisodeSkippedInProgress(progress, activePopupSeason, activePopupEpisode)
      : false;
  const popupRevealed = Boolean(revealedKey && revealedKey === activePopupKey) || Boolean(episodeDetail?.revealed);
  const popupProtected = Boolean(
    episodeDetail?.spoiler_protected ?? (policy.active && !popupWatched && !popupRevealed)
  );
  const popupCanShowDetails = !popupProtected && canShowEpisodeContent(policy, popupWatched, popupRevealed);
  const popupReleased = isEpisodeReleased(episodeDetail?.air_date);

  const detailStillUrl =
    popupCanShowDetails && (!policy.active || !policy.hide_unwatched_images || popupWatched || popupRevealed)
      ? safeImageUrl(episodeDetail?.still_url || episodeDetail?.external_metadata?.still_url)
      : null;

  const isMetadataRefreshing = Boolean(
    popupCanShowDetails && episodeDetail?.cache_status === "refreshing"
  );
  const activeCanonicalKey = episodeDetail?.canonical_key || "";

  useEffect(() => {
    if (!isMetadataRefreshing || !activeCanonicalKey || !cloudActive || !navigator.onLine) {
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    let timerId: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    const MAX_POLL_ATTEMPTS = 3;
    const POLL_INTERVAL_MS = 2000;

    const runPoll = async () => {
      if (cancelled || attempts >= MAX_POLL_ATTEMPTS) return;
      attempts += 1;
      try {
        const statusRes = await api.episodeMetadataStatus(activeCanonicalKey, {
          signal: controller.signal,
        });
        if (cancelled) return;
        if (statusRes.cache_status === "fresh" && statusRes.external_metadata) {
          setEpisodeDetail((prev) => {
            if (!prev || prev.canonical_key !== activeCanonicalKey) return prev;
            const updated: TvEpisodeDetail = {
              ...prev,
              cache_status: "fresh",
              external_metadata: statusRes.external_metadata,
              still_url: prev.still_url || statusRes.external_metadata?.still_url || null,
            };
            const key = `${prev.season_number}:${prev.episode_number}`;
            episodeCacheRef.current.set(key, updated);
            return updated;
          });
          return;
        }
      } catch {
        if (cancelled) return;
      }

      if (!cancelled && attempts < MAX_POLL_ATTEMPTS) {
        timerId = setTimeout(() => {
          void runPoll();
        }, POLL_INTERVAL_MS);
      }
    };

    timerId = setTimeout(() => {
      void runPoll();
    }, POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      controller.abort();
      if (timerId !== null) {
        clearTimeout(timerId);
      }
    };
  }, [isMetadataRefreshing, activeCanonicalKey, cloudActive]);

  const suppressFutureAi = Boolean(
    episodeDetail?.future_ai_suppressed ||
      (policy.active && policy.protect_ai_content && !progress?.is_series_completed)
  );

  const primarySummaryText = popupCanShowDetails
    ? (episodeDetail?.summary || "").trim() || (episodeDetail?.extended_summary_own || "").trim()
    : "";
  const ownGuideText =
    popupCanShowDetails &&
    episodeDetail?.extended_summary_own?.trim() &&
    episodeDetail.extended_summary_own.trim() !== primarySummaryText &&
    episodeDetail.extended_summary_own.trim() !== (episodeDetail.expanded_description || "").trim()
      ? episodeDetail.extended_summary_own.trim()
      : "";
  const externalSynopsis =
    popupCanShowDetails &&
    episodeDetail?.external_metadata?.synopsis?.trim() &&
    episodeDetail.external_metadata.synopsis.trim() !== primarySummaryText &&
    episodeDetail.external_metadata.synopsis.trim() !== (episodeDetail?.extended_summary_own || "").trim()
      ? episodeDetail.external_metadata.synopsis.trim()
      : "";
  const externalProviders = popupCanShowDetails
    ? episodeDetail?.external_metadata?.streaming_providers ?? []
    : [];
  const externalProviderName = popupCanShowDetails
    ? (episodeDetail?.external_metadata?.provider_name || "").trim()
    : "";
  const sanitizedCitationsHtml = useMemo(
    () =>
      popupCanShowDetails
        ? sanitizeAttributionHtml(episodeDetail?.external_metadata?.citations_html)
        : "",
    [popupCanShowDetails, episodeDetail?.external_metadata?.citations_html]
  );
  const sanitizedSearchSuggestionsHtml = useMemo(
    () =>
      popupCanShowDetails
        ? sanitizeAttributionHtml(episodeDetail?.external_metadata?.search_suggestions_html)
        : "",
    [popupCanShowDetails, episodeDetail?.external_metadata?.search_suggestions_html]
  );
  const hasExternalAttribution = Boolean(
    popupCanShowDetails &&
      episodeDetail?.external_metadata &&
      (externalSynopsis ||
        externalProviders.length > 0 ||
        externalProviderName ||
        sanitizedCitationsHtml ||
        sanitizedSearchSuggestionsHtml)
  );

  const distinctSpoilerRecap =
    popupCanShowDetails &&
    episodeDetail?.expanded_description?.trim() &&
    episodeDetail.expanded_description.trim() !== (episodeDetail.summary || "").trim()
      ? episodeDetail.expanded_description.trim()
      : "";
  const funnyLines = popupCanShowDetails ? episodeDetail?.funny_lines ?? [] : [];
  const futureReferences = popupCanShowDetails && !suppressFutureAi ? episodeDetail?.future_references ?? [] : [];
  const contradictions = popupCanShowDetails && !suppressFutureAi ? episodeDetail?.contradictions ?? [] : [];
  const productionNotes = popupCanShowDetails ? (episodeDetail?.production_notes || "").trim() : "";
  const hasExpandedContent = Boolean(
    distinctSpoilerRecap ||
      funnyLines.length > 0 ||
      futureReferences.length > 0 ||
      contradictions.length > 0 ||
      productionNotes
  );

  const safePopupTitle = episodeDetail
    ? popupCanShowDetails || !policy.hide_unwatched_titles
      ? episodeDetail.name
      : `Episode ${episodeDetail.episode_number}`
    : selectedEpisodeNum !== null
    ? `Episode ${selectedEpisodeNum}`
    : "Episode details";

  const episodePopupNode =
    selectedEpisodeNum !== null ? (
      <div
        className="episode-popup-overlay"
        onClick={(e) => {
          e.stopPropagation();
          closeEpisodePopup();
        }}
      >
        <div
          className="episode-popup-dialog"
          role="dialog"
          aria-modal="true"
          aria-label={popupCanShowDetails && episodeDetail ? `${episodeDetail.name} details` : "Episode details"}
          aria-live="polite"
          onClick={(e) => e.stopPropagation()}
        >
          <div className="episode-popup-topbar">
            <span className="episode-popup-kicker">{showTitle}</span>
            <div className="episode-popup-actions">
              {popupCanShowDetails ? (
                <button
                  type="button"
                  className="icon-button episode-popup-refresh-btn"
                  onClick={handleRefreshEpisode}
                  disabled={episodeLoading}
                  aria-label="Refresh episode details"
                  title="Re-fetch and update saved episode guide"
                >
                  ↻ Refresh
                </button>
              ) : null}
              <button
                type="button"
                className="icon-button episode-popup-close-btn"
                onClick={closeEpisodePopup}
                aria-label="Close episode details"
              >
                × Close
              </button>
            </div>
          </div>

          {episodeLoading ? (
            <p className="episodes-status-msg">Loading episode information…</p>
          ) : episodeError ? (
            <div className="episodes-error-block">
              <p className="episodes-error-msg" role="alert">
                {episodeError}
              </p>
              {selectedSeasonNum !== null && selectedEpisodeNum !== null ? (
                <button
                  type="button"
                  className="pill-button secondary"
                  onClick={() => void loadEpisodeDetail(selectedSeasonNum, selectedEpisodeNum)}
                >
                  Retry
                </button>
              ) : null}
            </div>
          ) : episodeDetail ? (
            <>
              <div className="episode-detail-header">
                {detailStillUrl ? (
                  <img
                    className="episode-detail-still"
                    src={detailStillUrl}
                    alt={`${safePopupTitle} cover`}
                  />
                ) : (
                  <SpoilerSafeArtwork
                    variant="still"
                    label={`Episode ${episodeDetail.episode_number}`}
                    className="episode-detail-still-protected"
                  />
                )}
                <div className="episode-detail-title-block">
                  <div className="episode-detail-badges">
                    <span className="episode-detail-code">
                      {formatCode(episodeDetail.season_number, episodeDetail.episode_number)}
                    </span>
                    {popupWatched ? (
                      <span className="episode-state-badge is-watched">Watched</span>
                    ) : popupSkipped ? (
                      <span className="episode-state-badge is-skipped">Skipped</span>
                    ) : !popupReleased ? (
                      <span className="episode-state-badge is-upcoming">Unreleased</span>
                    ) : (
                      <span className="episode-state-badge is-unwatched">Unwatched</span>
                    )}
                    {popupCanShowDetails && episodeDetail.cached ? (
                      <span className="episode-cached-badge" title="Loaded instantly from saved database">
                        ⚡ Saved in DB
                      </span>
                    ) : null}
                    {isMetadataRefreshing ? (
                      <span className="episode-refreshing-badge" role="status">
                        Updating episode details...
                      </span>
                    ) : null}
                  </div>
                  <h5 className="episode-detail-title">{safePopupTitle}</h5>
                  <div className="episode-detail-meta">
                    {episodeDetail.air_date ? <span>Aired: {episodeDetail.air_date}</span> : null}
                    {episodeDetail.runtime ? <span>{episodeDetail.runtime} min</span> : null}
                    {popupCanShowDetails && episodeDetail.vote_average ? (
                      <span>★ {episodeDetail.vote_average.toFixed(1)}</span>
                    ) : null}
                  </div>
                </div>
              </div>

              {mutationError ? (
                <p className="episodes-error-msg" role="alert">
                  {mutationError}
                </p>
              ) : null}

              {spoiler ? (
                <div className="episode-progress-controls">
                  {popupWatched ? (
                    <button
                      type="button"
                      className="pill-button secondary"
                      disabled={isMutating}
                      onClick={() =>
                        void handleToggleEpisodeStatus(
                          episodeDetail.season_number,
                          episodeDetail.episode_number,
                          "unwatched"
                        )
                      }
                    >
                      Mark unwatched
                    </button>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="pill-button primary"
                        disabled={isMutating || !popupReleased}
                        title={
                          popupReleased
                            ? "Mark this episode watched"
                            : "Unreleased episodes cannot be marked watched"
                        }
                        onClick={() =>
                          void handleToggleEpisodeStatus(
                            episodeDetail.season_number,
                            episodeDetail.episode_number,
                            "watched"
                          )
                        }
                      >
                        {popupReleased ? "Mark watched" : "Not yet released"}
                      </button>
                      {popupReleased ? (
                        <button
                          type="button"
                          className="pill-button secondary"
                          disabled={isMutating}
                          onClick={() =>
                            void handleToggleEpisodeStatus(
                              episodeDetail.season_number,
                              episodeDetail.episode_number,
                              popupSkipped ? "unwatched" : "skipped"
                            )
                          }
                        >
                          {popupSkipped ? "Unskip" : "Skip episode"}
                        </button>
                      ) : null}
                    </>
                  )}
                  {episodeDetail.season_number > 0 && popupReleased ? (
                    <button
                      type="button"
                      className="pill-button secondary"
                      disabled={isMutating}
                      onClick={() =>
                        setConfirmMarkThrough({
                          seasonNumber: episodeDetail.season_number,
                          episodeNumber: episodeDetail.episode_number,
                        })
                      }
                    >
                      Mark watched through here
                    </button>
                  ) : null}
                </div>
              ) : null}

              {confirmMarkThrough ? (
                <div className="episode-confirm-box" role="alertdialog" aria-label="Confirm bulk progress update">
                  <p>
                    Mark all released regular episodes through{" "}
                    <strong>{formatCode(confirmMarkThrough.seasonNumber, confirmMarkThrough.episodeNumber)}</strong> as
                    watched?
                  </p>
                  <div className="episode-confirm-actions">
                    <button
                      type="button"
                      className="pill-button primary"
                      disabled={isMutating}
                      onClick={() => void handleConfirmMarkThrough()}
                    >
                      Confirm
                    </button>
                    <button
                      type="button"
                      className="pill-button secondary"
                      onClick={() => setConfirmMarkThrough(null)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : null}

              {!popupCanShowDetails ? (
                <div className="episode-protected-notice">
                  <p>
                    <strong>Spoiler protection is active.</strong> Episode title, artwork, summary, cast, and trivia are
                    hidden until you watch this episode.
                  </p>
                  <button
                    type="button"
                    className="pill-button secondary"
                    onClick={() => void handleRevealEpisode()}
                  >
                    Reveal episode details
                  </button>
                </div>
              ) : (
                <>
                  <div className="episode-detail-section">
                    <h6>Summary</h6>
                    <p className="episode-summary-text">{primarySummaryText}</p>
                    {ownGuideText ? (
                      <div className="episode-own-guide">
                        {ownGuideText.split(/\n{2,}/).map((para, idx) => (
                          <p key={idx} className="episode-summary-text">
                            {para}
                          </p>
                        ))}
                      </div>
                    ) : null}
                    {hasExternalAttribution ? (
                      <div className="episode-attribution-block">
                        {externalSynopsis ? (
                          <p className="episode-external-synopsis">{externalSynopsis}</p>
                        ) : null}
                        {externalProviders.length > 0 ? (
                          <div className="episode-streaming-providers">
                            {externalProviders.map((prov, idx) => (
                              <span key={`${prov.name}-${prov.type ?? idx}`} className="episode-provider-pill">
                                {prov.name}
                              </span>
                            ))}
                          </div>
                        ) : null}
                        {externalProviderName ? (
                          <div className="episode-provider-attribution">
                            <span className="episode-provider-badge">Metadata via {externalProviderName}</span>
                          </div>
                        ) : null}
                        {sanitizedCitationsHtml ? (
                          <div
                            className="episode-citations-html"
                            dangerouslySetInnerHTML={{ __html: sanitizedCitationsHtml }}
                          />
                        ) : null}
                        {sanitizedSearchSuggestionsHtml ? (
                          <div
                            className="episode-search-suggestions-html"
                            dangerouslySetInnerHTML={{ __html: sanitizedSearchSuggestionsHtml }}
                          />
                        ) : null}
                      </div>
                    ) : null}
                    {hasExpandedContent ? (
                      <div className="episode-expanded-controls">
                        <button
                          type="button"
                          className="pill-button secondary episode-expand-btn"
                          aria-expanded={showExpanded}
                          onClick={() => setShowExpanded((prev) => !prev)}
                        >
                          {showExpanded ? "Hide Expanded Description" : "Show Expanded Description & Deep Dive"}
                        </button>
                        {showExpanded ? (
                          <div className="episode-expanded-box">
                            {distinctSpoilerRecap ? (
                              <div className="episode-deepdive-block">
                                <div className="episode-deepdive-heading">Full Spoiler Recap</div>
                                {distinctSpoilerRecap.split(/\n{2,}/).map((para, idx) => (
                                  <p key={idx}>{para}</p>
                                ))}
                              </div>
                            ) : null}

                            {funnyLines.length > 0 ? (
                              <div className="episode-deepdive-block">
                                <div className="episode-deepdive-heading">Funny &amp; Memorable Lines</div>
                                <ul className="episode-quotes-list">
                                  {funnyLines.map((line, idx) => (
                                    <li key={idx}>{line}</li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}

                            {futureReferences.length > 0 ? (
                              <div className="episode-deepdive-block">
                                <div className="episode-deepdive-heading">Callbacks &amp; Future Episode References</div>
                                <ul className="episode-deepdive-list">
                                  {futureReferences.map((refItem, idx) => (
                                    <li key={idx}>{refItem}</li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}

                            {contradictions.length > 0 ? (
                              <div className="episode-deepdive-block">
                                <div className="episode-deepdive-heading">Continuity Goofs &amp; Contradictions</div>
                                <ul className="episode-deepdive-list">
                                  {contradictions.map((item, idx) => (
                                    <li key={idx}>{item}</li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}

                            {productionNotes ? (
                              <div className="episode-deepdive-block">
                                <div className="episode-deepdive-heading">Credits &amp; Behind the Scenes</div>
                                {productionNotes.split(/\n{2,}/).map((para, idx) => (
                                  <p key={idx}>{para}</p>
                                ))}
                              </div>
                            ) : null}

                            {!episodeDetail.ai_enriched ? (
                              <p className="episode-ai-hint">
                                AI trivia isn&apos;t loaded for this episode yet. Click <strong>↻ Refresh</strong> to try generating AI funny lines and trivia.
                              </p>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  <div className="episode-detail-section">
                    <h6>Easter Eggs &amp; Trivia</h6>
                    {episodeDetail.easter_eggs.length > 0 ? (
                      <ul className="episode-easter-eggs">
                        {episodeDetail.easter_eggs.map((egg, idx) => (
                          <li key={idx}>{egg}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="episodes-status-msg">No easter eggs recorded for this episode yet.</p>
                    )}
                  </div>

                  <div className="episode-detail-section">
                    <h6>Guest Actors ({episodeDetail.guest_stars.length})</h6>
                    {episodeDetail.guest_stars.length > 0 ? (
                      <CastAvatarGrid members={episodeDetail.guest_stars} />
                    ) : (
                      <p className="episodes-status-msg">No guest actors credited for this episode.</p>
                    )}
                  </div>

                  <div className="episode-detail-section">
                    <h6>Main Cast ({episodeDetail.cast.length})</h6>
                    {episodeDetail.cast.length > 0 ? (
                      <CastAvatarGrid members={episodeDetail.cast} />
                    ) : (
                      <p className="episodes-status-msg">No main cast credits listed.</p>
                    )}
                  </div>
                </>
              )}
            </>
          ) : null}
        </div>
      </div>
    ) : null;

  return (
    <section className="panel episodes-viewer" aria-label={`${showTitle} Episodes Viewer`}>
      <div className="episodes-viewer-header">
        <div>
          <h4 style={{ margin: 0 }}>Episodes Guide</h4>
          <p className="episodes-viewer-subtitle">
            {policy.active
              ? "Unwatched episodes are spoiler-protected. Select an episode to mark progress or reveal details."
              : "Select a season to browse episodes, covers, summaries, easter eggs, and full guest cast."}
          </p>
        </div>
      </div>

      {!cloudActive && (
        <div
          className="episodes-auth-notice"
          role="status"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "12px",
            flexWrap: "wrap",
            marginBottom: "12px",
          }}
        >
          <p className="episodes-status-msg" style={{ margin: 0 }}>
            Sign in to sync to load full episode lists and guides.
          </p>
          {onSignIn ? (
            <button type="button" className="pill-button secondary" onClick={onSignIn}>
              Sign in to sync
            </button>
          ) : null}
        </div>
      )}

      {seasonsLoading && seasons.length === 0 ? (
        <p className="episodes-status-msg">Loading seasons…</p>
      ) : seasonsError ? (
        <p className="episodes-error-msg">{seasonsError}</p>
      ) : seasons.length === 0 ? (
        <p className="episodes-status-msg">No season or episode data available yet.</p>
      ) : (
        <div className="episodes-year-pills" role="tablist" aria-label="Select year or season">
          {seasons.map((season) => {
            const isSelected = selectedSeasonNum === season.season_number;
            const yearLabel =
              season.season_number === 0
                ? season.year
                  ? `Specials (${season.year})`
                  : "Specials"
                : season.year || season.name;
            const subLabel =
              season.season_number === 0
                ? `${season.episode_count} ep`
                : season.year
                ? `S${season.season_number}`
                : `${season.episode_count} ep`;

            return (
              <button
                key={season.season_number}
                type="button"
                role="tab"
                aria-selected={isSelected}
                className={`episodes-year-pill ${isSelected ? "active" : ""}`}
                onClick={() => handleSelectSeason(season.season_number)}
              >
                <span className="episodes-year-main">{yearLabel}</span>
                <span className="episodes-year-sub">{subLabel}</span>
              </button>
            );
          })}
        </div>
      )}

      {selectedSeasonNum !== null && (
        <div className="episodes-season-stage">
          {seasonLoading ? (
            <p className="episodes-status-msg">Loading episodes…</p>
          ) : seasonError ? (
            <p className="episodes-error-msg">{seasonError}</p>
          ) : seasonData && seasonData.episodes.length > 0 ? (
            <>
              <div className="episodes-season-meta">
                <strong>
                  {seasonData.name}
                  {seasonData.year ? ` (${seasonData.year})` : ""}
                </strong>
                <span>{seasonData.episodes.length} episodes</span>
              </div>

              <div className="episodes-grid">
                {seasonData.episodes.map((ep) => {
                  const sNum = ep.season_number ?? selectedSeasonNum;
                  const isActive = selectedEpisodeNum === ep.episode_number && selectedSeasonNum === sNum;
                  const epWatched = progress
                    ? isEpisodeWatchedInProgress(progress, sNum, ep.episode_number)
                    : Boolean(ep.watched);
                  const epSkipped = progress
                    ? isEpisodeSkippedInProgress(progress, sNum, ep.episode_number)
                    : Boolean(ep.skipped);
                  const epUpNext = Boolean(
                    progress?.next_episode
                      ? progress.next_episode.season_number === sNum &&
                          progress.next_episode.episode_number === ep.episode_number
                      : ep.is_up_next
                  );
                  const epProtected = policy.active && !epWatched;
                  const showStill = !epProtected || !policy.hide_unwatched_images;
                  const stillUrl = showStill ? safeImageUrl(ep.still_url) : null;
                  const code = formatCode(sNum, ep.episode_number);
                  const safeTitle = getSafeEpisodeTitle(ep, policy, epWatched, false);

                  return (
                    <button
                      key={`${sNum}-${ep.episode_number}`}
                      type="button"
                      className={`episode-card ${isActive ? "active" : ""} ${epUpNext ? "is-up-next" : ""} ${
                        epWatched ? "is-watched" : ""
                      }`}
                      onClick={() => handleSelectEpisode(ep)}
                    >
                      <div className="episode-still-wrapper">
                        {stillUrl ? (
                          <img src={stillUrl} alt={`${safeTitle} cover`} loading="lazy" />
                        ) : epProtected ? (
                          <SpoilerSafeArtwork
                            variant="still"
                            label={`Episode ${ep.episode_number}`}
                            sublabel={epUpNext ? "Up Next" : undefined}
                          />
                        ) : (
                          <div className="episode-still-placeholder">{code}</div>
                        )}
                        <span className="episode-code-badge">{code}</span>
                        {epWatched ? (
                          <span className="episode-status-pill is-watched">Watched</span>
                        ) : epUpNext ? (
                          <span className="episode-status-pill is-up-next">Up Next</span>
                        ) : epSkipped ? (
                          <span className="episode-status-pill is-skipped">Skipped</span>
                        ) : null}
                      </div>
                      <div className="episode-card-body">
                        <div className="episode-card-title">{safeTitle}</div>
                        <div className="episode-card-meta">
                          {ep.air_date ? <span>{ep.air_date}</span> : null}
                          {ep.runtime ? <span>{ep.runtime}m</span> : null}
                          {!epProtected && ep.vote_average ? <span>★ {ep.vote_average.toFixed(1)}</span> : null}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            </>
          ) : seasonData ? (
            <p className="episodes-status-msg">No episodes listed for this season.</p>
          ) : null}
        </div>
      )}

      {episodePopupNode
        ? typeof document !== "undefined"
          ? createPortal(episodePopupNode, document.body)
          : episodePopupNode
        : null}
    </section>
  );
}
