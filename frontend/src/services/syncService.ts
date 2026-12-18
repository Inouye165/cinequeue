import { liveQuery } from "dexie";
import { db, type SyncOperation } from "../db/cinequeueDb";
import { movieService } from "./movieService";
import { parsePush, parseSnapshot } from "./syncProtocol";
import { withSyncLock } from "./syncLock";
import { getCsrfCookie } from "../api";

export type SyncState = "available_offline" | "local_loaded" | "offline" |
  "waiting_to_sync" | "syncing" | "synced" | "sign_in_to_sync" | "sync_error" | "conflict";

export interface SyncStatusInfo {
  state: SyncState;
  pendingCount: number;
  conflictCount?: number;
  failedCount?: number;
  lastSyncTime: string | null;
  error?: string | null;
}

class SyncRequestError extends Error {
  constructor(public readonly status: number) {
    super(`Sync request failed (${status})`);
  }
}

function syncHashKey(ownerId: string): string {
  return `sync_hash:${ownerId}`;
}

function readStoredSyncHash(ownerId: string): string | null {
  try {
    if (typeof localStorage === "undefined") return null;
    return localStorage.getItem(syncHashKey(ownerId));
  } catch {
    return null;
  }
}

function writeStoredSyncHash(ownerId: string, hash: string | undefined): void {
  try {
    if (typeof localStorage === "undefined") return;
    if (hash) {
      localStorage.setItem(syncHashKey(ownerId), hash);
    } else {
      localStorage.removeItem(syncHashKey(ownerId));
    }
  } catch {
    // Ignore storage errors
  }
}

export class SyncService {
  private ownerId: string | null = null;
  private workspaceId: string | null = null;
  private generation = 0;
  private controller: AbortController | null = null;
  private running: Promise<boolean> | null = null;
  private resyncRequested = false;
  private retryTimer: number | null = null;
  private lastFocusSyncAt = 0;
  private listeners = new Set<(status: SyncStatusInfo) => void>();
  private statusInfo: SyncStatusInfo = { state: "available_offline", pendingCount: 0, lastSyncTime: null };

  constructor(private automatic = true) {
    if (automatic) {
      window.addEventListener("online", () => { void this.triggerSync(); });
      window.addEventListener("focus", () => {
        const now = Date.now();
        if (now - this.lastFocusSyncAt < 120_000) return;
        this.lastFocusSyncAt = now;
        void this.triggerSync();
      });
      window.addEventListener("cinequeue-local-write", (event: Event) => {
        const detailOwner = (event as CustomEvent<{ ownerId?: string }>).detail?.ownerId;
        if (detailOwner && this.ownerId && detailOwner !== this.ownerId) {
          return;
        }
        void this.refreshStatus();
        void this.triggerSync(detailOwner ?? this.ownerId ?? undefined, { fromLocalWrite: true });
      });
      window.addEventListener("offline", () => {
        this.controller?.abort();
        this.updateStatus({ state: "offline" });
      });
      liveQuery(() => {
        const activeOwner = this.workspaceId;
        if (activeOwner) {
          return db.syncQueue
            .where("[ownerId+status]")
            .anyOf([
              [activeOwner, "pending"],
              [activeOwner, "syncing"],
              [activeOwner, "failed"],
              [activeOwner, "conflict"],
            ])
            .count();
        }
        return db.syncQueue.where("status").notEqual("synced").count();
      }).subscribe({
        next: () => { void this.refreshStatus(); },
        error: (error) => this.updateStatus({ state: "sync_error", error: `Device storage unavailable: ${String(error)}` }),
      });
    }
  }

  public setWorkspaceOwner(ownerId: string): void {
    this.workspaceId = ownerId;
    void this.refreshStatus();
  }

  public setAuthenticatedOwner(ownerId: string | null): void {
    if (this.ownerId === ownerId) return;
    const prevOwner = this.ownerId;
    if (prevOwner) {
      writeStoredSyncHash(prevOwner, undefined);
    }
    this.controller?.abort();
    this.controller = null;
    this.running = null;
    this.resyncRequested = false;
    if (this.retryTimer !== null) window.clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.generation++;
    this.ownerId = ownerId;
    if (ownerId) this.workspaceId = ownerId;
    this.updateStatus({ state: ownerId ? "local_loaded" : "sign_in_to_sync", pendingCount: 0, lastSyncTime: null, error: null });
    void this.refreshStatus();
  }

  public subscribe(listener: (status: SyncStatusInfo) => void): () => void {
    this.listeners.add(listener);
    listener(this.statusInfo);
    return () => this.listeners.delete(listener);
  }
  public getStatus(): SyncStatusInfo { return this.statusInfo; }
  private updateStatus(partial: Partial<SyncStatusInfo>): void {
    this.statusInfo = { ...this.statusInfo, ...partial };
    this.listeners.forEach((listener) => listener(this.statusInfo));
  }
  public async getPendingCount(ownerId = this.workspaceId): Promise<number> {
    if (!ownerId) return 0;
    return db.syncQueue
      .where("[ownerId+status]")
      .anyOf([
        [ownerId, "pending"],
        [ownerId, "syncing"],
        [ownerId, "failed"],
        [ownerId, "conflict"],
      ])
      .count();
  }
  private async refreshStatus(): Promise<void> {
    const ownerId = this.workspaceId;
    const generation = this.generation;
    if (!ownerId) return;
    try {
      const [pending, failedCount, conflicts] = await Promise.all([
        db.syncQueue
          .where("[ownerId+status]")
          .anyOf([
            [ownerId, "pending"],
            [ownerId, "syncing"],
            [ownerId, "failed"],
            [ownerId, "conflict"],
          ])
          .count(),
        db.syncQueue.where("[ownerId+status]").equals([ownerId, "failed"]).count(),
        db.movies.where("ownerId").equals(ownerId).filter((movie) => !!movie.remoteConflict).count(),
      ]);
      if (generation !== this.generation || ownerId !== this.workspaceId) return;
      this.updateStatus({
        pendingCount: pending, conflictCount: conflicts, failedCount,
        ...(!this.controller ? { state: conflicts ? "conflict" :
          ownerId === "guest_local" ? "available_offline" :
          !navigator.onLine ? "offline" : !this.ownerId ? "sign_in_to_sync" :
          failedCount > 0 ? "sync_error" :
          this.statusInfo.error ? this.statusInfo.state :
          pending ? "waiting_to_sync" : this.statusInfo.state } : {}),
      });
    } catch (error) {
      this.updateStatus({ state: "sync_error", error: `Device storage unavailable: ${String(error)}` });
    }
  }

  public async waitForIdle(): Promise<boolean> {
    if (!this.running) {
      return (await this.getPendingCount(this.ownerId)) === 0;
    }
    return this.running;
  }

  public triggerSync(requestedOwner?: string, options?: { fromLocalWrite?: boolean }): Promise<boolean> {
    const ownerId = this.ownerId;
    if (!ownerId || ownerId === "guest_local" || (requestedOwner && requestedOwner !== ownerId)) return Promise.resolve(false);
    if (this.running) {
      if (options?.fromLocalWrite) {
        this.resyncRequested = true;
      }
      return this.running;
    }
    if (!navigator.onLine) {
      void this.refreshStatus();
      this.updateStatus({ state: "offline" });
      return Promise.resolve(false);
    }
    const generation = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    let entered = false;
    const run = withSyncLock(ownerId, controller, () => {
      entered = true;
      return this.runSync(ownerId, generation, controller);
    })
      .catch((error) => {
        if (generation === this.generation && !controller.signal.aborted) {
          this.updateStatus({ state: "sync_error", error: String(error) });
        }
        return false;
      }).finally(async () => {
        if (this.running === run) {
          this.running = null;
          this.controller = null;
          await this.refreshStatus();
          try {
            const ready = await db.syncQueue
              .where("[ownerId+status]")
              .anyOf([[ownerId, "pending"], [ownerId, "syncing"]])
              .toArray();
            if (this.statusInfo.state !== "sign_in_to_sync" && this.ownerId === ownerId && navigator.onLine) {
              if (!entered) this.schedule(ownerId, 1000);
              else if (ready.length) this.schedule(ownerId, Math.max(250, Math.min(...ready.map((op) =>
                op.nextAttemptAt ? Date.parse(op.nextAttemptAt) - Date.now() : 250))));
            }
          } catch (error) {
            this.updateStatus({ state: "sync_error", error: `Device storage unavailable: ${String(error)}` });
          }
        }
      });
    this.running = run;
    return run;
  }

  private schedule(ownerId: string, delay: number): void {
    if (!this.automatic || this.ownerId !== ownerId || this.retryTimer !== null) return;
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = null;
      void this.triggerSync(ownerId);
    }, delay);
  }

  private async runSync(ownerId: string, generation: number, controller: AbortController): Promise<boolean> {
    const current = () => generation === this.generation && !controller.signal.aborted;
    const deadline = window.setTimeout(() => controller.abort(), 30000);
    const send = async (url: string, body?: unknown) => {
      const result = await fetch(url, {
        method: body ? "POST" : "GET", credentials: "include", signal: controller.signal,
        headers: { "Content-Type": "application/json", "X-Sync-Owner": ownerId, ...(body && getCsrfCookie() ? { "X-CSRF-Token": getCsrfCookie()! } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      if (!current()) throw new Error("Workspace changed during sync");
      if (!result.ok) {
        if ([401, 403, 409].includes(result.status)) this.updateStatus({ state: "sign_in_to_sync" });
        throw new SyncRequestError(result.status);
      }
      return result.json() as Promise<unknown>;
    };
    let batch: SyncOperation[] = [];
    try {
      this.updateStatus({ state: "syncing", error: null });
      let ops: SyncOperation[] = [];
      for (let cycle = 0; cycle < 5; cycle++) {
        this.resyncRequested = false;
        for (let round = 0; round < 10; round++) {
          await db.syncQueue.where("ownerId").equals(ownerId)
            .filter((op) => op.payload.ownerId !== ownerId && op.status !== "failed")
            .modify({ status: "failed", lastError: "Operation payload owner does not match this workspace; upload blocked." });
          const queuedOps = await db.syncQueue.where("ownerId").equals(ownerId).sortBy("createdAt");
          const seen = new Set<string>();
          batch = queuedOps.filter((op) => {
            if (seen.has(op.entityId)) return false;
            seen.add(op.entityId);
            return op.payload.ownerId === ownerId && (op.status === "pending" || op.status === "syncing") &&
              (!op.nextAttemptAt || Date.parse(op.nextAttemptAt) <= Date.now());
          }).slice(0, 50);
          if (!current()) return false;
          if (!batch.length) break;
          await db.transaction("rw", db.syncQueue, async () => {
            for (const op of batch) {
              op.attemptCount++;
              op.lastAttemptAt = new Date().toISOString();
              op.baseRevision ??= "absent";
              op.status = "syncing";
              await db.syncQueue.put(op);
            }
            if (!current()) throw new Error("Workspace changed before push");
          });
          const result = parsePush(await send("/api/sync/movies/push", { protocolVersion: 2, operations: batch }));
          if (!current()) return false;
          const batchOpIds = new Set(batch.map((sent) => sent.operationId));
          const appliedById = new Map(result.applied_operations.map((item) => [item.operationId, item]));
          const conflictById = new Map(result.conflicts.map((item) => [item.operationId, item]));
          const failureById = new Map(result.failed_operations.map((item) => [item.operationId, item]));
          const received = new Set<string>();
          for (const op of [...result.applied_operations, ...result.conflicts, ...result.failed_operations]) {
            if (received.has(op.operationId) || !batchOpIds.has(op.operationId)) {
              throw new Error("Invalid sync acknowledgement operation ID.");
            }
            received.add(op.operationId);
          }
          if (received.size !== batch.length) throw new Error("Incomplete sync acknowledgement; pending changes retained.");
          await db.transaction("rw", db.movies, db.syncQueue, async () => {
            for (const op of batch) {
              const applied = appliedById.get(op.operationId);
              const conflict = conflictById.get(op.operationId);
              const failure = failureById.get(op.operationId);
              const movie = await db.movies.get([ownerId, op.entityId]);
              if (applied) {
                await db.syncQueue.delete(op.operationId);
                // Only unattempted descendants may be rebased; retries keep the original request.
                await db.syncQueue.where("[ownerId+entityId]").equals([ownerId, op.entityId])
                  .filter((next) => next.attemptCount === 0)
                  .modify({ baseRevision: applied.revision });
                const remaining = await db.syncQueue.where("[ownerId+entityId]").equals([ownerId, op.entityId]).count();
                if (movie) await db.movies.update([ownerId, op.entityId], {
                  serverRevision: applied.revision,
                  syncStatus: remaining || movie.version !== op.payload.version ? "pending_push" : "synced",
                });
              } else if (conflict) {
                if (conflict.entityId !== op.entityId || conflict.remote.id !== op.entityId) throw new Error("Conflict belongs to a different title.");
                if (movie) await db.movies.update([ownerId, op.entityId], { syncStatus: "conflict", remoteConflict: conflict.remote });
                await db.syncQueue.where("[ownerId+entityId]").equals([ownerId, op.entityId])
                  .modify({ status: "conflict", lastError: "Choose the device or cloud version." });
              } else if (failure) {
                await db.syncQueue.update(op.operationId, { status: "failed", lastError: failure.reason });
              }
            }
            if (!current()) throw new Error("Workspace changed during acknowledgement");
          });
          batch = [];
        }
        const knownHash = readStoredSyncHash(ownerId);
        const pullUrl = knownHash
          ? `/api/sync/movies/pull?protocolVersion=2&known_hash=${encodeURIComponent(knownHash)}`
          : "/api/sync/movies/pull?protocolVersion=2";
        const snapshot = parseSnapshot(await send(pullUrl));
        if (!current()) return false;
        if (!snapshot.unchanged) {
          await movieService.applySnapshot(snapshot.records, ownerId, snapshot.next_cursor, current);
          if (!current()) return false;
          if (snapshot.snapshot_hash) {
            writeStoredSyncHash(ownerId, snapshot.snapshot_hash);
          }
        } else if (snapshot.snapshot_hash) {
          writeStoredSyncHash(ownerId, snapshot.snapshot_hash);
        }
        ops = await db.syncQueue.where("ownerId").equals(ownerId).toArray();
        if (!current()) return false;
        const hasReadyPending = ops.some(
          (op) =>
            (op.status === "pending" || op.status === "syncing") &&
            (!op.nextAttemptAt || Date.parse(op.nextAttemptAt) <= Date.now())
        );
        if (!hasReadyPending) break;
        if (!this.resyncRequested && cycle >= 4) break;
      }
      const conflicts = await db.movies.where("ownerId").equals(ownerId).filter((movie) => !!movie.remoteConflict).count();
      const failures = ops.filter((op) => op.status === "failed");
      const pending = ops.length;
      const retry = ops.filter((op) => op.status === "pending" || op.status === "syncing");
      if (retry.length) this.schedule(ownerId, Math.max(250, Math.min(...retry.map((op) => op.nextAttemptAt ? Date.parse(op.nextAttemptAt) - Date.now() : 250))));
      this.updateStatus({
        state: conflicts ? "conflict" : failures.length ? "sync_error" : pending ? "waiting_to_sync" : "synced",
        pendingCount: pending, lastSyncTime: new Date().toISOString(),
        error: failures.length ? failures.map((op) => op.lastError).join("; ") : null,
      });
      window.dispatchEvent(new CustomEvent("cinequeue-data-changed", { detail: { ownerId } }));
      return pending === 0 && conflicts === 0;
    } catch (error) {
      if (generation === this.generation) {
        console.error("Sync failed:", error);
        const delay = Math.min(60000, 1000 * 2 ** Math.min(6, Math.max(0, ...batch.map((op) => op.attemptCount))));
        const rejected = error instanceof SyncRequestError && error.status >= 400 &&
          error.status < 500 && ![401, 403, 408, 409, 429].includes(error.status);
        await db.transaction("rw", db.syncQueue, async () => {
          for (const op of batch) await db.syncQueue.update(op.operationId, {
            status: rejected ? "failed" : "pending", lastError: String(error),
            nextAttemptAt: rejected ? undefined : new Date(Date.now() + delay).toISOString(),
          });
        });
        const signIn = this.statusInfo.state === "sign_in_to_sync";
        this.updateStatus({ state: signIn ? "sign_in_to_sync" : navigator.onLine ? "sync_error" : "offline", error: String(error) });
        if (!signIn && !rejected && navigator.onLine) this.schedule(ownerId, delay);
      }
      return false;
    } finally {
      window.clearTimeout(deadline);
    }
  }

  public async retryAll(ownerId: string): Promise<boolean> {
    const generation = this.generation;
    try {
      await db.syncQueue
        .where("[ownerId+status]")
        .anyOf([[ownerId, "failed"], [ownerId, "pending"]])
        .modify({ status: "pending", nextAttemptAt: undefined });
    } catch (error) {
      console.error("Could not retry device changes:", error);
      if (generation === this.generation && ownerId === this.workspaceId) {
        this.updateStatus({ state: "sync_error", error: `Could not retry device changes: ${String(error)}` });
      }
      return false;
    }
    return this.triggerSync(ownerId);
  }

  public async retryFailed(ownerId: string): Promise<boolean> {
    return this.retryOperations(ownerId, "failed");
  }

  public async retryNow(ownerId: string): Promise<boolean> {
    return this.retryOperations(ownerId, "pending");
  }

  private async retryOperations(ownerId: string, status: "failed" | "pending"): Promise<boolean> {
    const generation = this.generation;
    try {
      await db.syncQueue.where("[ownerId+status]").equals([ownerId, status])
        .modify({ status: "pending", nextAttemptAt: undefined });
    } catch (error) {
      console.error("Could not retry device changes:", error);
      if (generation === this.generation && ownerId === this.workspaceId) {
        this.updateStatus({ state: "sync_error", error: `Could not retry device changes: ${String(error)}` });
      }
      return false;
    }
    return this.triggerSync(ownerId);
  }

  public async clearWorkspace(ownerId: string): Promise<void> {
    const inflight = this.running;
    this.controller?.abort();
    if (inflight) {
      await inflight.catch(() => {});
    }
    const controller = new AbortController();
    const cleared = await withSyncLock(ownerId, controller, async () => {
      await movieService.clearLocalData(ownerId);
      return true;
    }, { ifAvailable: true });
    if (!cleared) throw new Error("Another tab is syncing. Try clearing again after it finishes.");
    await this.refreshStatus();
  }
}

export const syncService = new SyncService();
