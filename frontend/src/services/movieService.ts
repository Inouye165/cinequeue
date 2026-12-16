import { db, type LocalMovie, type SyncOperation, type SyncRecord } from "../db/cinequeueDb";
import type { MediaDetails, RatedMovie, WatchlistItem } from "../types";
import { formatPosterUrl } from "../utils/mediaUtils";
import { normalizeTargetRentalPrice } from "../utils/rentalPrice";

export function normalizePosterPath(path?: string | null): string | undefined {
  return path ? path.replace(/^https?:\/\/image\.tmdb\.org\/t\/p\/w\d+/, "") : undefined;
}

export function watchlistItemToLocalMovie(
  item: WatchlistItem,
  ownerId: string
): LocalMovie {
  const tmdbId = item.tmdb_id ?? item.id;
  const isOwned = Boolean(item.is_owned);
  const status = isOwned
    ? "library"
    : item.status === "to_watch"
    ? "to_watch"
    : item.status === "following"
    ? "following"
    : "queue";

  return {
    id: `${item.media_type || "movie"}_${tmdbId}`,
    tmdbId,
    mediaType: item.media_type || "movie",
    title: item.title || "Untitled",
    overview: item.overview,
    posterPath: item.poster_path || item.poster_url || undefined,
    releaseDate: item.release_date,
    status,
    watchStatus: "unwatched",
    rating: item.user_rating || null,
    isOwned,
    ownedFormat: item.owned_format,
    watchFreeStreaming: Boolean(item.watch_free_streaming),
    watchOnSaleBuy: Boolean(item.watch_on_sale_buy),
    targetRentalPrice: item.target_rental_price ?? null,
    next_season: item.next_season ?? null,
    seasons: item.seasons ?? null,
    numberOfEpisodes: item.number_of_episodes ?? null,
    numberOfSeasons: item.number_of_seasons ?? null,
    nextEpisodeToAir: item.next_episode_to_air ?? null,
    lastEpisodeToAir: item.last_episode_to_air ?? null,
    showStatus: item.status && !["queue", "to_watch", "following", "library", "watched"].includes(item.status) ? item.status : ((item as any).show_status || (item as any).media_status || null),
    releaseInfo: item.release_info ?? null,
    theatricalAvailability: item.theatrical_release_date ?? null,
    createdAt: item.added_at || new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    version: 1,
    syncStatus: "synced",
    ownerId,
    localOnly: false,
  };
}

export function localMovieToRatedMovie(m: LocalMovie): RatedMovie {
  const formattedUrl = formatPosterUrl(m.posterPath);
  return {
    id: m.id,
    media_type: (m.mediaType as any) || "movie",
    tmdb_id: m.tmdbId ?? 0,
    title: m.title,
    poster_path: m.posterPath,
    poster_url: formattedUrl || m.posterPath || undefined,
    release_date: m.releaseDate,
    rating: m.rating!,
    updated_at: m.updatedAt,
  };
}

export function localMovieToWatchlistItem(movie: LocalMovie): WatchlistItem {
  const numericId = movie.tmdbId ?? 0;
  const formattedUrl = formatPosterUrl(movie.posterPath);
  return {
    id: numericId,
    tmdb_id: numericId,
    media_type: (movie.mediaType as any) || "movie",
    title: movie.title,
    overview: movie.overview || undefined,
    poster_path: movie.posterPath || undefined,
    poster_url: formattedUrl || movie.posterPath || undefined,
    release_date: movie.releaseDate || undefined,
    theatrical_release_date: movie.theatricalAvailability || undefined,
    added_at: movie.createdAt,
    status: movie.status,
    show_status: movie.showStatus || undefined,
    is_owned: movie.isOwned ?? false,
    owned_format: movie.ownedFormat,
    watch_free_streaming: movie.watchFreeStreaming ?? false,
    watch_on_sale_buy: movie.watchOnSaleBuy ?? false,
    target_rental_price: movie.targetRentalPrice ?? null,
    user_rating: movie.rating || undefined,
    next_season: movie.next_season ?? undefined,
    seasons: movie.seasons ?? undefined,
    number_of_episodes: movie.numberOfEpisodes ?? undefined,
    number_of_seasons: movie.numberOfSeasons ?? undefined,
    next_episode_to_air: movie.nextEpisodeToAir ?? undefined,
    last_episode_to_air: movie.lastEpisodeToAir ?? undefined,
    release_info: movie.releaseInfo ?? undefined,
  } as WatchlistItem;
}

const SNAPSHOT_PREFIX = "cinequeue_instant_snapshot:";
const snapshotMemo = new Map<string, { raw: string | null; parsed: LocalMovie[] }>();
const snapshotDebounceTimers = new Map<string, ReturnType<typeof setTimeout>>();

function writeInstantSnapshot(ownerId: string, movies: LocalMovie[]): void {
  try {
    if (typeof localStorage === "undefined") return;
    const slim = movies
      .filter((m) => !m.deletedAt)
      .map((m) => ({
        ...m,
        details: undefined, // keep localStorage lightweight; full details live in IndexedDB
      }));
    const raw = JSON.stringify(slim);
    localStorage.setItem(`${SNAPSHOT_PREFIX}${ownerId}`, raw);
    snapshotMemo.set(ownerId, { raw, parsed: slim });
  } catch {
    // Ignore storage quota or private-mode errors
  }
}

function readInstantSnapshot(ownerId: string): LocalMovie[] {
  try {
    if (typeof localStorage === "undefined") return [];
    const raw = localStorage.getItem(`${SNAPSHOT_PREFIX}${ownerId}`);
    if (!raw) {
      snapshotMemo.delete(ownerId);
      return [];
    }
    const cached = snapshotMemo.get(ownerId);
    if (cached && cached.raw === raw) {
      return cached.parsed;
    }
    const parsed = JSON.parse(raw);
    const clean = Array.isArray(parsed) ? (parsed as LocalMovie[]).filter((m) => !m.deletedAt) : [];
    snapshotMemo.set(ownerId, { raw, parsed: clean });
    return clean;
  } catch {
    return [];
  }
}

function scheduleRefreshOwnerSnapshot(ownerId: string): void {
  const existing = snapshotDebounceTimers.get(ownerId);
  if (existing !== undefined) {
    clearTimeout(existing);
  }
  const timer = setTimeout(() => {
    snapshotDebounceTimers.delete(ownerId);
    void refreshOwnerSnapshotNow(ownerId);
  }, 300);
  snapshotDebounceTimers.set(ownerId, timer);
}

async function refreshOwnerSnapshotNow(ownerId: string): Promise<void> {
  try {
    const allMovies = await db.movies.where("ownerId").equals(ownerId).toArray();
    writeInstantSnapshot(ownerId, allMovies.filter((m) => !m.deletedAt));
  } catch {
    // Ignore if DB is closing
  }
}

async function refreshOwnerSnapshot(ownerId: string): Promise<void> {
  scheduleRefreshOwnerSnapshot(ownerId);
}

export type MovieBatchMutation =
  | {
      type: "upsert";
      data: Partial<LocalMovie> & { title: string; tmdbId: number };
    }
  | {
      type: "delete";
      id?: string;
      tmdbId: number;
      mediaType: string;
      title?: string;
    };

function buildUpdatedLocalMovie(
  base: LocalMovie | undefined,
  movieData: Partial<LocalMovie> & { title: string; tmdbId: number },
  ownerId: string,
  nowIso: string,
  operationType: "upsert" | "delete",
  dbOriginal?: LocalMovie
): LocalMovie {
  const mediaType = movieData.mediaType || base?.mediaType || "movie";
  const id = movieData.id || base?.id || `${mediaType}_${movieData.tmdbId}`;
  return {
    id,
    tmdbId: movieData.tmdbId,
    mediaType,
    title: movieData.title,
    originalTitle: movieData.originalTitle ?? base?.originalTitle,
    overview: movieData.overview ?? base?.overview,
    posterPath: movieData.posterPath ?? base?.posterPath,
    backdropPath: movieData.backdropPath ?? base?.backdropPath,
    releaseDate: movieData.releaseDate ?? base?.releaseDate,
    firstAirDate: movieData.firstAirDate ?? base?.firstAirDate,
    status: movieData.status ?? base?.status ?? "queue",
    watchStatus: movieData.watchStatus ?? base?.watchStatus ?? "unwatched",
    rating:
      movieData.rating !== undefined
        ? movieData.rating && movieData.rating > 0
          ? movieData.rating
          : null
        : base?.rating ?? null,
    notes: movieData.notes ?? base?.notes ?? null,
    priority: movieData.priority ?? base?.priority ?? null,
    isOwned: movieData.isOwned ?? base?.isOwned ?? false,
    ownedFormat: movieData.ownedFormat ?? base?.ownedFormat,
    watchFreeStreaming: movieData.watchFreeStreaming ?? base?.watchFreeStreaming ?? false,
    watchOnSaleBuy: movieData.watchOnSaleBuy ?? base?.watchOnSaleBuy ?? false,
    targetRentalPrice:
      movieData.targetRentalPrice !== undefined
        ? normalizeTargetRentalPrice(movieData.targetRentalPrice)
        : base?.targetRentalPrice,
    streamingProviders: movieData.streamingProviders ?? base?.streamingProviders,
    theatricalAvailability: movieData.theatricalAvailability ?? base?.theatricalAvailability,
    availabilityUpdatedAt: movieData.availabilityUpdatedAt ?? base?.availabilityUpdatedAt,
    metadataUpdatedAt: movieData.metadataUpdatedAt ?? base?.metadataUpdatedAt,
    next_season: movieData.next_season ?? base?.next_season ?? null,
    seasons: movieData.seasons ?? base?.seasons ?? null,
    numberOfEpisodes: movieData.numberOfEpisodes ?? base?.numberOfEpisodes ?? null,
    numberOfSeasons: movieData.numberOfSeasons ?? base?.numberOfSeasons ?? null,
    nextEpisodeToAir: movieData.nextEpisodeToAir ?? base?.nextEpisodeToAir ?? null,
    lastEpisodeToAir: movieData.lastEpisodeToAir ?? base?.lastEpisodeToAir ?? null,
    showStatus: movieData.showStatus ?? base?.showStatus ?? null,
    releaseInfo: movieData.releaseInfo ?? base?.releaseInfo ?? null,
    details: movieData.details ?? base?.details,
    createdAt: dbOriginal?.createdAt || base?.createdAt || nowIso,
    updatedAt: nowIso,
    deletedAt: operationType === "delete" ? nowIso : undefined,
    version: ((dbOriginal?.version ?? base?.version) || 0) + 1,
    syncStatus: (dbOriginal?.remoteConflict ?? base?.remoteConflict) ? "conflict" : "pending_push",
    ownerId,
    localOnly: ownerId === "guest_local",
    serverRevision: dbOriginal?.serverRevision ?? base?.serverRevision,
    remoteConflict: dbOriginal?.remoteConflict ?? base?.remoteConflict,
  };
}

export const movieService = {
  getInstantWatchlist(ownerId: string): WatchlistItem[] {
    return readInstantSnapshot(ownerId).map(localMovieToWatchlistItem);
  },

  getInstantRatings(ownerId: string): RatedMovie[] {
    return readInstantSnapshot(ownerId)
      .filter((m) => typeof m.rating === "number" && m.rating > 0)
      .map((m) => {
        const formattedUrl = formatPosterUrl(m.posterPath);
        return {
          id: m.id,
          media_type: (m.mediaType as any) || "movie",
          tmdb_id: m.tmdbId ?? 0,
          title: m.title,
          poster_path: m.posterPath,
          poster_url: formattedUrl || m.posterPath || undefined,
          release_date: m.releaseDate,
          rating: m.rating!,
          updated_at: m.updatedAt,
        };
      });
  },

  async getMoviesForOwner(ownerId: string): Promise<LocalMovie[]> {
    const allMovies = await db.movies.where("ownerId").equals(ownerId).toArray();
    return allMovies.filter((m) => !m.deletedAt);
  },

  async getWatchlistForOwner(ownerId: string): Promise<WatchlistItem[]> {
    const movies = await this.getMoviesForOwner(ownerId);
    return movies.map(localMovieToWatchlistItem);
  },

  async getRatingsForOwner(ownerId: string): Promise<RatedMovie[]> {
    const movies = await this.getMoviesForOwner(ownerId);
    return movies
      .filter((m) => typeof m.rating === "number" && m.rating > 0)
      .map((m) => {
        const formattedUrl = formatPosterUrl(m.posterPath);
        return {
          id: m.id,
          media_type: (m.mediaType as any) || "movie",
          tmdb_id: m.tmdbId ?? 0,
          title: m.title,
          poster_path: m.posterPath,
          poster_url: formattedUrl || m.posterPath || undefined,
          release_date: m.releaseDate,
          rating: m.rating!,
          updated_at: m.updatedAt,
        };
      });
  },

  async applyMovieBatch(
    mutations: MovieBatchMutation[],
    ownerId: string
  ): Promise<LocalMovie[]> {
    if (mutations.length === 0) return [];
    const nowIso = new Date().toISOString();

    const savedMovies = await db.transaction("rw", db.movies, db.syncQueue, db.localMetadata, async () => {
      const dbOriginals = new Map<string, LocalMovie | undefined>();
      const workingRecords = new Map<string, LocalMovie>();
      const finalOpType = new Map<string, "upsert" | "delete">();
      const touchedIds: string[] = [];

      for (const mutation of mutations) {
        const mediaType =
          (mutation.type === "delete" ? mutation.mediaType : mutation.data.mediaType) || "movie";
        const tmdbId = mutation.type === "delete" ? mutation.tmdbId : mutation.data.tmdbId;
        const id =
          mutation.type === "delete"
            ? mutation.id ?? `${mediaType}_${tmdbId}`
            : mutation.data.id ?? `${mediaType}_${tmdbId}`;

        if (!dbOriginals.has(id)) {
          const existing = await db.movies.get([ownerId, id]);
          dbOriginals.set(id, existing);
          if (existing) {
            workingRecords.set(id, existing);
          }
          touchedIds.push(id);
        }

        const currentRecord = workingRecords.get(id);
        const dbOriginal = dbOriginals.get(id);
        const inputData =
          mutation.type === "delete"
            ? {
                id,
                tmdbId,
                mediaType,
                title: mutation.title ?? currentRecord?.title ?? "Deleted",
              }
            : { ...mutation.data, id, mediaType };

        const merged = buildUpdatedLocalMovie(
          currentRecord,
          inputData,
          ownerId,
          nowIso,
          mutation.type,
          dbOriginal
        );
        workingRecords.set(id, merged);
        finalOpType.set(id, mutation.type);
      }

      const output: LocalMovie[] = [];
      for (const id of touchedIds) {
        const finalMovie = workingRecords.get(id)!;
        const operationType = finalOpType.get(id)!;
        const rejected = await db.syncQueue
          .where("[ownerId+entityId]")
          .equals([ownerId, id])
          .filter((op) => op.status === "failed")
          .toArray();
        for (const op of rejected) {
          await db.localMetadata.put({
            key: `recovery:${ownerId}:${crypto.randomUUID()}`,
            value: { rejectedOperation: op },
            updatedAt: nowIso,
          });
          await db.syncQueue.delete(op.operationId);
        }

        await db.movies.put(finalMovie);
        if (!finalMovie.localOnly) {
          const op: SyncOperation = {
            operationId: crypto.randomUUID(),
            ownerId,
            entityType: "movie",
            entityId: id,
            operationType,
            payload: finalMovie,
            createdAt: nowIso,
            attemptCount: 0,
            status: finalMovie.remoteConflict ? "conflict" : "pending",
            baseRevision: finalMovie.serverRevision ?? "absent",
          };
          await db.syncQueue.put(op);
        }
        output.push(finalMovie);
      }
      return output;
    });

    await refreshOwnerSnapshot(ownerId);
    window.dispatchEvent(new CustomEvent("cinequeue-local-write", { detail: { ownerId } }));
    return savedMovies;
  },

  async saveMovie(
    movieData: Partial<LocalMovie> & { title: string; tmdbId: number },
    ownerId: string,
    operationType: "upsert" | "delete" = "upsert"
  ): Promise<LocalMovie> {
    const [movie] = await this.applyMovieBatch(
      [
        operationType === "delete"
          ? {
              type: "delete",
              id: movieData.id,
              tmdbId: movieData.tmdbId,
              mediaType: movieData.mediaType || "movie",
              title: movieData.title,
            }
          : {
              type: "upsert",
              data: movieData,
            },
      ],
      ownerId
    );
    return movie;
  },

  /**
   * Save a positive rating without pulling the title out of the list it is tracked on.
   * Titles in My Queue, To Watch, Monitoring or My Library keep their status; untracked
   * titles become "watched". Mirrors the dashboard's inline rating behaviour.
   */
  async rateMovie(
    movieData: Partial<LocalMovie> & { title: string; tmdbId: number; rating: number },
    ownerId: string
  ): Promise<LocalMovie> {
    const id = `${movieData.mediaType || "movie"}_${movieData.tmdbId}`;
    const existing = await db.movies.get([ownerId, id]);
    const live = existing && !existing.deletedAt ? existing : undefined;
    const trackedStatuses = ["queue", "to_watch", "following", "library"];
    const isTracked = Boolean(live && (live.isOwned || trackedStatuses.includes(live.status)));
    return this.saveMovie(
      {
        ...movieData,
        status: isTracked ? live!.status : "watched",
        watchStatus: "watched",
      },
      ownerId
    );
  },

  async deleteMovie(id: string, tmdbId: number, mediaType: string, ownerId: string): Promise<void> {
    await this.applyMovieBatch(
      [{ type: "delete", id, tmdbId, mediaType }],
      ownerId
    );
  },

  async migrateServerData(
    watchlistItems: WatchlistItem[],
    ratedItems: RatedMovie[],
    ownerId: string,
    isCurrent: () => boolean = () => true
  ): Promise<void> {
    await db.transaction("rw", db.movies, async () => {
      if (!isCurrent()) throw new Error("Workspace changed during import");
      const nowIso = new Date().toISOString();
      for (const item of watchlistItems) {
        const id = `${item.media_type || "movie"}_${item.tmdb_id ?? item.id}`;
        const existing = await db.movies.get([ownerId, id]);
        if (!existing || existing.syncStatus === "synced") {
          const localMovie = watchlistItemToLocalMovie(item, ownerId);
          localMovie.details = existing?.details;
          await db.movies.put(localMovie);
        }
      }

      for (const rate of ratedItems) {
        const id = `${rate.media_type || "movie"}_${rate.tmdb_id}`;
        const existing = await db.movies.get([ownerId, id]);
        if (existing) {
          if (existing.syncStatus !== "synced") continue;
          existing.rating = rate.rating;
          await db.movies.put(existing);
        } else {
          await db.movies.put({
            id,
            tmdbId: rate.tmdb_id,
            mediaType: rate.media_type || "movie",
            title: rate.title,
            posterPath: rate.poster_path || rate.poster_url || undefined,
            releaseDate: rate.release_date || undefined,
            status: "watched",
            watchStatus: "watched",
            rating: rate.rating,
            createdAt: rate.rated_at || nowIso,
            updatedAt: rate.updated_at || nowIso,
            version: 1,
            syncStatus: "synced",
            ownerId,
            localOnly: false,
          });
        }
      }
      if (!isCurrent()) throw new Error("Workspace changed during import");
    });
    await refreshOwnerSnapshot(ownerId);
  },

  async cacheDetails(ownerId: string, details: MediaDetails): Promise<void> {
    await db.movies.update([ownerId, `${details.media_type}_${details.id}`], {
      details, next_season: details.next_season, seasons: details.seasons,
      numberOfEpisodes: details.number_of_episodes, numberOfSeasons: details.number_of_seasons,
      nextEpisodeToAir: details.next_episode_to_air, lastEpisodeToAir: details.last_episode_to_air,
      showStatus: details.status, releaseInfo: details.release_info,
      theatricalAvailability: details.theatrical_release_date, metadataUpdatedAt: new Date().toISOString(),
    });
    await refreshOwnerSnapshot(ownerId);
  },

  async cacheDetailsBatch(ownerId: string, detailsList: MediaDetails[]): Promise<void> {
    if (!detailsList.length) return;
    const nowIso = new Date().toISOString();
    await db.transaction("rw", db.movies, async () => {
      const keys: [string, string][] = detailsList.map((d) => [ownerId, `${d.media_type}_${d.id}`]);
      const existingRows = await db.movies.bulkGet(keys);
      const toPut: LocalMovie[] = [];
      for (let i = 0; i < detailsList.length; i++) {
        const existing = existingRows[i];
        const details = detailsList[i];
        if (!existing) continue;
        toPut.push({
          ...existing,
          details,
          next_season: details.next_season,
          seasons: details.seasons,
          numberOfEpisodes: details.number_of_episodes,
          numberOfSeasons: details.number_of_seasons,
          nextEpisodeToAir: details.next_episode_to_air,
          lastEpisodeToAir: details.last_episode_to_air,
          showStatus: details.status,
          releaseInfo: details.release_info,
          theatricalAvailability: details.theatrical_release_date,
          metadataUpdatedAt: nowIso,
        });
      }
      if (toPut.length) {
        await db.movies.bulkPut(toPut);
      }
    });
    await refreshOwnerSnapshot(ownerId);
  },

  async applySnapshot(
    records: SyncRecord[], ownerId: string, cursor: string, isCurrent: () => boolean
  ): Promise<void> {
    await db.transaction("rw", db.movies, db.syncQueue, db.localMetadata, async () => {
      const now = new Date().toISOString();
      const local = await db.movies.where("ownerId").equals(ownerId).toArray();
      const remoteIds = new Set(records.map((record) => record.id));
      const existingRows = records.length
        ? await db.movies.bulkGet(records.map((record) => [ownerId, record.id] as [string, string]))
        : [];
      const toPut: LocalMovie[] = [];
      for (let i = 0; i < records.length; i++) {
        const record = records[i];
        const existing = existingRows[i];
        if (existing?.syncStatus === "conflict") {
          toPut.push({ ...existing, remoteConflict: record });
        } else if (!existing || existing.syncStatus === "synced") {
          toPut.push({
            ...existing, ...record, ownerId, localOnly: false,
            targetRentalPrice:
              record.targetRentalPrice !== undefined
                ? record.targetRentalPrice
                : existing?.targetRentalPrice,
            watchStatus: record.rating ? "watched" : "unwatched",
            serverRevision: record.revision, remoteConflict: undefined,
            syncStatus: "synced", version: existing?.version ?? 1,
            createdAt: existing?.createdAt ?? now, updatedAt: now,
          });
        }
      }
      const toDelete: [string, string][] = [];
      for (const movie of local) {
        if (remoteIds.has(movie.id) || movie.localOnly) continue;
        if (movie.syncStatus === "synced") toDelete.push([ownerId, movie.id]);
        else if (movie.remoteConflict) {
          toPut.push({
            ...movie,
            remoteConflict: { ...movie.remoteConflict, revision: "absent", deletedAt: now },
          });
        }
      }
      if (toPut.length) await db.movies.bulkPut(toPut);
      if (toDelete.length) await db.movies.bulkDelete(toDelete);
      await db.localMetadata.put({ key: `sync_cursor:${ownerId}`, value: cursor, updatedAt: now });
      if (!isCurrent()) throw new Error("Workspace changed during snapshot import");
    });
    await refreshOwnerSnapshot(ownerId);
  },

  async resolveConflict(ownerId: string, id: string, choice: "device" | "cloud"): Promise<void> {
    await db.transaction("rw", db.movies, db.syncQueue, db.localMetadata, async () => {
      const local = await db.movies.get([ownerId, id]);
      const remote = local?.remoteConflict;
      if (!local || !remote) throw new Error("This conflict is no longer available.");
      const now = new Date().toISOString();
      await db.localMetadata.put({
        key: `recovery:${ownerId}:${crypto.randomUUID()}`,
        value: { local, remote, choice }, updatedAt: now,
      });
      await db.syncQueue.where("[ownerId+entityId]").equals([ownerId, id]).delete();
      if (choice === "cloud") {
        if (remote.deletedAt) await db.movies.delete([ownerId, id]);
        else await db.movies.put({
          ...local, ...remote, serverRevision: remote.revision, remoteConflict: undefined,
          syncStatus: "synced", updatedAt: now,
          watchStatus: remote.rating ? "watched" : "unwatched",
        });
      } else {
        const movie = { ...local, serverRevision: remote.revision, remoteConflict: undefined, syncStatus: "pending_push" as const };
        await db.movies.put(movie);
        await db.syncQueue.put({
          operationId: crypto.randomUUID(), ownerId, entityType: "movie", entityId: id,
          operationType: movie.deletedAt ? "delete" : "upsert", payload: movie,
          baseRevision: remote.revision, createdAt: now, attemptCount: 0, status: "pending",
        });
      }
    });
    await refreshOwnerSnapshot(ownerId);
    window.dispatchEvent(new CustomEvent("cinequeue-data-changed", { detail: { ownerId } }));
    window.dispatchEvent(new CustomEvent("cinequeue-local-write", { detail: { ownerId } }));
  },

  async getCachedDetails(ownerId: string, mediaType: string, tmdbId: number): Promise<MediaDetails | null> {
    const movie = await db.movies.get([ownerId, `${mediaType}_${tmdbId}`]);
    if (!movie || movie.deletedAt) return null;
    return movie.details ?? {
      ...localMovieToWatchlistItem(movie),
      watch_providers: { categories: {} },
      reviews: [],
      news: [],
      release_info: movie.releaseInfo ?? {},
    };
  },

  async cacheDiscoveryFeed(feedKey: string, items: unknown[], ownerId = "shared"): Promise<void> {
    await db.localMetadata.put({
      key: `discovery_feed:${ownerId}:${feedKey}`,
      value: items,
      updatedAt: new Date().toISOString(),
    });
  },

  async getCachedDiscoveryFeed<T = unknown>(
    feedKey: string,
    ownerId = "shared"
  ): Promise<{ items: T[]; updatedAt: string } | null> {
    const record = await db.localMetadata.get(`discovery_feed:${ownerId}:${feedKey}`);
    if (!record || !Array.isArray(record.value)) return null;
    return { items: record.value as T[], updatedAt: record.updatedAt };
  },

  async clearLocalData(ownerId?: string): Promise<void> {
    if (ownerId) {
      snapshotMemo.delete(ownerId);
      const t = snapshotDebounceTimers.get(ownerId);
      if (t !== undefined) {
        clearTimeout(t);
        snapshotDebounceTimers.delete(ownerId);
      }
    } else {
      snapshotMemo.clear();
      for (const t of snapshotDebounceTimers.values()) clearTimeout(t);
      snapshotDebounceTimers.clear();
    }
    try {
      if (typeof localStorage !== "undefined") {
        if (ownerId) {
          localStorage.removeItem(`${SNAPSHOT_PREFIX}${ownerId}`);
          localStorage.removeItem(`sync_hash:${ownerId}`);
          localStorage.removeItem(`cw_snapshot:${ownerId}`);
          localStorage.removeItem(`sports_prefs:${ownerId}`);
          localStorage.removeItem(`cinequeue_sports_schedule:${ownerId}`);
          localStorage.removeItem("cinequeue_sports_schedule");
          for (let i = localStorage.length - 1; i >= 0; i--) {
            const k = localStorage.key(i);
            if (k && k.startsWith(`enrichedAt:${ownerId}:`)) {
              localStorage.removeItem(k);
            }
          }
        } else {
          for (let i = localStorage.length - 1; i >= 0; i--) {
            const k = localStorage.key(i);
            if (
              k &&
              (k.startsWith(SNAPSHOT_PREFIX) ||
                k.startsWith("sync_hash:") ||
                k.startsWith("cw_snapshot:") ||
                k.startsWith("enrichedAt:") ||
                k.startsWith("sports_prefs:") ||
                k.startsWith("cinequeue_sports_schedule"))
            ) {
              localStorage.removeItem(k);
            }
          }
        }
      }
      if (typeof sessionStorage !== "undefined") {
        if (ownerId) {
          sessionStorage.removeItem(`cinequeue_briefing_session_id:${ownerId}`);
          sessionStorage.removeItem(`cinequeue_briefing_dismissed:${ownerId}`);
          sessionStorage.removeItem("cinequeue_briefing_session_id");
          sessionStorage.removeItem("cinequeue_briefing_dismissed");
        } else {
          for (let i = sessionStorage.length - 1; i >= 0; i--) {
            const k = sessionStorage.key(i);
            if (k && k.startsWith("cinequeue_briefing_")) {
              sessionStorage.removeItem(k);
            }
          }
        }
      }
    } catch {
      // Ignore storage access errors
    }
    await db.transaction("rw", db.movies, db.syncQueue, db.localMetadata, async () => {
      if (ownerId) {
        const userMovies = await db.movies.where("ownerId").equals(ownerId).toArray();
        const ids: [string, string][] = userMovies.map((m) => [ownerId, m.id]);
        await db.movies.bulkDelete(ids);
        await db.syncQueue.where("ownerId").equals(ownerId).delete();
        await db.localMetadata.delete(`sync_cursor:${ownerId}`);
        await db.localMetadata.delete(`sports_prefs:${ownerId}`);
        await db.localMetadata.delete(`sports_schedule:${ownerId}`);
        await db.localMetadata.delete(`spoiler_prefs:${ownerId}`);
        await db.localMetadata.delete(`tv_progress:${ownerId}`);
        await db.localMetadata.delete(`continue_watching:${ownerId}`);
        await db.localMetadata.delete("sports_schedule");
        await db.localMetadata
          .filter(
            (m) =>
              m.key.startsWith(`recovery:${ownerId}:`) ||
              m.key.startsWith(`healed_sync:${ownerId}:`) ||
              m.key.startsWith(`discovery_feed:${ownerId}:`)
          )
          .delete();
      } else {
        await db.movies.clear();
        await db.syncQueue.clear();
        // Preserve active cross-tab sync lease locks while clearing user metadata
        await db.localMetadata.filter((m) => !m.key.startsWith("sync_lease:")).delete();
      }
    });
  },
};
