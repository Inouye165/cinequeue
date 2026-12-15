import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { liveQuery } from "dexie";
import { api } from "../api";
import { AgentLoginBriefing } from "../components/AgentLoginBriefing";
import { AgentModal } from "../components/AgentModal";
import { DetailModal } from "../components/DetailModal";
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
import { BatchRateModal } from "../components/BatchRateModal";
import { SportsTab, SportsGameCard, SportsSetupModal } from "../components/SportsTab";
import { SportsGameDetailModal } from "../components/SportsGameDetailModal";
import { movieService, normalizePosterPath } from "../services/movieService";
import { db } from "../db/cinequeueDb";
import { DEFAULT_CATALOG, sportsService } from "../services/sportsService";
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
  const sportsRequestIdRef = useRef(0);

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
    const [localWatch, localRatings, localSportsPrefs] = await Promise.all([
      movieService.getWatchlistForOwner(targetOwner),
      movieService.getRatingsForOwner(targetOwner),
      sportsService.getLocalPreferences(targetOwner),
    ]);
    if (ownerIdRef.current !== targetOwner) return;
    setWatchlist(localWatch);
    setRatedMovies(localRatings);
    setSportsPrefs(localSportsPrefs);
  }, [ownerId]);

  const loadSportsData = useCallback(async (forceRefresh = false) => {
    const reqId = ++sportsRequestIdRef.current;
    const targetOwner = ownerId;
    setSportsLoading(true);
    try {
      const isCloudAuth = Boolean(user);
      const prefs = isCloudAuth
        ? await sportsService.syncPreferencesFromServer(targetOwner)
        : await sportsService.getLocalPreferences(targetOwner);
      if (reqId !== sportsRequestIdRef.current || ownerIdRef.current !== targetOwner) return;
      setSportsPrefs(prefs);
      const [cat, sched] = await Promise.all([
        sportsService.getCatalog(isCloudAuth),
        sportsService.getSchedule(undefined, forceRefresh, isCloudAuth, targetOwner),
      ]);
      if (reqId !== sportsRequestIdRef.current || ownerIdRef.current !== targetOwner) return;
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

  useEffect(() => {
    void loadSportsData(false);
  }, [loadSportsData]);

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

  useEffect(() => {
    syncService.setWorkspaceOwner(ownerId);
    setWatchlist(movieService.getInstantWatchlist(ownerId));
    setRatedMovies(movieService.getInstantRatings(ownerId));
    setSportsPrefs(sportsService.getInstantPreferences(ownerId));
    const subscription = liveQuery(() => Promise.all([
      movieService.getWatchlistForOwner(ownerId), movieService.getRatingsForOwner(ownerId),
    ])).subscribe({
      next: ([localWatch, localRatings]) => { setWatchlist(localWatch); setRatedMovies(localRatings); },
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

  const loadRatedMovies = useCallback(async () => {
    try {
      if (user && navigator.onLine) await syncService.triggerSync(ownerId);
      await reloadFromDb();
    } catch (err) {
      console.error("Failed to load ratings from server:", err);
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
    let active = true;
    setLoading(true);
    loadRatedMovies().finally(() => {
      if (active) setLoading(false);
    });
    return () => {
      active = false;
      // Leaving the tab mid-load must not strand the skeleton on the next tab.
      setLoading(false);
    };
  }, [tab, user, loadRatedMovies]);

  // Auto-enrich TV series in watchlist with seasons/next_season if missing from offline storage
  useEffect(() => {
    if (!user || !navigator.onLine || !watchlist.length) return;
    const tvShowsNeedingEnrichment = watchlist.filter((item) => {
      const tmdbId = item.tmdb_id ?? item.id;
      return (
        item.media_type === "tv" &&
        !enrichedShows.current.has(`${ownerId}:${tmdbId}`) &&
        !item.next_season &&
        (!item.seasons || item.seasons.length === 0)
      );
    });
    if (!tvShowsNeedingEnrichment.length) return;

    let active = true;
    const enrichTvShows = async () => {
      let anyEnriched = false;
      for (const item of tvShowsNeedingEnrichment) {
        if (!active) break;
        const tmdbId = item.tmdb_id ?? item.id;
        if (!tmdbId) continue;
        const enrichKey = `${ownerId}:${tmdbId}`;
        enrichedShows.current.add(enrichKey);
        try {
          const details = await api.details("tv", tmdbId);
          if (!active) break;
          await movieService.cacheDetails(ownerId, details);
          anyEnriched = true;
        } catch (err) {
          enrichedShows.current.delete(enrichKey);
          console.warn(`Could not enrich TV show ${item.title}:`, err);
        }
      }
      if (active && anyEnriched) {
        await reloadFromDb();
      }
    };

    void enrichTvShows();
    return () => {
      active = false;
    };
  }, [user, watchlist, ownerId, reloadFromDb]);


  const handleSetQuery = (q: string) => {
    setQuery(q);
    setSearchFilters((prev) => ({ ...prev, query: q }));
  };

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
      if (isDiscoveryTab) {
        const cached = await movieService.getCachedDiscoveryFeed<MediaItem>(tab, ownerId);
        if (active && cached?.items?.length) {
          setRemoteItems(cached.items);
          const updatedMs = cached.updatedAt ? Date.parse(cached.updatedAt) : NaN;
          const isFresh = Number.isFinite(updatedMs) && Date.now() - updatedMs < 5 * 60 * 1000;
          if (isFresh) {
            setError(null);
            setLoading(false);
            return;
          }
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

      setLoading(true);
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
      searchTimer = window.setTimeout(() => {
        void fetchRemoteData();
      }, 280);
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
  }, [tab, user, query, searchFilters, ownerId, spoiler?.preferences.enabled, spoiler?.preferences.hide_future_season_artwork, spoiler?.preferences.hide_future_summaries]);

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

  const handleSearch = (event: FormEvent) => {
    event.preventDefault();
    const hasContent = Boolean(
      query.trim() ||
      searchFilters.actors.length > 0 ||
      searchFilters.director.trim() ||
      searchFilters.yearType !== "any" ||
      searchFilters.mediaType !== "all"
    );
    if (!hasContent) return;
    setTab("search");
  };


  const openDetails = async (item: MediaItem) => {
    setError(null);
    const reqId = ++detailRequestIdRef.current;
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    try {
      const cached = await movieService.getCachedDetails(ownerId, item.media_type, tmdbId);
      if (detailRequestIdRef.current !== reqId || controller.signal.aborted) return;
      if (cached) setSelected(cached);
      if (!user || !navigator.onLine) {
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
  };

  const addToWatchlist = async (item: MediaItem) => {
    try {
      await movieService.saveMovie(
        {
          tmdbId: item.id,
          mediaType: item.media_type,
          title: item.title,
          posterPath: item.artwork_protected ? undefined : normalizePosterPath(item.poster_url),
          releaseDate: item.release_date ?? undefined,
          status: "queue",
          details: selected?.id === item.id ? selected : undefined,
        },
        ownerId
      );
      await reloadFromDb();
      setQuery("");
      setTab("watchlist");
      closeDetails();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add to queue");
    }
  };

  const removeFromWatchlist = async (item: MediaItem) => {
    const tmdbId = "tmdb_id" in item ? (item as WatchlistItem).tmdb_id : item.id;
    const itemId = `${item.media_type}_${tmdbId}`;
    try {
      await movieService.deleteMovie(itemId, tmdbId, item.media_type, ownerId);
      await reloadFromDb();
      const selectedTmdbId = selected ? ("tmdb_id" in selected ? (selected as WatchlistItem).tmdb_id : selected.id) : null;
      if (selected && (selectedTmdbId === tmdbId || selected.id === item.id)) {
        closeDetails();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not remove from watchlist");
    }
  };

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

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
    };
  }, []);

  const moveToWatch = async (item: MediaItem) => {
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
          status: "to_watch",
          isOwned: false,
          details: selected?.id === item.id ? selected : undefined,
        },
        ownerId
      );
      await reloadFromDb();
      showStatusToast(`Moved "${item.title}" to To Watch`, "to-watch");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to To Watch");
    }
  };

  const moveToFollowing = async (item: MediaItem) => {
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
      await reloadFromDb();
      showStatusToast(`Moved "${item.title}" to Monitoring`, "following");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to following");
    }
  };

  const moveToQueue = async (item: MediaItem) => {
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
      await reloadFromDb();
      showStatusToast(`Moved "${item.title}" to My Queue`, "watchlist");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to queue");
    }
  };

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

  const queueSportsGames = useMemo(() => {
    if (!sportsPrefs.show_in_queue || !sportsPrefs.tracked_teams.length) return [];
    if (activeQueueFilter === "tv" || activeQueueFilter === "movies") return [];
    return sportsGames
      .filter((g) => {
        if (g.is_completed) return false;
        const isTracked = trackedTeamsSet.has(g.home_team.id) || trackedTeamsSet.has(g.away_team.id);
        if (!isTracked) return false;
        // Only show games in My Queue that the user can actually watch on their streaming services
        const isWatchable =
          g.streaming_service_ids.some((id) => userServicesSet.has(id)) ||
          g.streaming_services.some((s) => userServicesSet.has(s.id));
        if (!isWatchable) return false;
        if (activeQueueFilter === "available") return g.is_live;
        return true;
      })
      .slice(0, 6);
  }, [sportsPrefs.show_in_queue, sportsPrefs.tracked_teams, sportsGames, activeQueueFilter, trackedTeamsSet, userServicesSet]);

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

      {user && <AgentModal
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
      />}


      <BatchRateModal
        ownerId={ownerId}
        isOpen={isBatchRateModalOpen}
        onClose={() => setIsBatchRateModalOpen(false)}
        onRatingsAdded={() => void reloadFromDb()}
        isCloudActive={Boolean(user && sessionReady)}
      />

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

      {tab === "watchlist" && (activeQueueFilter === "all" || activeQueueFilter === "tv") && (
        <ContinueWatchingSection onSelectShow={(item) => void openDetails(item)} />
      )}

      {tab === "sports" ? (
        <SportsTab
          catalog={sportsCatalog}
          games={sportsGames}
          preferences={sportsPrefs}
          loading={sportsLoading}
          onSavePreferences={handleSaveSportsPrefs}
          onRefreshSchedule={() => loadSportsData(true)}
          isSetupModalOpen={isSportsSetupModalOpen}
          onSelectGame={(g) => setSelectedSportsGameId(g.id)}
          onSetSetupModalOpen={setIsSportsSetupModalOpen}
        />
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
                    className="poster-wrapper"
                    onClick={() => void openDetails({ id: movie.tmdb_id, media_type: movie.media_type, title: movie.title })}
                    style={{ cursor: "pointer" }}
                  >
                    {isTvRated && !showRatedPoster ? (
                      <SpoilerSafeArtwork variant="poster" label={movie.title} />
                    ) : posterUrl ? (
                      <img src={posterUrl} alt={movie.title} className="poster-img" />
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
      ) : items.length || (tab === "watchlist" && queueSportsGames.length > 0) ? (
        <div className="media-grid">
          {tab === "watchlist" &&
            queueSportsGames.map((game) => (
              <SportsGameCard
                key={`queue_${game.id}`}
                game={game}
                userServices={userServicesSet}
                trackedTeams={trackedTeamsSet}
                compactQueueMode={true}
                onSelectGame={(g) => setSelectedSportsGameId(g.id)}
                onOpenSportsTab={() => setTab("sports")}
                onOpenSetupModal={() => setIsSportsSetupModalOpen(true)}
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
              />
            ))}
          {items.map((item) => {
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
                onDragStartItem={isOwned ? undefined : (dragItem) => setDraggedItem(dragItem)}
                onDragEndItem={() => {
                  setDraggedItem(null);
                  setDragOverDockTab(null);
                }}
              />
            );
          })}
        </div>
      ) : (
        <div className="empty-state">
          {tab === "watchlist" && activeQueueFilter === "sports" ? (
            <div>
              <p>
                No upcoming games for your tracked teams match your current streaming services (
                {sportsPrefs.streaming_services.length} selected).
              </p>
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
        <SportsSetupModal
          isOpen={isSportsSetupModalOpen}
          catalog={sportsCatalog}
          preferences={sportsPrefs}
          onSavePreferences={handleSaveSportsPrefs}
          onClose={() => setIsSportsSetupModalOpen(false)}
        />
      )}

      <SportsGameDetailModal
        game={selectedSportsGameId ? sportsGames.find((g) => g.id === selectedSportsGameId) ?? null : null}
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
        onRefreshScores={() => loadSportsData(true)}
        isRefreshing={sportsLoading}
      />


      {selected ? (
        (() => {
          const selectedTmdbId = "tmdb_id" in selected && (selected as WatchlistItem).tmdb_id ? (selected as WatchlistItem).tmdb_id : selected.id;
          const watchKey = `${selected.media_type}:${selectedTmdbId}`;
          const watchItem = watchlistByKey.get(watchKey);
          return (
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
