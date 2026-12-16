import { FormEvent, Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { liveQuery } from "dexie";
import { api } from "../api";
import { AgentLoginBriefing } from "../components/AgentLoginBriefing";
import { MediaCard } from "../components/MediaCard";
import { MediaCardSkeleton } from "../components/MediaCardSkeleton";
import { SearchHeader } from "../components/SearchHeader";
import { SyncStatusBar } from "../components/SyncStatusBar";
import { Tabs, TabType } from "../components/Tabs";
import { MobileBottomNav } from "../components/MobileBottomNav";
import { useAuth } from "../context/AuthContext";
import { SpoilerProvider, useSpoilerContext } from "../context/SpoilerContext";
import { ContinueWatchingSection } from "../components/ContinueWatchingSection";
import { SpoilerSafeArtwork } from "../components/SpoilerSafeArtwork";
import { canShowTvArtwork } from "../utils/spoilerPolicy";
import { StarRating } from "../components/StarRating";
import { toLocalDateKey } from "../services/sportsService";

const AgentModal = lazy(() => import("../components/AgentModal").then((m) => ({ default: m.AgentModal })));
const DetailModal = lazy(() => import("../components/DetailModal").then((m) => ({ default: m.DetailModal })));
const BatchRateModal = lazy(() => import("../components/BatchRateModal").then((m) => ({ default: m.BatchRateModal })));
const SportsTab = lazy(() => import("../components/SportsTab").then((m) => ({ default: m.SportsTab })));
const SportsSetupModal = lazy(() =>
  import("../components/SportsTab").then((m) => ({ default: m.SportsSetupModal }))
);
const SportsGameDetailModal = lazy(() =>
  import("../components/SportsGameDetailModal").then((m) => ({ default: m.SportsGameDetailModal }))
);
import { localMovieToRatedMovie, localMovieToWatchlistItem, movieService, normalizePosterPath } from "../services/movieService";
import { db } from "../db/cinequeueDb";
import { DEFAULT_CATALOG, smallLogo, sportsService } from "../services/sportsService";
import { syncService } from "../services/syncService";
import { formatPosterUrl } from "../utils/mediaUtils";
import { buildQueueAvailabilityStatus, sortQueueItems } from "../utils/queueStatusUtils";
import { launchStreamUrl, resolveMediaPlayTarget } from "../utils/streamingLauncher";
import type {
  MediaDetails,
  MediaItem,
  RatedMovie,
  SearchFilterState,
  SportsCatalog,
  SportsGame,
  SportsPreferences,
  WatchlistItem,
} from "../types";

const initialSearchFilters: SearchFilterState = {
  query: "",
  actors: [],
  director: "",
  yearType: "any",
  mediaType: "all",
};

const TABS: { id: TabType; label: string }[] = [
  { id: "watchlist", label: "My Queue" },
  { id: "to-watch", label: "To Watch" },
  { id: "sports", label: "Sports" },
  { id: "following", label: "Monitoring" },
  { id: "library", label: "My Library" },
  { id: "rated", label: "My Ratings" },
  { id: "upcoming", label: "Upcoming" },
  { id: "theatres", label: "In Theatres" },
  { id: "on-air", label: "TV On Air" },
  { id: "trending", label: "Trending" },
];

const DROP_TARGET_TABS: TabType[] = ["watchlist", "to-watch", "following"];

export function CinequeueDashboard({ onSignIn }: { onSignIn?: () => void }) {
  const existingSpoiler = useSpoilerContext();
  const { user, sessionReady, localOwnerId } = useAuth();
  if (!existingSpoiler) {
    return (
      <SpoilerProvider key={localOwnerId} ownerId={localOwnerId} isCloudActive={Boolean(user && sessionReady)}>
        <CinequeueDashboardInner onSignIn={onSignIn} />
      </SpoilerProvider>
    );
  }
  return <CinequeueDashboardInner onSignIn={onSignIn} />;
}

function CinequeueDashboardInner({ onSignIn }: { onSignIn?: () => void }) {
  const spoiler = useSpoilerContext();
  const { user: cloudUser, firebaseUser, authInitialized, logout, localOwnerId, sessionReady, error: authError, useDeviceWorkspace } = useAuth();
  const ownerId = localOwnerId;
  const user = sessionReady && cloudUser?.uid === ownerId ? cloudUser : null;

  const [tab, setTab] = useState<TabType>("watchlist");
  const [query, setQuery] = useState("");
  const [searchFilters, setSearchFilters] = useState<SearchFilterState>(initialSearchFilters);
  const [remoteItems, setRemoteItems] = useState<MediaItem[]>([]);
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>(() => movieService.getInstantWatchlist(ownerId));
  const [ratedMovies, setRatedMovies] = useState<RatedMovie[]>(() => movieService.getInstantRatings(ownerId));
  const [selected, setSelected] = useState<MediaDetails | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isBatchRateModalOpen, setIsBatchRateModalOpen] = useState(false);
  const [sportsCatalog, setSportsCatalog] = useState<SportsCatalog>(DEFAULT_CATALOG);
  const [sportsGames, setSportsGames] = useState<SportsGame[]>(() => sportsService.getInstantSchedule(ownerId));
  const [sportsPrefs, setSportsPrefs] = useState<SportsPreferences>(() => sportsService.getInstantPreferences(ownerId));
  const [sportsLoading, setSportsLoading] = useState(false);
  const [selectedSportsGameId, setSelectedSportsGameId] = useState<string | null>(null);
  const [draggedItem, setDraggedItem] = useState<MediaItem | null>(null);
  const [dragOverDockTab, setDragOverDockTab] = useState<TabType | null>(null);
  const [statusToast, setStatusToast] = useState<{ message: string; targetTab?: TabType } | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const enrichedShows = useRef(new Set<string>());
  const detailRequestIdRef = useRef(0);
  const detailAbortRef = useRef<AbortController | null>(null);
  const ownerIdRef = useRef(ownerId);
  ownerIdRef.current = ownerId;
  const tabRef = useRef(tab);
  tabRef.current = tab;
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const immediateSearchRef = useRef(false);
  const sportsRequestIdRef = useRef(0);
  const sportsNetworkFetchedRef = useRef<{ ownerId: string; withCloud: boolean } | null>(null);
  const spoilerPrefSignatureRef = useRef<string | null>(null);
  const [discoverySpoilerVersion, setDiscoverySpoilerVersion] = useState(0);
  const consumedSpoilerVersionRef = useRef(0);

  const closeDetails = useCallback(() => {
    detailRequestIdRef.current++;
    detailAbortRef.current?.abort();
    detailAbortRef.current = null;
    setSelected(null);
  }, []);
  const queueKeys = useMemo(
    () => new Set(watchlist.filter((item) => !item.is_owned && (item.status === "queue" || !item.status)).map((item) => `${item.media_type}:${item.tmdb_id ?? item.id}`)),

    [watchlist],
  );

  const toWatchKeys = useMemo(
    () => new Set(watchlist.filter((item) => !item.is_owned && item.status === "to_watch").map((item) => `${item.media_type}:${item.tmdb_id ?? item.id}`)),
    [watchlist],
  );

  const followingKeys = useMemo(
    () => new Set(watchlist.filter((item) => !item.is_owned && item.status === "following").map((item) => `${item.media_type}:${item.tmdb_id ?? item.id}`)),
    [watchlist],
  );

  const libraryKeys = useMemo(
    () => new Set(watchlist.filter((item) => item.is_owned).map((item) => `${item.media_type}:${item.tmdb_id ?? item.id}`)),
    [watchlist],
  );

  const watchlistByKey = useMemo(() => {
    const map = new Map<string, WatchlistItem>();
    for (const item of watchlist) {
      map.set(`${item.media_type}:${item.tmdb_id ?? item.id}`, item);
    }
    return map;
  }, [watchlist]);

  const reloadFromDb = useCallback(async () => {
    const targetOwner = ownerId;
    const [allMovies, localSportsPrefs] = await Promise.all([
      movieService.getMoviesForOwner(targetOwner),
      sportsService.getLocalPreferences(targetOwner),
    ]);
    if (ownerIdRef.current !== targetOwner) return;
    setWatchlist(allMovies.map(localMovieToWatchlistItem));
    setRatedMovies(
      allMovies
        .filter((m) => typeof m.rating === "number" && m.rating > 0)
        .map(localMovieToRatedMovie)
    );
    setSportsPrefs(localSportsPrefs);
  }, [ownerId]);

  const loadSportsData = useCallback(async (forceRefresh = false) => {
    const reqId = ++sportsRequestIdRef.current;
    const targetOwner = ownerId;
    const isCloudAuth = Boolean(user);
    sportsNetworkFetchedRef.current = { ownerId: targetOwner, withCloud: isCloudAuth };
    setSportsLoading(true);
    try {
      const [prefs, cat, sched] = await Promise.all([
        isCloudAuth
          ? sportsService.syncPreferencesFromServer(targetOwner)
          : sportsService.getLocalPreferences(targetOwner),
        sportsService.getCatalog(isCloudAuth),
        sportsService.getSchedule(undefined, forceRefresh, isCloudAuth, targetOwner),
      ]);
      if (reqId !== sportsRequestIdRef.current || ownerIdRef.current !== targetOwner) return;
      setSportsPrefs(prefs);
      setSportsCatalog(cat);
      setSportsGames(sched);
    } catch (err) {
      console.warn("Could not load sports schedule:", err);
    } finally {
      if (reqId === sportsRequestIdRef.current) {
        setSportsLoading(false);
      }
    }
  }, [ownerId, user]);

  const refreshSportsScheduleOnly = useCallback(async (forceRefresh = false) => {
    const reqId = ++sportsRequestIdRef.current;
    const targetOwner = ownerId;
    setSportsLoading(true);
    try {
      const isCloudAuth = Boolean(user);
      const sched = await sportsService.getSchedule(undefined, forceRefresh, isCloudAuth, targetOwner);
      if (reqId !== sportsRequestIdRef.current || ownerIdRef.current !== targetOwner) return;
      setSportsGames(sched);
    } catch (err) {
      console.warn("Could not refresh sports schedule:", err);
    } finally {
      if (reqId === sportsRequestIdRef.current) {
        setSportsLoading(false);
      }
    }
  }, [ownerId, user]);

  // On mount / owner change, load local sports preferences & instant schedule without blocking startup network.
  useEffect(() => {
    let active = true;
    const targetOwner = ownerId;
    setSportsPrefs(sportsService.getInstantPreferences(targetOwner));
    setSportsGames(sportsService.getInstantSchedule(targetOwner));
    void sportsService.getLocalPreferences(targetOwner).then((prefs) => {
      if (active && ownerIdRef.current === targetOwner) {
        setSportsPrefs(prefs);
      }
    });

    // Defer background sports refresh until browser is idle (or 3s) for the Tonight strip.
    if (sportsNetworkFetchedRef.current?.ownerId === targetOwner) {
      return () => {
        active = false;
      };
    }

    const triggerIdleSportsLoad = () => {
      if (!active || ownerIdRef.current !== targetOwner) return;
      if (sportsNetworkFetchedRef.current?.ownerId === targetOwner) return;
      void loadSportsData(false);
    };

    const win = window as Window & {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    let idleId: number | undefined;
    let timerId: number | undefined;
    if (typeof win.requestIdleCallback === "function") {
      idleId = win.requestIdleCallback(triggerIdleSportsLoad, { timeout: 3000 });
    } else {
      timerId = window.setTimeout(triggerIdleSportsLoad, 3000);
    }

    return () => {
      active = false;
      if (idleId !== undefined && typeof win.cancelIdleCallback === "function") {
        win.cancelIdleCallback(idleId);
      }
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
      }
    };
    // Intentionally omit `user` / `loadSportsData`: changing from null -> user must NOT trigger
    // sports network requests unless the Sports tab is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ownerId]);

  useEffect(() => {
    if (tab !== "sports") return;
    const fetched = sportsNetworkFetchedRef.current;
    const isCloudAuth = Boolean(user);
    if (!fetched || fetched.ownerId !== ownerId || (isCloudAuth && !fetched.withCloud)) {
      void loadSportsData(false);
      return;
    }
    if (sportsService.isScheduleStale(ownerId, 60_000)) {
      void refreshSportsScheduleOnly(false);
    }
  }, [tab, ownerId, user, loadSportsData, refreshSportsScheduleOnly]);

  const handleSaveSportsPrefs = useCallback(
    async (
      patch: Partial<SportsPreferences> | ((current: SportsPreferences) => Partial<SportsPreferences>)
    ) => {
      const saved = await sportsService.savePreferences(ownerId, patch, Boolean(user));
      if (ownerIdRef.current === ownerId) {
        setSportsPrefs(saved);
      }
    },
    [ownerId, user]
  );

  const prevOwnerEffectRef = useRef<string | null>(ownerId);
  useEffect(() => {
    syncService.setWorkspaceOwner(ownerId);
    if (prevOwnerEffectRef.current !== ownerId) {
      prevOwnerEffectRef.current = ownerId;
      setWatchlist(movieService.getInstantWatchlist(ownerId));
      setRatedMovies(movieService.getInstantRatings(ownerId));
      setSportsPrefs(sportsService.getInstantPreferences(ownerId));
      setSportsGames(sportsService.getInstantSchedule(ownerId));
    }
    const subscription = liveQuery(() => movieService.getMoviesForOwner(ownerId)).subscribe({
      next: (allMovies) => {
        setWatchlist(allMovies.map(localMovieToWatchlistItem));
        setRatedMovies(
          allMovies
            .filter((m) => typeof m.rating === "number" && m.rating > 0)
            .map(localMovieToRatedMovie)
        );
      },
      error: (err) => setError(`Device storage unavailable: ${String(err)}`),
    });
    return () => subscription.unsubscribe();
  }, [ownerId]);

  const loadWatchlist = useCallback(async () => {
    try {
      if (user && navigator.onLine) await syncService.triggerSync(ownerId);
      await reloadFromDb();
    } catch (err) {
      console.error("Failed to load watchlist from server:", err);
      await reloadFromDb();
    }
  }, [user, ownerId, reloadFromDb]);

  // The provider owns cloud startup; local mutations wake the shared worker.
  const userUid = user?.uid ?? null;
  useEffect(() => {
    if (userUid && navigator.onLine) {
      void syncService.triggerSync(ownerId);
    }
  }, [userUid, ownerId]);

  useEffect(() => {
    if (!user || tab !== "rated") return;
    if (navigator.onLine) {
      void syncService.triggerSync(ownerId);
    }
  }, [tab, user, ownerId]);

  // Auto-enrich TV series in active queue/to-watch with seasons/next_season if missing from offline storage
  useEffect(() => {
    if (!user || !navigator.onLine || !watchlist.length) return;
    const tvShowsNeedingEnrichment = watchlist.filter((item) => {
      const tmdbId = item.tmdb_id ?? item.id;
      const isActiveStatus = !item.is_owned && (!item.status || item.status === "queue" || item.status === "to_watch" || item.status === "following");
      return (
        isActiveStatus &&
        item.media_type === "tv" &&
        !enrichedShows.current.has(`${ownerId}:${tmdbId}`) &&
        !item.next_season &&
        (!item.seasons || item.seasons.length === 0)
      );
    });
    if (!tvShowsNeedingEnrichment.length) return;

    let active = true;
    const enrichTvShows = async () => {
      const queue = [...tvShowsNeedingEnrichment];
      const workers = Array.from({ length: Math.min(3, queue.length) }, async () => {
        while (active && queue.length > 0) {
          const item = queue.shift();
          if (!item) break;
          const tmdbId = item.tmdb_id ?? item.id;
          if (!tmdbId) continue;
          const enrichKey = `${ownerId}:${tmdbId}`;
          if (enrichedShows.current.has(enrichKey)) continue;
          enrichedShows.current.add(enrichKey);
          try {
            const details = await api.details("tv", tmdbId);
            if (!active) break;
            await movieService.cacheDetails(ownerId, details);
          } catch (err) {
            enrichedShows.current.delete(enrichKey);
            console.warn(`Could not enrich TV show ${item.title}:`, err);
          }
        }
      });
      await Promise.all(workers);
    };

    void enrichTvShows();
    return () => {
      active = false;
    };
  }, [user, watchlist, ownerId]);


  const handleSetQuery = useCallback((q: string) => {
    setQuery(q);
    setSearchFilters((prev) => ({ ...prev, query: q }));
  }, []);

  const handleUpdateFilters = (newFilters: SearchFilterState) => {
    setSearchFilters(newFilters);
    if (newFilters.query !== query) {
      setQuery(newFilters.query);
    }
  };

  const handleResetFilters = () => {
    setSearchFilters(initialSearchFilters);
    setQuery("");
  };

  // Error banners are contextual (e.g. "Discovery requires an online cloud session");
  // do not carry them onto the next tab. Declared before the fetch effect so a new tab's
  // own error is not cleared.
  useEffect(() => {
    setError(null);
  }, [tab]);

  // Track explicit user-initiated spoiler preference changes after initial hydration so
  // startup default -> loaded transitions don't re-trigger discovery fetches.
  const spoilerEnabledPref = spoiler?.preferences.enabled;
  const spoilerArtworkPref = spoiler?.preferences.hide_future_season_artwork;
  const spoilerSummariesPref = spoiler?.preferences.hide_future_summaries;
  const spoilerPrefsLoaded = spoiler?.preferencesLoaded ?? false;
  useEffect(() => {
    if (!spoilerPrefsLoaded) {
      spoilerPrefSignatureRef.current = null;
      return;
    }
    const sig = `${ownerId}:${spoilerEnabledPref}:${spoilerArtworkPref}:${spoilerSummariesPref}`;
    if (spoilerPrefSignatureRef.current === null) {
      spoilerPrefSignatureRef.current = sig;
      return;
    }
    if (spoilerPrefSignatureRef.current !== sig) {
      const prevOwner = spoilerPrefSignatureRef.current.split(":")[0];
      spoilerPrefSignatureRef.current = sig;
      if (prevOwner === ownerId) {
        setDiscoverySpoilerVersion((v) => v + 1);
      }
    }
  }, [ownerId, spoilerPrefsLoaded, spoilerEnabledPref, spoilerArtworkPref, spoilerSummariesPref]);

  // Handle remote data fetching when tab is a remote tab (with local-first IndexedDB caching for discovery feeds)
  useEffect(() => {
    const isDiscoveryTab = ["upcoming", "theatres", "on-air", "trending"].includes(tab);
    const isRemoteTab = isDiscoveryTab || tab === "search";
    if (!isRemoteTab) return;

    let active = true;
    const controller = new AbortController();
    let searchTimer: number | undefined;
    const isAbort = (err: unknown) =>
      controller.signal.aborted ||
      Boolean(err && typeof err === "object" && (err as { name?: string }).name === "AbortError");

    const fetchRemoteData = async () => {
      let hasCachedItems = false;
      if (isDiscoveryTab) {
        const cached = await movieService.getCachedDiscoveryFeed<MediaItem>(tab, ownerId);
        if (active && cached?.items?.length) {
          hasCachedItems = true;
          setRemoteItems(cached.items);
          setLoading(false);
          const updatedMs = cached.updatedAt ? Date.parse(cached.updatedAt) : NaN;
          const isFresh = Number.isFinite(updatedMs) && Date.now() - updatedMs < 5 * 60 * 1000;
          const spoilerDirty = consumedSpoilerVersionRef.current !== discoverySpoilerVersion;
          if (isFresh && !spoilerDirty) {
            setError(null);
            return;
          }
          consumedSpoilerVersionRef.current = discoverySpoilerVersion;
        }
        if (!user || !navigator.onLine) {
          if (active && !cached?.items?.length) {
            setRemoteItems([]);
            setError("Discovery requires an online cloud session. Your saved collection is available on this device.");
          } else if (active) {
            setError(null);
          }
          return;
        }
      } else if (!user || !navigator.onLine) {
        setRemoteItems([]);
        setError("Discovery requires an online cloud session. Your saved collection is available on this device.");
        return;
      }

      const hasSearchContent =
        tab !== "search" ||
        Boolean(
          query.trim() ||
          searchFilters.actors.length > 0 ||
          searchFilters.director.trim() ||
          searchFilters.yearType !== "any" ||
          searchFilters.mediaType !== "all"
        );
      if (!hasSearchContent) {
        setRemoteItems([]);
        setError(null);
        setLoading(false);
        return;
      }

      // Keep cached cards visible during background revalidation instead of flashing a skeleton.
      if (!hasCachedItems) {
        setLoading(true);
      }
      setError(null);
      try {
        let data: MediaItem[] = [];
        if (tab === "upcoming") {
          data = await api.upcoming({ signal: controller.signal });
        } else if (tab === "theatres") {
          data = await api.nowPlaying({ signal: controller.signal });
        } else if (tab === "trending") {
          data = await api.trending({ signal: controller.signal });
        } else if (tab === "on-air") {
          data = await api.onAir({ signal: controller.signal });
        } else if (tab === "search") {
          data = await api.search(
            {
              ...searchFilters,
              query: query.trim(),
            },
            { signal: controller.signal }
          );
        }
        if (active && !controller.signal.aborted) {
          setRemoteItems(data);
          if (isDiscoveryTab && data.length > 0) {
            void movieService.cacheDiscoveryFeed(tab, data, ownerId);
          }
        }
      } catch (err) {
        if (!isAbort(err) && active) {
          setError(err instanceof Error ? err.message : "Something went wrong");
        }
      } finally {
        if (active && !controller.signal.aborted) {
          setLoading(false);
        }
      }
    };

    if (tab === "search") {
      if (immediateSearchRef.current) {
        immediateSearchRef.current = false;
        setLoading(true);
        void fetchRemoteData();
      } else {
        searchTimer = window.setTimeout(() => {
          void fetchRemoteData();
        }, 280);
      }
    } else {
      void fetchRemoteData();
    }

    return () => {
      active = false;
      controller.abort();
      if (searchTimer !== undefined) {
        window.clearTimeout(searchTimer);
      }
      // The aborted request's finally block skips setLoading(false); reset it here so a
      // local tab opened mid-fetch shows its items instead of a permanent skeleton.
      setLoading(false);
    };
  }, [tab, user, query, searchFilters, ownerId, discoverySpoilerVersion]);

  // Refresh open TV DetailModal if spoiler protection is unlocked (e.g., series completed or protection disabled)
  const selectedId = selected?.id;
  const selectedType = selected?.media_type;
  const selectedPolicyActive = selectedId && selectedType === "tv" && spoiler ? spoiler.getEffectivePolicy(selectedId).active : null;
  const selectedCompleted = selectedId && selectedType === "tv" && spoiler ? spoiler.getSeriesProgress(selectedId)?.is_series_completed : null;
  useEffect(() => {
    if (!selected || selectedType !== "tv" || !user || !navigator.onLine) return;
    if (selectedPolicyActive === false || selectedCompleted === true) {
      if (selected.artwork_protected || selected.overview_protected || selected.cast_changes_protected || selected.trailers_protected) {
        void api.details("tv", selected.id).then((fresh) => {
          setSelected((curr) => (curr && curr.id === fresh.id && curr.media_type === "tv" ? fresh : curr));
          void movieService.cacheDetails(ownerId, fresh);
        }).catch(() => {});
      }
    }
  }, [selected, selectedType, selectedPolicyActive, selectedCompleted, user, ownerId]);

  const handleSearch = useCallback(
    (event: FormEvent, submittedQuery?: string) => {
      event.preventDefault();
      const effectiveQuery = submittedQuery !== undefined ? submittedQuery : query;
      if (submittedQuery !== undefined && submittedQuery !== query) {
        setQuery(submittedQuery);
        setSearchFilters((prev) => ({ ...prev, query: submittedQuery }));
      }
      const hasContent = Boolean(
        effectiveQuery.trim() ||
        searchFilters.actors.length > 0 ||
        searchFilters.director.trim() ||
        searchFilters.yearType !== "any" ||
        searchFilters.mediaType !== "all"
      );
      if (!hasContent) return;
      immediateSearchRef.current = true;
      setLoading(true);
      setTab("search");
    },
    [query, searchFilters]
  );

  const openDetails = useCallback(async (item: MediaItem) => {
    setError(null);
    const reqId = ++detailRequestIdRef.current;
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    const isOnlineCloud = Boolean(user && navigator.onLine);
    if (isOnlineCloud) {
      setSelected({
        id: tmdbId,
        media_type: item.media_type,
        title: item.title,
        overview: item.overview || "",
        poster_url: item.poster_url ?? null,
        poster_path: (item as WatchlistItem).poster_path ?? null,
        backdrop_url: item.backdrop_url ?? null,
        release_date: item.release_date ?? null,
        vote_average: item.vote_average ?? undefined,
        genres: [],
        watch_providers: item.watch_providers ?? { categories: { streaming: [], free: [], rent: [], buy: [] } },
        reviews: [],
        release_info: (item.release_info as Record<string, unknown> | undefined) ?? {},
        news: [],
        trailers: [],
        artwork_protected: item.artwork_protected,
        overview_protected: item.overview_protected,
      });
    }
    try {
      const cached = await movieService.getCachedDetails(ownerId, item.media_type, tmdbId);
      if (detailRequestIdRef.current !== reqId || controller.signal.aborted) return;
      if (cached) setSelected(cached);
      if (!isOnlineCloud) {
        if (!cached) setError("Details have not been saved on this device.");
        return;
      }
      const details = await api.details(item.media_type, tmdbId, { signal: controller.signal });
      if (detailRequestIdRef.current !== reqId || controller.signal.aborted) return;
      await movieService.cacheDetails(ownerId, details);
      if (detailRequestIdRef.current === reqId && !controller.signal.aborted) {
        setSelected(details);
      }
    } catch (err) {
      if (controller.signal.aborted || (err instanceof Error && err.name === "AbortError")) return;
      if (detailRequestIdRef.current === reqId) {
        setError(`Could not refresh details; saved details remain available. ${err instanceof Error ? err.message : ""}`);
      }
    }
  }, [ownerId, user]);

  const showStatusToast = useCallback((message: string, targetTab?: TabType) => {
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    setStatusToast({ message, targetTab });
    toastTimerRef.current = window.setTimeout(() => {
      setStatusToast(null);
      toastTimerRef.current = null;
    }, 3200);
  }, []);

  const addToWatchlist = useCallback(async (item: MediaItem) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    const currSelected = selectedRef.current;
    try {
      await movieService.saveMovie(
        {
          tmdbId,
          mediaType: item.media_type,
          title: item.title,
          posterPath: item.artwork_protected ? undefined : normalizePosterPath(item.poster_url || (item as WatchlistItem).poster_path),
          releaseDate: item.release_date ?? undefined,
          overview: item.overview_protected ? undefined : (item.overview ?? undefined),
          status: "queue",
          details: currSelected?.id === tmdbId ? currSelected : undefined,
        },
        ownerId
      );
      if (tabRef.current === "search") {
        showStatusToast(`Added "${item.title}" to My Queue`, "watchlist");
      } else {
        setQuery("");
        setTab("watchlist");
      }
      closeDetails();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add to queue");
    }
  }, [ownerId, closeDetails, showStatusToast]);

  const removeFromWatchlist = useCallback(async (item: MediaItem) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    const itemId = `${item.media_type}_${tmdbId}`;
    try {
      await movieService.deleteMovie(itemId, tmdbId, item.media_type, ownerId);
      const currSelected = selectedRef.current;
      const selectedTmdbId = currSelected ? ("tmdb_id" in currSelected ? (currSelected as WatchlistItem).tmdb_id : currSelected.id) : null;
      if (currSelected && (selectedTmdbId === tmdbId || currSelected.id === item.id)) {
        closeDetails();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not remove from watchlist");
    }
  }, [ownerId, closeDetails]);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
    };
  }, []);

  const moveToWatch = useCallback(async (item: MediaItem) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    const currSelected = selectedRef.current;
    try {
      await movieService.saveMovie(
        {
          tmdbId,
          mediaType: item.media_type,
          title: item.title,
          posterPath: item.artwork_protected ? undefined : normalizePosterPath(item.poster_url || (item as WatchlistItem).poster_path),
          releaseDate: item.release_date ?? undefined,
          overview: item.overview_protected ? undefined : (item.overview ?? undefined),
          status: "to_watch",
          isOwned: false,
          details: currSelected?.id === tmdbId ? currSelected : undefined,
        },
        ownerId
      );
      showStatusToast(`Moved "${item.title}" to To Watch`, "to-watch");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to To Watch");
    }
  }, [ownerId, showStatusToast]);

  const moveToFollowing = useCallback(async (item: MediaItem) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    try {
      await movieService.saveMovie(
        {
          tmdbId,
          mediaType: item.media_type,
          title: item.title,
          posterPath: item.artwork_protected ? undefined : normalizePosterPath(item.poster_url || (item as WatchlistItem).poster_path),
          releaseDate: item.release_date ?? undefined,
          overview: item.overview_protected ? undefined : (item.overview ?? undefined),
          status: "following",
          isOwned: false,
        },
        ownerId
      );
      showStatusToast(`Moved "${item.title}" to Monitoring`, "following");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to following");
    }
  }, [ownerId, showStatusToast]);

  const moveToQueue = useCallback(async (item: MediaItem) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    try {
      await movieService.saveMovie(
        {
          tmdbId,
          mediaType: item.media_type,
          title: item.title,
          posterPath: item.artwork_protected ? undefined : normalizePosterPath(item.poster_url || (item as WatchlistItem).poster_path),
          releaseDate: item.release_date ?? undefined,
          overview: item.overview_protected ? undefined : (item.overview ?? undefined),
          status: "queue",
          isOwned: false,
        },
        ownerId
      );
      showStatusToast(`Moved "${item.title}" to My Queue`, "watchlist");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to queue");
    }
  }, [ownerId, showStatusToast]);

  const handleDragStartCard = useCallback((dragItem: MediaItem) => {
    setDraggedItem(dragItem);
  }, []);

  const handleDragEndCard = useCallback(() => {
    setDraggedItem(null);
    setDragOverDockTab(null);
  }, []);

  const handleDropItemOnTab = useCallback(
    async (targetTab: TabType, event?: React.DragEvent) => {
      let itemToMove: MediaItem | null = draggedItem;
      if (!itemToMove && event?.dataTransfer) {
        const raw = event.dataTransfer.getData("application/x-cinequeue-item");
        if (raw) {
          try {
            itemToMove = JSON.parse(raw) as MediaItem;
          } catch {
            itemToMove = null;
          }
        }
      }
      setDraggedItem(null);
      setDragOverDockTab(null);
      if (!itemToMove) return;
      // Owned titles live in My Library; never strip ownership via drag-and-drop.
      const dropTmdbId = "tmdb_id" in itemToMove ? (itemToMove as WatchlistItem).tmdb_id : itemToMove.id;
      if (libraryKeys.has(`${itemToMove.media_type}:${dropTmdbId}`)) {
        showStatusToast(`"${itemToMove.title}" is owned and stays in My Library`, "library");
        return;
      }
      if (targetTab === "to-watch") {
        await moveToWatch(itemToMove);
      } else if (targetTab === "watchlist") {
        await moveToQueue(itemToMove);
      } else if (targetTab === "following") {
        await moveToFollowing(itemToMove);
      }
    },
    [draggedItem, libraryKeys, showStatusToast, moveToWatch, moveToQueue, moveToFollowing]
  );

  const handleUpdateOwned = async (
    item: MediaItem,
    isOwned: boolean,
    format: "electronic" | "cloud" | "hard_copy" = "electronic"
  ) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    try {
      if (isOwned) {
        await movieService.saveMovie(
          {
            tmdbId,
            mediaType: item.media_type,
            title: item.title,
            isOwned: true,
            ownedFormat: format,
            status: "library",
          },
          ownerId
        );
      } else {
        const itemId = `${item.media_type}_${tmdbId}`;
        await movieService.deleteMovie(itemId, tmdbId, item.media_type, ownerId);
        const selectedTmdbId = selected ? ("tmdb_id" in selected ? (selected as WatchlistItem).tmdb_id : selected.id) : null;
        if (selected && (selectedTmdbId === tmdbId || selected.id === item.id)) {
          closeDetails();
        }
      }
      await reloadFromDb();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update library status");
    }
  };

  const handleUpdateWatchOptions = async (
    watchFreeStreaming: boolean,
    watchOnSaleBuy: boolean
  ) => {
    if (!selected) return;
    const tmdbId = "tmdb_id" in selected ? (selected as WatchlistItem).tmdb_id : selected.id;
    try {
      await movieService.saveMovie(
        {
          tmdbId,
          mediaType: selected.media_type,
          title: selected.title,
          watchFreeStreaming,
          watchOnSaleBuy,
        },
        ownerId
      );
      await reloadFromDb();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update watch options");
    }
  };

  const handleUpdateRating = useCallback(async (item: MediaItem, rating: number) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    const itemId = `${item.media_type}_${tmdbId}`;
    const key = `${item.media_type}:${tmdbId}`;
    const dbRecord = await db.movies.get([ownerId, itemId]).catch(() => undefined);
    const existingWatch = watchlistByKey.get(key);
    const currentStatus = dbRecord && !dbRecord.deletedAt ? dbRecord.status : existingWatch?.status;
    const currentIsOwned = dbRecord && !dbRecord.deletedAt ? Boolean(dbRecord.isOwned) : Boolean(existingWatch?.is_owned);
    const isTracked = currentIsOwned || currentStatus === "queue" || currentStatus === "to_watch" || currentStatus === "following";
    const preservedStatus = currentIsOwned
      ? "library"
      : currentStatus === "to_watch"
      ? "to_watch"
      : currentStatus === "following"
      ? "following"
      : "queue";
    try {
      if (rating <= 0) {
        if (isTracked) {
          await movieService.saveMovie(
            {
              tmdbId,
              mediaType: item.media_type,
              title: item.title,
              rating: null,
              status: preservedStatus,
              watchStatus: "unwatched",
            },
            ownerId
          );
        } else {
          await movieService.deleteMovie(itemId, tmdbId, item.media_type, ownerId);
        }
      } else {
        await movieService.saveMovie(
          {
            tmdbId,
            mediaType: item.media_type,
            title: item.title,
            rating,
            status: isTracked ? preservedStatus : "watched",
            watchStatus: "watched",
          },
          ownerId
        );
      }
      await reloadFromDb();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save rating");
    }
  }, [ownerId, watchlistByKey, reloadFromDb]);

  const handleEditRatedMovie = useCallback(async (movie: RatedMovie, rating: number) => {
    const itemId = `${movie.media_type}_${movie.tmdb_id}`;
    const key = `${movie.media_type}:${movie.tmdb_id}`;
    const dbRecord = await db.movies.get([ownerId, itemId]).catch(() => undefined);
    const existingWatch = watchlistByKey.get(key);
    const currentStatus = dbRecord && !dbRecord.deletedAt ? dbRecord.status : existingWatch?.status;
    const currentIsOwned = dbRecord && !dbRecord.deletedAt ? Boolean(dbRecord.isOwned) : Boolean(existingWatch?.is_owned);
    const isTracked = currentIsOwned || currentStatus === "queue" || currentStatus === "to_watch" || currentStatus === "following";
    const preservedStatus = currentIsOwned
      ? "library"
      : currentStatus === "to_watch"
      ? "to_watch"
      : currentStatus === "following"
      ? "following"
      : "queue";
    try {
      if (rating <= 0) {
        if (isTracked) {
          await movieService.saveMovie(
            {
              tmdbId: movie.tmdb_id,
              mediaType: movie.media_type,
              title: movie.title,
              rating: null,
              status: preservedStatus,
              watchStatus: "unwatched",
            },
            ownerId
          );
        } else {
          await movieService.deleteMovie(itemId, movie.tmdb_id, movie.media_type, ownerId);
        }
      } else {
        await movieService.saveMovie(
          {
            tmdbId: movie.tmdb_id,
            mediaType: movie.media_type,
            title: movie.title,
            rating,
            status: isTracked ? preservedStatus : "watched",
            watchStatus: "watched",
          },
          ownerId
        );
      }
      await reloadFromDb();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update rating");
    }
  }, [ownerId, watchlistByKey, reloadFromDb]);


  const localItems = useMemo(() => {
    if (tab === "watchlist") {
      const queueItems = watchlist.filter((item) => {
        if (item.is_owned) return false;
        if (item.status === "queue" || !item.status) return true;
        if (item.status === "following") {
          return (
            item.media_type === "tv" &&
            item.next_season &&
            item.next_season.days_away !== undefined &&
            item.next_season.days_away !== null &&
            item.next_season.days_away >= 0 &&
            item.next_season.days_away <= 30
          );
        }
        return false;
      });
      return sortQueueItems(queueItems);
    }
    if (tab === "to-watch") {
      const toWatchItems = watchlist.filter(
        (item) => !item.is_owned && item.status === "to_watch"
      );
      return sortQueueItems(toWatchItems);
    }
    if (tab === "following") {
      const followingItems = watchlist.filter(
        (item) => !item.is_owned && item.status === "following"
      );
      return sortQueueItems(followingItems);
    }
    if (tab === "library") {
      return sortQueueItems(watchlist.filter((item) => item.is_owned));
    }
    return [];
  }, [watchlist, tab]);

  const [queueFilter, setQueueFilter] = useState<"all" | "available" | "upcoming" | "tv" | "movies" | "sports">("all");
  const [isSportsSetupModalOpen, setIsSportsSetupModalOpen] = useState(false);

  const isLocalTab = ["watchlist", "to-watch", "following", "library"].includes(tab);
  const sportsChipAvailable =
    tab === "watchlist" && sportsPrefs.show_in_queue && sportsPrefs.tracked_teams.length > 0;
  // Filter chips only render on local tabs (and "Sports" only on My Queue). Never apply a
  // filter the user cannot see, or search/discovery results silently disappear.
  const activeQueueFilter =
    !isLocalTab || (queueFilter === "sports" && !sportsChipAvailable) ? "all" : queueFilter;

  const userServicesSet = useMemo(
    () => new Set(sportsPrefs.streaming_services),
    [sportsPrefs.streaming_services]
  );

  const trackedTeamsSet = useMemo(
    () => new Set(sportsPrefs.tracked_teams),
    [sportsPrefs.tracked_teams]
  );

  const handleToggleStreamingService = useCallback(
    async (serviceId: string) => {
      await handleSaveSportsPrefs((curr) => {
        const next = new Set(curr.streaming_services);
        if (next.has(serviceId)) next.delete(serviceId);
        else next.add(serviceId);
        return {
          streaming_services: Array.from(next),
          setup_completed: true,
        };
      });
    },
    [handleSaveSportsPrefs]
  );

  const tonightTrackedGames = useMemo(() => {
    if (!sportsPrefs.show_in_queue || !sportsPrefs.tracked_teams.length) return [];
    if (activeQueueFilter === "tv" || activeQueueFilter === "movies") return [];
    const todayKey = toLocalDateKey(new Date());
    return sportsGames
      .filter((g) => {
        if (g.is_completed) return false;
        const isTracked = trackedTeamsSet.has(g.home_team.id) || trackedTeamsSet.has(g.away_team.id);
        if (!isTracked) return false;
        if (activeQueueFilter === "available") return g.is_live;
        if (g.is_live) return true;
        const dt = new Date(g.start_time);
        return isNaN(dt.getTime()) || toLocalDateKey(dt) === todayKey;
      })
      .slice(0, 6);
  }, [sportsPrefs.show_in_queue, sportsPrefs.tracked_teams, sportsGames, activeQueueFilter, trackedTeamsSet]);

  const [agentModalOpen, setAgentModalOpen] = useState(false);
  const [agentModalTab, setAgentModalTab] = useState<"chat" | "settings" | "logs">("chat");

  const openAgentModal = (tab: "chat" | "settings" | "logs" = "chat") => {
    setAgentModalTab(tab);
    setAgentModalOpen(true);
  };

  const rawItems = isLocalTab ? localItems : remoteItems;

  const items = useMemo(() => {
    if (activeQueueFilter === "sports") return [];
    if (activeQueueFilter === "all") return rawItems;
    return rawItems.filter((item) => {
      const status = buildQueueAvailabilityStatus(item);
      if (activeQueueFilter === "available") {
        return status.state === "available" || status.state === "partially_available" || status.state === "complete";
      }
      if (activeQueueFilter === "upcoming") {
        return status.state === "upcoming" || status.state === "releasing_today" || status.state === "confirmed_tbd";
      }
      if (activeQueueFilter === "tv") return item.media_type === "tv";
      if (activeQueueFilter === "movies") return item.media_type === "movie";
      return true;
    });
  }, [rawItems, activeQueueFilter]);

  const sectionTitle = useMemo(() => {
    if (tab !== "search") {
      return TABS.find((entry) => entry.id === tab)?.label ?? "Browse";
    }
    const filterParts: string[] = [];
    if (query.trim()) filterParts.push(`“${query.trim()}”`);
    if (searchFilters.actors.length > 0) {
      filterParts.push(`Actor: ${searchFilters.actors.join(" & ")}`);
    }
    if (searchFilters.director.trim()) {
      filterParts.push(`Director: ${searchFilters.director.trim()}`);
    }
    if (searchFilters.yearType === "exact" && searchFilters.year) {
      filterParts.push(`Year ${searchFilters.year}`);
    } else if (searchFilters.yearType === "before" && searchFilters.yearBefore) {
      filterParts.push(`Before ${searchFilters.yearBefore}`);
    } else if (searchFilters.yearType === "after" && searchFilters.yearAfter) {
      filterParts.push(`After ${searchFilters.yearAfter}`);
    } else if (searchFilters.yearType === "range" && (searchFilters.yearFrom || searchFilters.yearTo)) {
      filterParts.push(`${searchFilters.yearFrom || "..."}–${searchFilters.yearTo || "..."}`);
    }
    if (searchFilters.mediaType === "movie") filterParts.push("Movies only");
    if (searchFilters.mediaType === "tv") filterParts.push("TV shows only");
    if (filterParts.length > 0) {
      return `Results for ${filterParts.join(" • ")}`;
    }
    return "Search Results";
  }, [tab, query, searchFilters]);

  const isRestoringSavedSession =
    ownerId !== "guest_local" &&
    navigator.onLine &&
    !authError &&
    (!authInitialized || (firebaseUser?.uid === ownerId && !sessionReady));

  return (
    <div className="app-shell">
      <SearchHeader
        query={query}
        setQuery={handleSetQuery}
        onSubmit={handleSearch}
        isSearchTab={tab === "search"}
        filters={searchFilters}
        onUpdateFilters={handleUpdateFilters}
        onResetFilters={handleResetFilters}
        user={user ?? (firebaseUser?.uid === ownerId ? firebaseUser : { display_name: ownerId === "guest_local" ? "This device" : "Saved account workspace" })}
        onLogout={ownerId !== "guest_local" ? logout : undefined}
        onOpenAgentModal={user ? openAgentModal : undefined}
        ownerId={ownerId}
        onDataCleared={reloadFromDb}
        availableStreamingServices={sportsCatalog.streaming_services}
        selectedStreamingServices={sportsPrefs.streaming_services}
        onToggleStreamingService={(serviceId) => void handleToggleStreamingService(serviceId)}
        onOpenSportsSetup={() => setIsSportsSetupModalOpen(true)}
      />

      {!user && !isRestoringSavedSession && (
        <div role="status" className="local-workspace-bar">
          <div className="local-workspace-bar-text">
            <span className="local-workspace-dot" aria-hidden="true">●</span>
            <span>
              <strong>{ownerId === "guest_local" ? "Device-only workspace" : "Saved account workspace"}:</strong>{" "}
              changes are saved on this device. Sign in when online to sync.
            </span>
            {authError && <p className="local-workspace-error">Cloud connection: {authError}</p>}
          </div>
          <div className="local-workspace-bar-actions">
            <button type="button" className="local-workspace-btn primary" onClick={onSignIn}>
              Sign in to sync
            </button>
            {ownerId !== "guest_local" && (
              <button type="button" className="local-workspace-btn secondary" onClick={useDeviceWorkspace}>
                Use device-only workspace
              </button>
            )}
          </div>
        </div>
      )}

      <SyncStatusBar ownerId={ownerId} onDataCleared={reloadFromDb} />

      {user && <AgentLoginBriefing key={ownerId} ownerId={ownerId} onOpenChat={() => openAgentModal("chat")} />}

      {error ? <div className="error-banner">{error}</div> : null}

      <div className="desktop-only-tabs">
        <Tabs
          tabsList={TABS}
          activeTab={tab}
          onChangeTab={setTab}
          dropTargetTabs={DROP_TARGET_TABS}
          isDraggingItem={Boolean(draggedItem)}
          onDropOnTab={(targetTab, e) => void handleDropItemOnTab(targetTab, e)}
          badgeCounts={{ "to-watch": toWatchKeys.size }}
        />
      </div>

      {user && agentModalOpen && (
        <Suspense fallback={null}>
          <AgentModal
            ownerId={ownerId}
            isOpen={agentModalOpen}
            initialTab={agentModalTab}
            onClose={() => setAgentModalOpen(false)}
            onWatchlistUpdated={(source) => {
              if (source === "server") {
                void loadWatchlist();
              } else {
                void reloadFromDb();
              }
            }}
          />
        </Suspense>
      )}

      {isBatchRateModalOpen && (
        <Suspense fallback={null}>
          <BatchRateModal
            ownerId={ownerId}
            isOpen={isBatchRateModalOpen}
            onClose={() => setIsBatchRateModalOpen(false)}
            onRatingsAdded={() => void reloadFromDb()}
            isCloudActive={Boolean(user && sessionReady)}
          />
        </Suspense>
      )}

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "16px", flexWrap: "wrap", gap: "12px" }}>
        <h2 className="section-title" style={{ margin: 0 }}>{sectionTitle}</h2>
        {isLocalTab && (
          <div className="queue-filter-chips" role="tablist" aria-label="Filter queue items">
            {(
              [
                { id: "all", label: "All" },
                { id: "available", label: "Available now" },
                { id: "upcoming", label: "Upcoming" },
                { id: "tv", label: "TV" },
                { id: "movies", label: "Movies" },
                ...(sportsChipAvailable
                  ? ([{ id: "sports", label: "🏈🏀 Sports" }] as const)
                  : []),
              ] as const
            ).map((chip) => (
              <button
                key={chip.id}
                type="button"
                className={`filter-chip ${activeQueueFilter === chip.id ? "active" : ""}`}
                onClick={() => setQueueFilter(chip.id)}
                role="tab"
                aria-selected={activeQueueFilter === chip.id}
              >
                {chip.label}
              </button>
            ))}
          </div>
        )}
        {["trending", "upcoming", "theatres", "on-air"].includes(tab) && (
          <div className="queue-filter-chips mobile-only-discovery-chips" role="group" aria-label="Discovery feeds">
            {(
              [
                { id: "trending", label: "Trending" },
                { id: "upcoming", label: "Upcoming" },
                { id: "theatres", label: "In Theatres" },
                { id: "on-air", label: "TV On Air" },
              ] as const
            ).map((feed) => (
              <button
                key={feed.id}
                type="button"
                className={`filter-chip ${tab === feed.id ? "active" : ""}`}
                onClick={() => setTab(feed.id)}
              >
                {feed.label}
              </button>
            ))}
          </div>
        )}
        {tab === "rated" && (
          <button
            className="btn-primary"
            onClick={() => setIsBatchRateModalOpen(true)}
            style={{ display: "flex", alignItems: "center", gap: "6px" }}
          >
            <span>⭐ Add Ratings</span>
          </button>
        )}
      </div>

      {tab === "watchlist" && (activeQueueFilter === "all" || activeQueueFilter === "sports") && tonightTrackedGames.length > 0 && (
        <section className="queue-tonight-sports-strip" aria-label="Your teams playing tonight">
          <div className="queue-tonight-sports-header">
            <span className="queue-tonight-sports-title">🏈🏀 On Tonight</span>
            <button
              type="button"
              className="queue-tonight-sports-all-btn"
              onClick={() => setTab("sports")}
            >
              All Sports →
            </button>
          </div>
          <div className="queue-tonight-sports-rail">
            {tonightTrackedGames.map((game) => {
              const matchingServices = game.streaming_services.filter((s) => userServicesSet.has(s.id));
              const isWatchable = matchingServices.length > 0;
              const dt = new Date(game.start_time);
              const timeLabel = game.is_live
                ? `● ${game.status_detail || "LIVE"}`
                : isNaN(dt.getTime())
                ? game.status_detail || "Tonight"
                : dt.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
              const channelText = isWatchable
                ? `✓ Watch on ${matchingServices.map((s) => s.short_name).join(", ")}`
                : game.broadcasts.length > 0
                ? `📺 ${game.broadcasts.slice(0, 2).join(" / ")}`
                : game.streaming_services[0]?.short_name
                ? `📺 ${game.streaming_services[0].short_name}`
                : game.league;
              const awayScore =
                game.is_live && game.away_team.score !== null && game.away_team.score !== undefined
                  ? String(typeof game.away_team.score === "object" ? (game.away_team.score as any).displayValue ?? "" : game.away_team.score)
                  : null;
              const homeScore =
                game.is_live && game.home_team.score !== null && game.home_team.score !== undefined
                  ? String(typeof game.home_team.score === "object" ? (game.home_team.score as any).displayValue ?? "" : game.home_team.score)
                  : null;
              return (
                <button
                  key={`tonight_${game.id}`}
                  type="button"
                  className={`queue-tonight-game-chip ${game.is_live ? "is-live" : ""} ${isWatchable ? "is-watchable" : ""}`}
                  onClick={() => setSelectedSportsGameId(game.id)}
                >
                  <div className="queue-tonight-chip-top">
                    <span className={`queue-tonight-time ${game.is_live ? "is-live" : ""}`}>{timeLabel}</span>
                    <span className={`queue-tonight-channel ${isWatchable ? "is-watchable" : ""}`}>{channelText}</span>
                  </div>
                  <div className="queue-tonight-chip-matchup">
                    <span className="queue-tonight-team">
                      {game.away_team.logo ? <img src={smallLogo(game.away_team.logo)} alt="" className="sports-mini-logo" width={16} height={16} loading="lazy" decoding="async" /> : null}
                      <strong>{game.away_team.abbr}</strong>
                      {awayScore !== null ? <span className="queue-tonight-score">{awayScore}</span> : null}
                    </span>
                    <span className="queue-tonight-at">@</span>
                    <span className="queue-tonight-team">
                      {game.home_team.logo ? <img src={smallLogo(game.home_team.logo)} alt="" className="sports-mini-logo" width={16} height={16} loading="lazy" decoding="async" /> : null}
                      <strong>{game.home_team.abbr}</strong>
                      {homeScore !== null ? <span className="queue-tonight-score">{homeScore}</span> : null}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {tab === "watchlist" && (activeQueueFilter === "all" || activeQueueFilter === "tv") && (
        <ContinueWatchingSection onSelectShow={(item) => void openDetails(item)} />
      )}

      {tab === "sports" ? (
        <Suspense fallback={<MediaCardSkeleton count={4} />}>
          <SportsTab
            catalog={sportsCatalog}
            games={sportsGames}
            preferences={sportsPrefs}
            loading={sportsLoading}
            onSavePreferences={handleSaveSportsPrefs}
            onRefreshSchedule={() => refreshSportsScheduleOnly(true)}
            isSetupModalOpen={isSportsSetupModalOpen}
            onSelectGame={(g) => setSelectedSportsGameId(g.id)}
            onSetSetupModalOpen={setIsSportsSetupModalOpen}
          />
        </Suspense>
      ) : loading ? (
        <MediaCardSkeleton count={6} />
      ) : tab === "rated" ? (
        ratedMovies.length ? (
          <div className="media-grid">
            {ratedMovies.map((movie) => {
              const isTvRated = movie.media_type === "tv";
              const ratedPolicy = isTvRated && spoiler ? spoiler.getEffectivePolicy(movie.tmdb_id) : null;
              const ratedProg = isTvRated && spoiler ? spoiler.getSeriesProgress(movie.tmdb_id) : undefined;
              const showRatedPoster = !isTvRated || (ratedPolicy ? canShowTvArtwork(ratedPolicy, ratedProg) : false);
              const posterUrl = showRatedPoster ? formatPosterUrl(movie.poster_url || movie.poster_path) : null;
              const watchMatch = watchlistByKey.get(`${movie.media_type}:${movie.tmdb_id}`);
              const playTarget = resolveMediaPlayTarget(
                {
                  id: movie.tmdb_id,
                  media_type: movie.media_type,
                  title: movie.title,
                  watch_providers: watchMatch?.watch_providers,
                },
                userServicesSet
              );
              return (
                <div key={`${movie.media_type}:${movie.tmdb_id}`} className="media-card rated-card" style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                  <div
                    className="poster-wrap"
                    onClick={() => void openDetails({ id: movie.tmdb_id, media_type: movie.media_type, title: movie.title })}
                    style={{ cursor: "pointer" }}
                  >
                    {isTvRated && !showRatedPoster ? (
                      <SpoilerSafeArtwork variant="poster" label={movie.title} />
                    ) : posterUrl ? (
                      <img src={posterUrl} alt={movie.title} className="poster-img" loading="lazy" decoding="async" />
                    ) : (
                      <div className="poster-fallback">
                        <span>{movie.title}</span>
                      </div>
                    )}
                    {movie.media_type === "tv" ? <span className="media-type-badge">TV</span> : null}
                  </div>
                  <div className="card-info" style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                    <h3 className="card-title" onClick={() => void openDetails({ id: movie.tmdb_id, media_type: movie.media_type, title: movie.title })} style={{ cursor: "pointer" }}>
                      {movie.title}
                    </h3>
                    {movie.release_date ? <span className="card-year">{movie.release_date.slice(0, 4)}</span> : null}
                    <div style={{ margin: "4px 0" }}>
                      <StarRating
                        rating={movie.rating}
                        onRate={(r) => void handleEditRatedMovie(movie, r)}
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
                            void handleEditRatedMovie(movie, 0);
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
            })}
          </div>
        ) : (
          <div className="empty-state">
            You haven't rated any movies yet. Rate movies when searching, in your Queue, or ask the AI agent to quiz you!
          </div>
        )
      ) : items.length ? (
        <div className="media-grid">
          {items.map((item, idx) => {
            const key = `${item.media_type}:${"tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id}`;
            const isOwned = libraryKeys.has(key);
            const isOnQueue = queueKeys.has(key);
            const isToWatch = toWatchKeys.has(key);
            const isFollowing = followingKeys.has(key);
            const watchItem = watchlistByKey.get(key);
            const ownedFormat = watchItem?.owned_format || null;
            const cardItem = watchItem && watchItem !== item ? { ...item, ...watchItem } : item;
            return (
              <MediaCard
                key={key}
                item={cardItem}
                eager={idx < 6}
                onOpen={openDetails}
                onAdd={addToWatchlist}
                onRemove={removeFromWatchlist}
                onRate={handleUpdateRating}
                userRating={watchItem?.user_rating}
                isOnWatchlist={isOnQueue || isToWatch || isFollowing}
                isOnQueue={isOnQueue}
                isToWatch={isToWatch}
                isFollowing={isFollowing}
                isOwned={isOwned}
                ownedFormat={ownedFormat}
                onMoveToWatch={moveToWatch}
                onMoveToFollowing={moveToFollowing}
                onMoveToQueue={moveToQueue}
                userServices={userServicesSet}
                onDragStartItem={isOwned ? undefined : handleDragStartCard}
                onDragEndItem={isOwned ? undefined : handleDragEndCard}
              />
            );
          })}
        </div>
      ) : tab === "watchlist" && activeQueueFilter === "sports" && tonightTrackedGames.length > 0 ? null : (
        <div className="empty-state">
          {tab === "watchlist" && activeQueueFilter === "sports" ? (
            <div>
              <p>No live or tonight games for your tracked teams right now.</p>
              <div style={{ display: "flex", gap: "10px", justifyContent: "center", flexWrap: "wrap", marginTop: "10px" }}>
                <button
                  type="button"
                  className="pill-button primary"
                  onClick={() => setIsSportsSetupModalOpen(true)}
                >
                  📺 Add / Edit Streaming Services
                </button>
                <button
                  type="button"
                  className="pill-button secondary"
                  onClick={() => setTab("sports")}
                >
                  View All Games in Sports Tab →
                </button>
              </div>
            </div>
          ) : isLocalTab && activeQueueFilter !== "all" && localItems.length > 0 ? (
            <div>
              <p>No titles on this list match the current filter.</p>
              <button type="button" className="pill-button secondary" onClick={() => setQueueFilter("all")}>
                Show all
              </button>
            </div>
          ) : tab === "watchlist"
            ? "Your queue is empty. Search for upcoming or anticipated shows and movies to add."
            : tab === "to-watch"
            ? "Your To Watch list is empty. Click the To Watch button on any card—or drag a show/movie onto the To Watch tab—to move it here."
            : tab === "following"
            ? "You are not monitoring any shows or movies. Move them from your Queue here to start tracking prices, streaming availability, and alerts."
            : tab === "library"
            ? "Your library is empty. Search for something or mark items as owned."
            : "Nothing to show right now."}
        </div>
      )}

      {tab !== "sports" && isSportsSetupModalOpen && (
        <Suspense fallback={null}>
          <SportsSetupModal
            isOpen={isSportsSetupModalOpen}
            catalog={sportsCatalog}
            preferences={sportsPrefs}
            onSavePreferences={handleSaveSportsPrefs}
            onClose={() => setIsSportsSetupModalOpen(false)}
          />
        </Suspense>
      )}

      {selectedSportsGameId && (
        <Suspense fallback={null}>
          <SportsGameDetailModal
            game={sportsGames.find((g) => g.id === selectedSportsGameId) ?? null}
            onClose={() => setSelectedSportsGameId(null)}
            userServices={userServicesSet}
            trackedTeams={trackedTeamsSet}
            onToggleService={(serviceId) => void handleToggleStreamingService(serviceId)}
            onToggleTrackTeam={(teamId) => {
              void handleSaveSportsPrefs((curr) => {
                const next = new Set(curr.tracked_teams);
                if (next.has(teamId)) next.delete(teamId);
                else next.add(teamId);
                return {
                  tracked_teams: Array.from(next),
                  setup_completed: true,
                };
              });
            }}
            onRefreshScores={() => refreshSportsScheduleOnly(true)}
            isRefreshing={sportsLoading}
          />
        </Suspense>
      )}

      {selected ? (
        (() => {
          const selectedTmdbId = "tmdb_id" in selected && (selected as WatchlistItem).tmdb_id ? (selected as WatchlistItem).tmdb_id : selected.id;
          const watchKey = `${selected.media_type}:${selectedTmdbId}`;
          const watchItem = watchlistByKey.get(watchKey);
          return (
            <Suspense fallback={null}>
              <DetailModal
                details={selected}
                isOnQueue={queueKeys.has(watchKey)}
                isToWatch={toWatchKeys.has(watchKey)}
                isFollowing={followingKeys.has(watchKey)}
                isOwned={libraryKeys.has(watchKey)}
                ownedFormat={watchItem?.owned_format || null}
                watchFreeStreaming={watchItem?.watch_free_streaming || false}
                watchOnSaleBuy={watchItem?.watch_on_sale_buy || false}
                userRating={watchItem?.user_rating}
                onClose={closeDetails}
                onAdd={() => void addToWatchlist(selected)}
                onRemove={() => void removeFromWatchlist(selected)}
                onRate={(rating) => void handleUpdateRating(selected, rating)}
                onUpdateOwned={handleUpdateOwned}
                onMoveToWatch={() => void moveToWatch(selected)}
                onMoveToFollowing={() => void moveToFollowing(selected)}
                onMoveToQueue={() => void moveToQueue(selected)}
                onUpdateWatchOptions={handleUpdateWatchOptions}
                userServices={userServicesSet}
                isCloudActive={Boolean(user && sessionReady)}
                onSignIn={onSignIn}
              />
            </Suspense>
          );
        })()
      ) : null}

      {draggedItem && (
        <div className="drag-drop-dock" role="region" aria-label="Drop card to change status">
          <span className="drag-drop-dock-hint">Drop “{draggedItem.title}” into:</span>
          <div className="drag-drop-dock-targets">
            {(
              [
                { id: "to-watch" as TabType, label: "▶ To Watch" },
                { id: "watchlist" as TabType, label: "📌 My Queue" },
                { id: "following" as TabType, label: "🔔 Monitoring" },
              ]
            ).map((zone) => (
              <div
                key={zone.id}
                className={`drag-drop-zone ${dragOverDockTab === zone.id ? "over" : ""}`}
                onDragOver={(e) => {
                  e.preventDefault();
                  e.dataTransfer.dropEffect = "move";
                  if (dragOverDockTab !== zone.id) setDragOverDockTab(zone.id);
                }}
                onDragEnter={(e) => {
                  e.preventDefault();
                  setDragOverDockTab(zone.id);
                }}
                onDragLeave={() => {
                  setDragOverDockTab((curr) => (curr === zone.id ? null : curr));
                }}
                onDrop={(e) => {
                  e.preventDefault();
                  void handleDropItemOnTab(zone.id, e);
                }}
              >
                {zone.label}
              </div>
            ))}
          </div>
        </div>
      )}

      {statusToast && (
        <div className="status-move-toast" role="status" aria-live="polite">
          <span>{statusToast.message}</span>
          {statusToast.targetTab && statusToast.targetTab !== tab && (
            <button
              type="button"
              className="status-move-toast-btn"
              onClick={() => {
                setTab(statusToast.targetTab!);
                setStatusToast(null);
              }}
            >
              Open tab
            </button>
          )}
        </div>
      )}

      <MobileBottomNav activeTab={tab} onChangeTab={setTab} />
    </div>
  );
}
