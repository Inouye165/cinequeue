import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api } from "../api";
import { db } from "../db/cinequeueDb";
import type {
  ContinueWatchingItem,
  EffectiveSpoilerPolicy,
  SpoilerPreferences,
  TvProgressMutationResponse,
  TvSeriesOverride,
  TvSeriesProgress,
} from "../types";
import { DEFAULT_SPOILER_PREFERENCES, resolveEffectivePolicy } from "../utils/spoilerPolicy";

interface UndoEntry {
  previousState: Record<string, unknown>;
  label: string;
}

interface SpoilerDataValue {
  ownerId: string;
  preferences: SpoilerPreferences;
  preferencesLoaded: boolean;
  progressByTmdbId: Record<number, TvSeriesProgress>;
  continueWatching: ContinueWatchingItem[];
  continueWatchingLoading: boolean;
  mutatingShowIds: Record<number, boolean>;
  undoByTmdbId: Record<number, UndoEntry>;
  getEffectivePolicy: (tmdbId?: number | null) => EffectiveSpoilerPolicy;
  getSeriesProgress: (tmdbId: number) => TvSeriesProgress | undefined;
}

interface SpoilerActionsValue {
  refreshPreferences: () => Promise<void>;
  updatePreferences: (patch: Partial<SpoilerPreferences>) => Promise<SpoilerPreferences>;
  loadSeriesProgress: (tmdbId: number) => Promise<TvSeriesProgress | null>;
  refreshContinueWatching: () => Promise<void>;
  initializeSeriesProgress: (
    tmdbId: number,
    payload: {
      mode: "beginning" | "midway" | "completed";
      season_number?: number;
      episode_number?: number;
      series_title?: string;
    }
  ) => Promise<TvSeriesProgress | null>;
  markEpisodeStatus: (
    tmdbId: number,
    payload: {
      season_number: number;
      episode_number: number;
      status: "watched" | "unwatched" | "skipped";
      series_title?: string;
      undoLabel?: string;
    }
  ) => Promise<TvSeriesProgress | null>;
  markWatchedThrough: (
    tmdbId: number,
    payload: { season_number: number; episode_number: number; series_title?: string }
  ) => Promise<TvSeriesProgress | null>;
  undoLastProgressChange: (tmdbId: number) => Promise<TvSeriesProgress | null>;
  dismissUndo: (tmdbId: number) => void;
  startSeriesRewatch: (tmdbId: number) => Promise<TvSeriesProgress | null>;
  updateSeriesSettings: (
    tmdbId: number,
    payload: { on_hold?: boolean; spoiler_override?: TvSeriesOverride; series_title?: string }
  ) => Promise<TvSeriesProgress | null>;
}

type SpoilerContextValue = SpoilerDataValue & SpoilerActionsValue;

const SpoilerDataContext = createContext<SpoilerDataValue | null>(null);
const SpoilerActionsContext = createContext<SpoilerActionsValue | null>(null);

function makeIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `tv_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

function readInstantContinueWatching(targetOwner: string): ContinueWatchingItem[] {
  try {
    if (typeof localStorage === "undefined") return [];
    const raw = localStorage.getItem(`cw_snapshot:${targetOwner}`);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as ContinueWatchingItem[]) : [];
  } catch {
    return [];
  }
}

function writeInstantContinueWatching(targetOwner: string, items: ContinueWatchingItem[]): void {
  try {
    if (typeof localStorage === "undefined") return;
    localStorage.setItem(`cw_snapshot:${targetOwner}`, JSON.stringify(items));
  } catch {
    // Ignore storage quota/private-mode errors
  }
}

export function SpoilerProvider({
  ownerId,
  isCloudActive,
  children,
}: {
  ownerId: string;
  isCloudActive: boolean;
  children: ReactNode;
}) {
  const [preferences, setPreferences] = useState<SpoilerPreferences>(DEFAULT_SPOILER_PREFERENCES);
  const [preferencesLoaded, setPreferencesLoaded] = useState(false);
  const [progressByTmdbId, setProgressByTmdbId] = useState<Record<number, TvSeriesProgress>>({});
  const [continueWatching, setContinueWatching] = useState<ContinueWatchingItem[]>(() =>
    readInstantContinueWatching(ownerId)
  );
  const [continueWatchingLoading, setContinueWatchingLoading] = useState(false);
  const [mutatingShowIds, setMutatingShowIds] = useState<Record<number, boolean>>({});
  const [undoByTmdbId, setUndoByTmdbId] = useState<Record<number, UndoEntry>>({});

  const generationRef = useRef(0);
  const continueWatchingSeqRef = useRef(0);
  const inFlightShowsRef = useRef<Set<number>>(new Set());
  const preferencesRef = useRef(preferences);
  preferencesRef.current = preferences;
  const progressRef = useRef(progressByTmdbId);
  progressRef.current = progressByTmdbId;
  const undoRef = useRef(undoByTmdbId);
  undoRef.current = undoByTmdbId;

  const persistLocalPrefs = useCallback(
    async (targetOwner: string, prefs: SpoilerPreferences) => {
      try {
        await db.localMetadata.put({
          key: `spoiler_prefs:${targetOwner}`,
          value: prefs,
          updatedAt: new Date().toISOString(),
        });
      } catch {
        // Ignore IndexedDB quota/test mock errors
      }
    },
    []
  );

  const persistLocalProgress = useCallback(
    async (targetOwner: string, map: Record<number, TvSeriesProgress>) => {
      try {
        await db.localMetadata.put({
          key: `tv_progress:${targetOwner}`,
          value: map,
          updatedAt: new Date().toISOString(),
        });
      } catch {
        // Ignore IndexedDB quota/test mock errors
      }
    },
    []
  );

  const persistLocalContinueWatching = useCallback(
    async (targetOwner: string, items: ContinueWatchingItem[]) => {
      writeInstantContinueWatching(targetOwner, items);
      try {
        await db.localMetadata.put({
          key: `continue_watching:${targetOwner}`,
          value: items,
          updatedAt: new Date().toISOString(),
        });
      } catch {
        // Ignore IndexedDB quota/test mock errors
      }
    },
    []
  );

  const commitProgressUpdate = useCallback(
    (gen: number, targetOwner: string, nextProgress: TvSeriesProgress, forceOverwrite = false) => {
      if (generationRef.current !== gen) return;
      setProgressByTmdbId((prev) => {
        const existing = prev[nextProgress.tmdb_id];
        if (!forceOverwrite && existing && nextProgress.revision < existing.revision) {
          return prev;
        }
        const nextMap = { ...prev, [nextProgress.tmdb_id]: nextProgress };
        void persistLocalProgress(targetOwner, nextMap);
        return nextMap;
      });
    },
    [persistLocalProgress]
  );

  const refreshContinueWatching = useCallback(async () => {
    const gen = generationRef.current;
    const seq = ++continueWatchingSeqRef.current;
    if (!isCloudActive) {
      setContinueWatchingLoading(false);
      return;
    }
    setContinueWatchingLoading(true);
    try {
      const res = await api.getContinueWatching();
      if (generationRef.current !== gen || continueWatchingSeqRef.current !== seq) return;
      const items = Array.isArray(res.items) ? res.items : [];
      setContinueWatching(items);
      void persistLocalContinueWatching(ownerId, items);
      setProgressByTmdbId((prev) => {
        const next = { ...prev };
        for (const item of items) {
          if (item.progress) {
            const existing = next[item.tmdb_id];
            if (!existing || item.progress.revision >= existing.revision) {
              next[item.tmdb_id] = item.progress;
            }
          }
        }
        void persistLocalProgress(ownerId, next);
        return next;
      });
    } catch {
      // Fail safely without clearing existing safe state
    } finally {
      if (generationRef.current === gen && continueWatchingSeqRef.current === seq) {
        setContinueWatchingLoading(false);
      }
    }
  }, [isCloudActive, ownerId, persistLocalContinueWatching, persistLocalProgress]);

  const refreshPreferences = useCallback(async () => {
    const gen = generationRef.current;
    if (!isCloudActive) {
      setPreferencesLoaded(true);
      return;
    }
    try {
      const prefs = await api.getSpoilerPreferences();
      if (generationRef.current !== gen) return;
      setPreferences(prefs);
      setPreferencesLoaded(true);
      void persistLocalPrefs(ownerId, prefs);
    } catch {
      if (generationRef.current === gen) {
        // Fail safe to default protected preferences
        setPreferences(DEFAULT_SPOILER_PREFERENCES);
        setPreferencesLoaded(true);
      }
    }
  }, [isCloudActive, ownerId, persistLocalPrefs]);

  const prevOwnerIdRef = useRef<string | null>(null);
  const localHydratedOwnerRef = useRef<string | null>(null);

  // Reset and rehydrate cleanly whenever ownerId changes (prevents cross-account flash
  // while keeping local hydrated data on screen when cloud status flips false -> true)
  useEffect(() => {
    const ownerChanged = prevOwnerIdRef.current !== ownerId;
    prevOwnerIdRef.current = ownerId;
    const gen = ownerChanged ? ++generationRef.current : generationRef.current;

    if (ownerChanged) {
      localHydratedOwnerRef.current = null;
      inFlightShowsRef.current.clear();
      setPreferences(DEFAULT_SPOILER_PREFERENCES);
      setPreferencesLoaded(false);
      setProgressByTmdbId({});
      setContinueWatching(readInstantContinueWatching(ownerId));
      setMutatingShowIds({});
      setUndoByTmdbId({});
    }

    let cancelled = false;

    async function hydrate() {
      if (localHydratedOwnerRef.current !== ownerId) {
        try {
          const [localPrefsRow, localProgRow, localCwRow] = await Promise.all([
            db.localMetadata.get(`spoiler_prefs:${ownerId}`).catch(() => undefined),
            db.localMetadata.get(`tv_progress:${ownerId}`).catch(() => undefined),
            db.localMetadata.get(`continue_watching:${ownerId}`).catch(() => undefined),
          ]);
          if (cancelled || generationRef.current !== gen) return;
          if (localPrefsRow?.value && typeof localPrefsRow.value === "object") {
            setPreferences({
              ...DEFAULT_SPOILER_PREFERENCES,
              ...(localPrefsRow.value as Partial<SpoilerPreferences>),
            });
          }
          if (localProgRow?.value && typeof localProgRow.value === "object") {
            setProgressByTmdbId(localProgRow.value as Record<number, TvSeriesProgress>);
          }
          if (localCwRow?.value && Array.isArray(localCwRow.value)) {
            setContinueWatching(localCwRow.value as ContinueWatchingItem[]);
          }
          localHydratedOwnerRef.current = ownerId;
        } catch {
          // Keep safe defaults
        } finally {
          if (!cancelled && generationRef.current === gen) {
            setPreferencesLoaded(true);
          }
        }
      }

      if (isCloudActive && !cancelled && generationRef.current === gen) {
        await Promise.all([refreshPreferences(), refreshContinueWatching()]);
      }
    }

    void hydrate();
    return () => {
      cancelled = true;
    };
  }, [ownerId, isCloudActive, refreshPreferences, refreshContinueWatching]);

  const updatePreferences = useCallback(
    async (patch: Partial<SpoilerPreferences>): Promise<SpoilerPreferences> => {
      const gen = generationRef.current;
      const prevPrefs = preferencesRef.current;
      const nextLocal: SpoilerPreferences = {
        ...prevPrefs,
        ...patch,
      };
      setPreferences(nextLocal);
      setPreferencesLoaded(true);
      void persistLocalPrefs(ownerId, nextLocal);

      if (!isCloudActive) {
        return nextLocal;
      }
      try {
        const saved = await api.saveSpoilerPreferences(patch);
        if (generationRef.current !== gen) return saved;
        setPreferences(saved);
        void persistLocalPrefs(ownerId, saved);
        void refreshContinueWatching();
        return saved;
      } catch (err) {
        if (generationRef.current === gen) {
          setPreferences(prevPrefs);
          void persistLocalPrefs(ownerId, prevPrefs);
        }
        throw err;
      }
    },
    [isCloudActive, ownerId, persistLocalPrefs, refreshContinueWatching]
  );

  const loadSeriesProgress = useCallback(
    async (tmdbId: number): Promise<TvSeriesProgress | null> => {
      const gen = generationRef.current;
      if (!isCloudActive) {
        return progressRef.current[tmdbId] ?? null;
      }
      try {
        const prog = await api.getTvProgress(tmdbId);
        commitProgressUpdate(gen, ownerId, prog);
        return prog;
      } catch {
        return progressRef.current[tmdbId] ?? null;
      }
    },
    [commitProgressUpdate, isCloudActive, ownerId]
  );

  const runWithShowLock = useCallback(
    async <T,>(tmdbId: number, task: () => Promise<T>): Promise<T | null> => {
      const gen = generationRef.current;
      if (inFlightShowsRef.current.has(tmdbId)) {
        return null;
      }
      inFlightShowsRef.current.add(tmdbId);
      setMutatingShowIds((prev) => ({ ...prev, [tmdbId]: true }));
      try {
        return await task();
      } finally {
        if (generationRef.current === gen) {
          inFlightShowsRef.current.delete(tmdbId);
          setMutatingShowIds((prev) => {
            const next = { ...prev };
            delete next[tmdbId];
            return next;
          });
        }
      }
    },
    []
  );

  const handleMutationResponse = useCallback(
    (gen: number, tmdbId: number, res: TvProgressMutationResponse, undoLabel?: string) => {
      commitProgressUpdate(gen, ownerId, res.progress);
      if (res.previous_state && undoLabel) {
        setUndoByTmdbId((prev) => ({
          ...prev,
          [tmdbId]: { previousState: res.previous_state!, label: undoLabel },
        }));
      }
      void refreshContinueWatching();
      return res.progress;
    },
    [commitProgressUpdate, ownerId, refreshContinueWatching]
  );

  const initializeSeriesProgress = useCallback(
    async (
      tmdbId: number,
      payload: {
        mode: "beginning" | "midway" | "completed";
        season_number?: number;
        episode_number?: number;
        series_title?: string;
      }
    ): Promise<TvSeriesProgress | null> => {
      if (!isCloudActive) {
        throw new Error("Sign in to save TV episode progress.");
      }
      const gen = generationRef.current;
      return runWithShowLock(tmdbId, async () => {
        const res = await api.initializeTvProgress(tmdbId, payload);
        return handleMutationResponse(gen, tmdbId, res, "Progress updated");
      });
    },
    [handleMutationResponse, isCloudActive, runWithShowLock]
  );

  const markEpisodeStatus = useCallback(
    async (
      tmdbId: number,
      payload: {
        season_number: number;
        episode_number: number;
        status: "watched" | "unwatched" | "skipped";
        series_title?: string;
        undoLabel?: string;
      }
    ): Promise<TvSeriesProgress | null> => {
      if (!isCloudActive) {
        throw new Error("Sign in to save TV episode progress.");
      }
      const gen = generationRef.current;
      return runWithShowLock(tmdbId, async () => {
        const res = await api.setTvEpisodeStatus(tmdbId, {
          season_number: payload.season_number,
          episode_number: payload.episode_number,
          status: payload.status,
          series_title: payload.series_title,
          idempotency_key: makeIdempotencyKey(),
        });
        const defaultLabel =
          payload.status === "watched"
            ? `Marked S${payload.season_number}E${payload.episode_number} watched`
            : payload.status === "skipped"
            ? `Skipped S${payload.season_number}E${payload.episode_number}`
            : `Marked S${payload.season_number}E${payload.episode_number} unwatched`;
        return handleMutationResponse(gen, tmdbId, res, payload.undoLabel ?? defaultLabel);
      });
    },
    [handleMutationResponse, isCloudActive, runWithShowLock]
  );

  const markWatchedThrough = useCallback(
    async (
      tmdbId: number,
      payload: { season_number: number; episode_number: number; series_title?: string }
    ): Promise<TvSeriesProgress | null> => {
      if (!isCloudActive) {
        throw new Error("Sign in to save TV episode progress.");
      }
      const gen = generationRef.current;
      return runWithShowLock(tmdbId, async () => {
        const res = await api.markTvWatchedThrough(tmdbId, payload);
        return handleMutationResponse(
          gen,
          tmdbId,
          res,
          `Marked watched through S${payload.season_number}E${payload.episode_number}`
        );
      });
    },
    [handleMutationResponse, isCloudActive, runWithShowLock]
  );

  const undoLastProgressChange = useCallback(
    async (tmdbId: number): Promise<TvSeriesProgress | null> => {
      if (!isCloudActive) {
        throw new Error("Sign in to save TV episode progress.");
      }
      const entry = undoRef.current[tmdbId];
      if (!entry) return null;
      const gen = generationRef.current;
      return runWithShowLock(tmdbId, async () => {
        const res = await api.undoTvProgress(tmdbId, entry.previousState);
        commitProgressUpdate(gen, ownerId, res.progress, true);
        setUndoByTmdbId((prev) => {
          const next = { ...prev };
          delete next[tmdbId];
          return next;
        });
        void refreshContinueWatching();
        return res.progress;
      });
    },
    [commitProgressUpdate, isCloudActive, ownerId, refreshContinueWatching, runWithShowLock]
  );

  const dismissUndo = useCallback((tmdbId: number) => {
    setUndoByTmdbId((prev) => {
      const next = { ...prev };
      delete next[tmdbId];
      return next;
    });
  }, []);

  const startSeriesRewatch = useCallback(
    async (tmdbId: number): Promise<TvSeriesProgress | null> => {
      if (!isCloudActive) {
        throw new Error("Sign in to save TV episode progress.");
      }
      const gen = generationRef.current;
      return runWithShowLock(tmdbId, async () => {
        const res = await api.startTvRewatch(tmdbId);
        return handleMutationResponse(gen, tmdbId, res, "Started rewatch");
      });
    },
    [handleMutationResponse, isCloudActive, runWithShowLock]
  );

  const updateSeriesSettings = useCallback(
    async (
      tmdbId: number,
      payload: { on_hold?: boolean; spoiler_override?: TvSeriesOverride; series_title?: string }
    ): Promise<TvSeriesProgress | null> => {
      if (!isCloudActive) {
        throw new Error("Sign in to save TV episode progress.");
      }
      const gen = generationRef.current;
      return runWithShowLock(tmdbId, async () => {
        const prog = await api.updateTvSeriesSettings(tmdbId, payload);
        commitProgressUpdate(gen, ownerId, prog);
        void refreshContinueWatching();
        return prog;
      });
    },
    [commitProgressUpdate, isCloudActive, ownerId, refreshContinueWatching, runWithShowLock]
  );

  const getEffectivePolicy = useCallback(
    (tmdbId?: number | null): EffectiveSpoilerPolicy => {
      // Fail closed if preferences haven't finished hydrating
      const prefs = preferencesLoaded ? preferences : DEFAULT_SPOILER_PREFERENCES;
      const prog = tmdbId ? progressByTmdbId[tmdbId] : undefined;
      return resolveEffectivePolicy(prefs, prog?.spoiler_override ?? "default");
    },
    [preferences, preferencesLoaded, progressByTmdbId]
  );

  const getSeriesProgress = useCallback(
    (tmdbId: number) => progressByTmdbId[tmdbId],
    [progressByTmdbId]
  );

  const dataValue = useMemo<SpoilerDataValue>(
    () => ({
      ownerId,
      preferences,
      preferencesLoaded,
      progressByTmdbId,
      continueWatching,
      continueWatchingLoading,
      mutatingShowIds,
      undoByTmdbId,
      getEffectivePolicy,
      getSeriesProgress,
    }),
    [
      ownerId,
      preferences,
      preferencesLoaded,
      progressByTmdbId,
      continueWatching,
      continueWatchingLoading,
      mutatingShowIds,
      undoByTmdbId,
      getEffectivePolicy,
      getSeriesProgress,
    ]
  );

  const actionsValue = useMemo<SpoilerActionsValue>(
    () => ({
      refreshPreferences,
      updatePreferences,
      loadSeriesProgress,
      refreshContinueWatching,
      initializeSeriesProgress,
      markEpisodeStatus,
      markWatchedThrough,
      undoLastProgressChange,
      dismissUndo,
      startSeriesRewatch,
      updateSeriesSettings,
    }),
    [
      refreshPreferences,
      updatePreferences,
      loadSeriesProgress,
      refreshContinueWatching,
      initializeSeriesProgress,
      markEpisodeStatus,
      markWatchedThrough,
      undoLastProgressChange,
      dismissUndo,
      startSeriesRewatch,
      updateSeriesSettings,
    ]
  );

  return (
    <SpoilerActionsContext.Provider value={actionsValue}>
      <SpoilerDataContext.Provider value={dataValue}>{children}</SpoilerDataContext.Provider>
    </SpoilerActionsContext.Provider>
  );
}

export function useSpoilerData(): SpoilerDataValue | null {
  return useContext(SpoilerDataContext);
}

export function useSpoilerActions(): SpoilerActionsValue | null {
  return useContext(SpoilerActionsContext);
}

export function useSpoilerContext(): SpoilerContextValue | null {
  const data = useContext(SpoilerDataContext);
  const actions = useContext(SpoilerActionsContext);
  return useMemo(() => {
    if (!data || !actions) return null;
    return { ...data, ...actions };
  }, [data, actions]);
}
