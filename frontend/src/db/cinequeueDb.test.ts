import "fake-indexeddb/auto";
import Dexie from "dexie";
import { expect, it } from "vitest";
import { CineQueueDatabase } from "./cinequeueDb";

it("migrates legacy movies and payload owners without assigning unknown operations to a login", async () => {
  const name = `migration-${crypto.randomUUID()}`;
  const legacy = new Dexie(name);
  legacy.version(1).stores({
    movies: "id, tmdbId, mediaType, status, watchStatus, rating, ownerId, syncStatus, deletedAt, [ownerId+deletedAt]",
    syncQueue: "operationId, entityType, entityId, status, createdAt, attemptCount",
    localMetadata: "key",
  });
  const migrated = new CineQueueDatabase(name);
  try {
    await legacy.table("movies").put({ id: "movie_1", ownerId: "A", title: "Legacy", rating: 5 });
    await legacy.table("syncQueue").bulkPut([
      { operationId: "owned", entityId: "movie_1", payload: { ownerId: "A" }, status: "pending" },
      { operationId: "unknown", entityId: "movie_1", payload: {}, status: "pending" },
    ]);
    legacy.close();
    await migrated.open();
    expect((await migrated.movies.get(["A", "movie_1"]))?.rating).toBe(5);
    expect((await migrated.syncQueue.get("owned"))?.ownerId).toBe("A");
    expect((await migrated.syncQueue.get("unknown"))?.status).toBe("failed");
    expect((await migrated.syncQueue.get("unknown"))?.ownerId).toBe("");
    await migrated.movies.put({ ...(await migrated.movies.get(["A", "movie_1"]))!, ownerId: "B", rating: 2 });
    expect(await migrated.movies.count()).toBe(2);
  } finally {
    legacy.close();
    await migrated.delete();
  }
});

it("upgrades from v3 to v4 with compound syncQueue indexes and preserves existing data", async () => {
  const name = `upgrade-v4-${crypto.randomUUID()}`;
  const v3 = new Dexie(name);
  v3.version(1).stores({
    movies: "id, tmdbId, mediaType, status, watchStatus, rating, ownerId, syncStatus, deletedAt, [ownerId+deletedAt]",
    syncQueue: "operationId, entityType, entityId, status, createdAt, attemptCount",
    localMetadata: "key",
  });
  v3.version(2).stores({
    ownerMovies: "[ownerId+id], ownerId, tmdbId, syncStatus, deletedAt",
    syncQueue: "operationId, ownerId, entityType, entityId, status, createdAt, attemptCount",
  });
  v3.version(3).stores({ movies: null });

  const upgraded = new CineQueueDatabase(name);
  try {
    await v3.table("ownerMovies").put({
      id: "movie_42",
      tmdbId: 42,
      mediaType: "movie",
      title: "Upgraded Title",
      status: "queue",
      watchStatus: "unwatched",
      createdAt: "2026-01-01T00:00:00.000Z",
      updatedAt: "2026-01-01T00:00:00.000Z",
      version: 1,
      syncStatus: "synced",
      ownerId: "user1",
      localOnly: false,
    });
    await v3.table("syncQueue").bulkPut([
      {
        operationId: "op1",
        ownerId: "user1",
        entityType: "movie",
        entityId: "movie_42",
        operationType: "upsert",
        payload: { ownerId: "user1" },
        createdAt: "2026-01-01T00:00:00.000Z",
        attemptCount: 0,
        status: "pending",
      },
      {
        operationId: "op2",
        ownerId: "user1",
        entityType: "movie",
        entityId: "movie_99",
        operationType: "upsert",
        payload: { ownerId: "user1" },
        createdAt: "2026-01-01T00:00:00.000Z",
        attemptCount: 0,
        status: "failed",
      },
    ]);
    await v3.table("localMetadata").put({ key: "k1", value: "v1", updatedAt: "2026-01-01T00:00:00.000Z" });
    v3.close();

    await upgraded.open();
    expect((await upgraded.movies.get(["user1", "movie_42"]))?.title).toBe("Upgraded Title");
    expect((await upgraded.localMetadata.get("k1"))?.value).toBe("v1");
    expect(await upgraded.syncQueue.where("[ownerId+entityId]").equals(["user1", "movie_42"]).count()).toBe(1);
    expect(await upgraded.syncQueue.where("[ownerId+status]").equals(["user1", "failed"]).count()).toBe(1);
    expect(
      await upgraded.syncQueue
        .where("[ownerId+status]")
        .anyOf([["user1", "pending"], ["user1", "failed"]])
        .count()
    ).toBe(2);
  } finally {
    v3.close();
    await upgraded.delete();
  }
});
