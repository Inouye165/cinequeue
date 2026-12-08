import "fake-indexeddb/auto";
import { beforeEach, expect, it } from "vitest";
import { db } from "../db/cinequeueDb";
import { movieService } from "./movieService";

beforeEach(async () => { await movieService.clearLocalData(); });

it.each([
  ["queue", false],
  ["to_watch", false],
  ["following", false],
  ["library", true],
] as const)("rating a title tracked as %s keeps it on that list", async (status, isOwned) => {
  await movieService.saveMovie({ tmdbId: 10, mediaType: "movie", title: "Tracked", status, isOwned }, "A");

  await movieService.rateMovie({ tmdbId: 10, mediaType: "movie", title: "Tracked", rating: 4 }, "A");

  const saved = await db.movies.get(["A", "movie_10"]);
  expect(saved?.status).toBe(status);
  expect(saved?.rating).toBe(4);
  expect(saved?.watchStatus).toBe("watched");
});

it("rating an untracked title records it as watched", async () => {
  await movieService.rateMovie({ tmdbId: 11, mediaType: "tv", title: "New", rating: 5 }, "A");

  const saved = await db.movies.get(["A", "tv_11"]);
  expect(saved?.status).toBe("watched");
  expect(saved?.rating).toBe(5);
});

it("rating a previously deleted title does not revive its old list placement", async () => {
  await movieService.saveMovie({ tmdbId: 12, mediaType: "movie", title: "Gone", status: "following" }, "guest_local");
  await movieService.deleteMovie("movie_12", 12, "movie", "guest_local");

  await movieService.rateMovie({ tmdbId: 12, mediaType: "movie", title: "Gone", rating: 3 }, "guest_local");

  expect((await db.movies.get(["guest_local", "movie_12"]))?.status).toBe("watched");
});
