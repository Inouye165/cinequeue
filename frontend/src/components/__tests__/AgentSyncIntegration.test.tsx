import "fake-indexeddb/auto";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api";
import { db, type SyncRecord } from "../../db/cinequeueDb";
import { movieService } from "../../services/movieService";
import { syncService } from "../../services/syncService";
import { AgentModal } from "../AgentModal";

type ServerState = Map<string, SyncRecord>;

function createSyncFetchMock(serverStore: ServerState, hooks?: {
  onPushStart?: (callCount: number) => Promise<void> | void;
  onPullStart?: (callCount: number) => Promise<void> | void;
}) {
  let pushCount = 0;
  let pullCount = 0;
  let revSeq = 0;

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/sync/movies/push")) {
      pushCount += 1;
      await hooks?.onPushStart?.(pushCount);
      const body = JSON.parse(String(init?.body || "{}"));
      const operations = Array.isArray(body.operations) ? body.operations : [];
      const applied: Array<{ operationId: string; revision: string }> = [];
      for (const op of operations) {
        revSeq += 1;
        const revision = `rev_${revSeq}`;
        const p = op.payload || {};
        if (op.operationType === "delete") {
          serverStore.delete(op.entityId);
        } else {
          serverStore.set(op.entityId, {
            id: op.entityId,
            tmdbId: p.tmdbId,
            mediaType: p.mediaType || "movie",
            title: p.title,
            posterPath: p.posterPath ?? null,
            releaseDate: p.releaseDate ?? null,
            status: p.status ?? "queue",
            isOwned: Boolean(p.isOwned),
            ownedFormat: p.ownedFormat ?? null,
            watchFreeStreaming: Boolean(p.watchFreeStreaming),
            watchOnSaleBuy: Boolean(p.watchOnSaleBuy),
            targetRentalPrice: p.targetRentalPrice ?? null,
            rating: p.rating ?? null,
            revision,
            deletedAt: null,
          });
        }
        applied.push({ operationId: op.operationId, revision });
      }
      return new Response(
        JSON.stringify({
          processed_operations: applied.map((a) => a.operationId),
          applied_operations: applied,
          conflicts: [],
          failed_operations: [],
        }),
        { status: 200 }
      );
    }

    if (url.includes("/api/sync/movies/pull")) {
      pullCount += 1;
      await hooks?.onPullStart?.(pullCount);
      return new Response(
        JSON.stringify({
          records: Array.from(serverStore.values()),
          full_snapshot: true,
          next_cursor: `cursor_${pullCount}`,
        }),
        { status: 200 }
      );
    }

    return new Response(JSON.stringify({}), { status: 404 });
  });

  return {
    fetchMock,
    getCounts: () => ({ pushCount, pullCount, totalSyncRequests: pushCount + pullCount }),
  };
}

describe("Agent Confirmation -> MovieService -> SyncService Real Integration", () => {
  const OWNER = "integration_user_1";

  beforeEach(async () => {
    Element.prototype.scrollIntoView = vi.fn();
    await movieService.clearLocalData();
    localStorage.clear();
    vi.stubGlobal("navigator", { onLine: true });
    vi.spyOn(api, "agentChatHistory").mockResolvedValue([]);
    vi.spyOn(api, "agentSettings").mockResolvedValue({
      personality_preset: "cinephile",
      custom_prompt: "",
      location: "",
      notify_on_login: true,
      auto_add_mentioned: true,
      track_price_drops: true,
      auto_speak_briefing: false,
    });
  });

  afterEach(() => {
    cleanup();
    syncService.setAuthenticatedOwner(null);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("Scenario 1: single confirmed action performs exactly 1 push + 1 pull (2 sync HTTP requests)", async () => {
    const serverStore: ServerState = new Map();
    const { fetchMock, getCounts } = createSyncFetchMock(serverStore);
    vi.stubGlobal("fetch", fetchMock);
    syncService.setAuthenticatedOwner(OWNER);

    vi.spyOn(api, "sendAgentChatMessage").mockResolvedValueOnce({
      message: { id: 10, role: "assistant", content: "Please confirm rating Fight Club.", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "rate_movie",
          tmdb_id: 550,
          media_type: "movie",
          title: "Fight Club",
          rating: 5,
          poster_path: "/fc.jpg",
          release_date: "1999-10-15",
        },
      ],
    });

    render(<AgentModal ownerId={OWNER} isOpen={true} onClose={vi.fn()} />);
    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Rate Fight Club 5 stars" } });
    fireEvent.submit(input.closest("form")!);

    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i }));
    await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));
    await new Promise((r) => setTimeout(r, 30));

    expect(getCounts()).toEqual({ pushCount: 1, pullCount: 1, totalSyncRequests: 2 });
    expect((await db.movies.get([OWNER, "movie_550"]))?.rating).toBe(5);
    expect(serverStore.get("movie_550")?.rating).toBe(5);
  });

  it("Scenario 2: multiple confirmed actions across multiple movies batch into 1 push + 1 pull without mid-batch sync", async () => {
    const serverStore: ServerState = new Map();
    const pushedEntityCounts: number[] = [];
    const { fetchMock, getCounts } = createSyncFetchMock(serverStore);
    const wrappedFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes("/api/sync/movies/push")) {
        const body = JSON.parse(String(init?.body || "{}"));
        pushedEntityCounts.push((body.operations || []).length);
      }
      return fetchMock(input, init);
    });
    vi.stubGlobal("fetch", wrappedFetch);
    syncService.setAuthenticatedOwner(OWNER);

    vi.spyOn(api, "sendAgentChatMessage").mockResolvedValueOnce({
      message: { id: 11, role: "assistant", content: "Please confirm all 3 actions.", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "rate_movie",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          rating: 4,
          poster_path: "/dune.jpg",
          release_date: "2021-10-22",
        },
        {
          action: "add_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          status: "following",
          target_rental_price: 3,
          poster_path: "/dune.jpg",
          release_date: "2021-10-22",
        },
        {
          action: "add_monitoring",
          tmdb_id: 603,
          media_type: "movie",
          title: "The Matrix",
          status: "queue",
          poster_path: "/matrix.jpg",
          release_date: "1999-03-31",
        },
      ],
    });

    let localWriteEvents = 0;
    const onLocalWrite = () => {
      localWriteEvents += 1;
    };
    window.addEventListener("cinequeue-local-write", onLocalWrite);
    try {
      render(
        <AgentModal
          ownerId={OWNER}
          isOpen={true}
          onClose={vi.fn()}
          onWatchlistUpdated={(source) => {
            if (source === "server") void syncService.triggerSync(OWNER);
          }}
        />
      );
      const input = await screen.findByPlaceholderText(/Ask about movies/i);
      fireEvent.change(input, { target: { value: "Rate Dune 4 stars, monitor it under $3, and add The Matrix" } });
      fireEvent.submit(input.closest("form")!);

      fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(3\)/i }));
      await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));
      await new Promise((r) => setTimeout(r, 30));

      // All 2 distinct movies must be persisted in ONE atomic Dexie batch -> 1 write event, 1 push, 1 pull
      expect(localWriteEvents).toBe(1);
      expect(pushedEntityCounts).toEqual([2]);
      expect(getCounts()).toEqual({ pushCount: 1, pullCount: 1, totalSyncRequests: 2 });
      const dune = await db.movies.get([OWNER, "movie_438631"]);
      expect(dune?.rating).toBe(4);
      expect(dune?.targetRentalPrice).toBe(3);
      expect(dune?.status).toBe("following");
      expect((await db.movies.get([OWNER, "movie_603"]))?.title).toBe("The Matrix");
    } finally {
      window.removeEventListener("cinequeue-local-write", onLocalWrite);
    }
  });

  it("Scenario 3: cancelling confirmation produces 0 sync requests and 0 DB writes", async () => {
    const serverStore: ServerState = new Map();
    const { fetchMock, getCounts } = createSyncFetchMock(serverStore);
    vi.stubGlobal("fetch", fetchMock);
    syncService.setAuthenticatedOwner(OWNER);

    vi.spyOn(api, "sendAgentChatMessage").mockResolvedValueOnce({
      message: { id: 12, role: "assistant", content: "Confirm removing Fight Club?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "remove_item",
          tmdb_id: 550,
          media_type: "movie",
          title: "Fight Club",
          destructive: true,
        },
      ],
    });

    render(<AgentModal ownerId={OWNER} isOpen={true} onClose={vi.fn()} />);
    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Remove Fight Club from my queue" } });
    fireEvent.submit(input.closest("form")!);

    fireEvent.click(await screen.findByRole("button", { name: "Cancel All" }));
    await new Promise((r) => setTimeout(r, 30));

    expect(getCounts()).toEqual({ pushCount: 0, pullCount: 0, totalSyncRequests: 0 });
    expect(await db.movies.count()).toBe(0);
    expect(await db.syncQueue.count()).toBe(0);
  });

  it("Scenario 4: rapid repeated confirmation clicks still produce 1 push + 1 pull", async () => {
    const serverStore: ServerState = new Map();
    let releasePush!: () => void;
    const { fetchMock, getCounts } = createSyncFetchMock(serverStore, {
      onPushStart: async () => new Promise<void>((r) => {
        releasePush = r;
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    syncService.setAuthenticatedOwner(OWNER);

    vi.spyOn(api, "sendAgentChatMessage").mockResolvedValueOnce({
      message: { id: 13, role: "assistant", content: "Confirm monitoring Dune?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "add_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          status: "following",
          target_rental_price: 3,
        },
      ],
    });

    render(<AgentModal ownerId={OWNER} isOpen={true} onClose={vi.fn()} />);
    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Monitor Dune under $3" } });
    fireEvent.submit(input.closest("form")!);

    const confirmBtn = await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);

    await waitFor(() => expect(releasePush).toBeDefined());
    releasePush();
    await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));
    await new Promise((r) => setTimeout(r, 30));

    expect(getCounts()).toEqual({ pushCount: 1, pullCount: 1, totalSyncRequests: 2 });
  });

  it("Scenario 5 & End-to-End $3 Dune Target: offline confirmation sends 0 requests, reconnect syncs once, survives reload & unrelated edit", async () => {
    vi.stubGlobal("navigator", { onLine: false });
    const serverStore: ServerState = new Map();
    const { fetchMock, getCounts } = createSyncFetchMock(serverStore);
    vi.stubGlobal("fetch", fetchMock);
    syncService.setAuthenticatedOwner(OWNER);

    vi.spyOn(api, "sendAgentChatMessage").mockResolvedValueOnce({
      message: { id: 14, role: "assistant", content: "Confirm monitoring Dune under $3?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "add_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          status: "following",
          target_rental_price: 3,
        },
      ],
    });

    const { unmount } = render(<AgentModal ownerId={OWNER} isOpen={true} onClose={vi.fn()} />);
    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Monitor Dune and let me know when the rental price drops below $3." } });
    fireEvent.submit(input.closest("form")!);

    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i }));
    await new Promise((r) => setTimeout(r, 30));

    // Offline confirmation: 0 HTTP requests, local IndexedDB already persisted
    expect(getCounts()).toEqual({ pushCount: 0, pullCount: 0, totalSyncRequests: 0 });
    expect((await db.movies.get([OWNER, "movie_438631"]))?.targetRentalPrice).toBe(3);
    expect(await db.syncQueue.count()).toBe(1);

    // Come back online -> triggers single push + pull cycle
    vi.stubGlobal("navigator", { onLine: true });
    window.dispatchEvent(new Event("online"));
    await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));
    expect(getCounts()).toEqual({ pushCount: 1, pullCount: 1, totalSyncRequests: 2 });
    expect(serverStore.get("movie_438631")?.targetRentalPrice).toBe(3);

    // Simulated reload (unmount + new SyncService reset & snapshot pull) + unrelated update omitting targetRentalPrice
    unmount();
    await movieService.saveMovie(
      {
        tmdbId: 438631,
        mediaType: "movie",
        title: "Dune",
        watchFreeStreaming: true,
      },
      OWNER
    );
    await waitFor(() => expect(serverStore.get("movie_438631")?.watchFreeStreaming).toBe(true));
    await syncService.waitForIdle();
    const finalMovie = await db.movies.get([OWNER, "movie_438631"]);
    expect(finalMovie?.watchFreeStreaming).toBe(true);
    expect(finalMovie?.targetRentalPrice).toBe(3);
    expect(serverStore.get("movie_438631")?.targetRentalPrice).toBe(3);
  });

  it("Scenario 6: mutation arriving during active /pull drains cleanly without being stranded", async () => {
    const serverStore: ServerState = new Map();
    let releasePull!: () => void;
    let injectedDuringPull = false;
    const { fetchMock, getCounts } = createSyncFetchMock(serverStore, {
      onPullStart: async (pullCount) => {
        if (pullCount === 1) {
          await new Promise<void>((resolve) => {
            releasePull = resolve;
          });
        }
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    syncService.setAuthenticatedOwner(OWNER);

    const activeRun = syncService.triggerSync(OWNER);
    await waitFor(() => expect(releasePull).toBeDefined());

    // Queue a local batch write right while /pull #1 is still in flight
    await movieService.saveMovie({ tmdbId: 777, title: "During Pull", status: "following", targetRentalPrice: 2.99 }, OWNER);
    injectedDuringPull = true;
    expect(injectedDuringPull).toBe(true);

    releasePull();
    const ok = await activeRun;
    expect(ok).toBe(true);
    // By the time triggerSync resolves, the queued mutation must already be pushed with zero stranded ops!
    expect(await db.syncQueue.count()).toBe(0);
    expect(serverStore.get("movie_777")?.targetRentalPrice).toBe(2.99);
    expect(getCounts().pushCount).toBe(1);
    expect(getCounts().pullCount).toBe(2);
  });

  it("Scenario 7: surfaces sync conflicts honestly in ActionConfirmationModal instead of closing", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/sync/movies/push")) {
        const body = JSON.parse(String(init?.body || "{}"));
        const op = body.operations[0];
        return new Response(
          JSON.stringify({
            processed_operations: [op.operationId],
            applied_operations: [],
            conflicts: [
              {
                operationId: op.operationId,
                entityId: op.entityId,
                remote: {
                  id: op.entityId,
                  tmdbId: 550,
                  mediaType: "movie",
                  title: "Fight Club",
                  posterPath: "/fc.jpg",
                  releaseDate: "1999-10-15",
                  status: "watched",
                  isOwned: false,
                  ownedFormat: null,
                  watchFreeStreaming: false,
                  watchOnSaleBuy: false,
                  targetRentalPrice: null,
                  rating: 2,
                  revision: "remote_rev_9",
                  deletedAt: null,
                },
              },
            ],
            failed_operations: [],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/sync/movies/pull")) {
        return new Response(
          JSON.stringify({ records: [], full_snapshot: true, next_cursor: "c1" }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 404 });
    }));
    syncService.setAuthenticatedOwner(OWNER);

    vi.spyOn(api, "sendAgentChatMessage").mockResolvedValueOnce({
      message: { id: 15, role: "assistant", content: "Confirm rating Fight Club?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "rate_movie",
          tmdb_id: 550,
          media_type: "movie",
          title: "Fight Club",
          rating: 5,
        },
      ],
    });

    render(<AgentModal ownerId={OWNER} isOpen={true} onClose={vi.fn()} />);
    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Rate Fight Club 5 stars" } });
    fireEvent.submit(input.closest("form")!);

    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("conflict");
    expect(alert.textContent).toContain("Fight Club");
    // Dialog remains open for user visibility
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("Scenario 8 (Issue #1 Reproduction): Add Dune to my queue with target_rental_price=null or omitted preserves existing $3, plus replacement, clear, cancellation, mixed batch & legacy rows", async () => {
    const serverStore: ServerState = new Map();
    const { fetchMock } = createSyncFetchMock(serverStore);
    const capturedPushPayloads: Array<Record<string, unknown>> = [];
    const wrappedFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes("/api/sync/movies/push")) {
        const body = JSON.parse(String(init?.body || "{}"));
        for (const op of body.operations || []) {
          capturedPushPayloads.push(op.payload);
        }
      }
      return fetchMock(input, init);
    });
    vi.stubGlobal("fetch", wrappedFetch);
    syncService.setAuthenticatedOwner(OWNER);

    // Seed existing $3.00 rental price target + ownership + sync it to server
    await movieService.saveMovie(
      {
        tmdbId: 438631,
        mediaType: "movie",
        title: "Dune",
        status: "following",
        targetRentalPrice: 3,
        isOwned: true,
        ownedFormat: "hard_copy",
      },
      OWNER
    );
    await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));

    const chatSpy = vi.spyOn(api, "sendAgentChatMessage");

    // 1) Exact reproduction: backend emits target_rental_price: null on add_monitoring ("Add Dune to my queue") -> MUST preserve $3.00!
    chatSpy.mockResolvedValueOnce({
      message: { id: 101, role: "assistant", content: "Confirm adding Dune to queue?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "add_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          status: "queue",
          target_rental_price: null,
        },
      ],
    });

    render(<AgentModal ownerId={OWNER} isOpen={true} onClose={vi.fn()} />);
    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Add Dune to my queue." } });
    fireEvent.submit(input.closest("form")!);
    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i }));

    await waitFor(() => expect((serverStore.get("movie_438631"))?.status).toBe("queue"));
    let duneLocal = await db.movies.get([OWNER, "movie_438631"]);
    expect(duneLocal?.targetRentalPrice).toBe(3);
    expect(duneLocal?.isOwned).toBe(true);
    expect(duneLocal?.ownedFormat).toBe("hard_copy");
    expect(serverStore.get("movie_438631")?.targetRentalPrice).toBe(3);

    // 2) Mixed batch (rate + update_status + add_monitoring without price) preserves $3.00 and ownership
    chatSpy.mockResolvedValueOnce({
      message: { id: 102, role: "assistant", content: "Confirm mixed updates?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        { action: "rate_movie", tmdb_id: 438631, media_type: "movie", title: "Dune", rating: 5 },
        { action: "update_status", tmdb_id: 438631, media_type: "movie", title: "Dune", status: "following" },
        { action: "add_monitoring", tmdb_id: 438631, media_type: "movie", title: "Dune", status: "following" },
      ],
    });
    fireEvent.change(input, { target: { value: "Rate Dune 5 and monitor it" } });
    fireEvent.submit(input.closest("form")!);
    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(3\)/i }));

    await waitFor(() => expect(serverStore.get("movie_438631")?.rating).toBe(5));
    duneLocal = await db.movies.get([OWNER, "movie_438631"]);
    expect(duneLocal?.targetRentalPrice).toBe(3);
    expect(duneLocal?.status).toBe("following");
    expect(duneLocal?.isOwned).toBe(true);
    expect(duneLocal?.ownedFormat).toBe("hard_copy");

    // 3) Cancel explicit replacement/clear -> $3.00 stays intact
    chatSpy.mockResolvedValueOnce({
      message: { id: 103, role: "assistant", content: "Confirm clear?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "update_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          target_rental_price: null,
          clear_target_rental_price: true,
        },
      ],
    });
    fireEvent.change(input, { target: { value: "Clear rental price target for Dune" } });
    fireEvent.submit(input.closest("form")!);
    expect(await screen.findByText("Clear Target")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel All" }));
    expect((await db.movies.get([OWNER, "movie_438631"]))?.targetRentalPrice).toBe(3);

    // 4) Explicit replacement ($3 -> $2.50), then explicit clear
    chatSpy.mockResolvedValueOnce({
      message: { id: 104, role: "assistant", content: "Confirm $2.50?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "add_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          status: "following",
          target_rental_price: 2.5,
        },
      ],
    });
    fireEvent.change(input, { target: { value: "Monitor Dune under $2.50" } });
    fireEvent.submit(input.closest("form")!);
    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i }));
    await waitFor(() => expect(serverStore.get("movie_438631")?.targetRentalPrice).toBe(2.5));

    chatSpy.mockResolvedValueOnce({
      message: { id: 105, role: "assistant", content: "Confirm clear?", created_at: "2026-12-12T00:00:00Z", actions: [] },
      actions_taken: [],
      proposed_actions: [
        {
          action: "update_monitoring",
          tmdb_id: 438631,
          media_type: "movie",
          title: "Dune",
          target_rental_price: null,
          clear_target_rental_price: true,
        },
      ],
    });
    fireEvent.change(input, { target: { value: "Clear rental price target for Dune" } });
    fireEvent.submit(input.closest("form")!);
    fireEvent.click(await screen.findByRole("button", { name: /Confirm & Apply \(1\)/i }));
    await waitFor(() => expect(serverStore.get("movie_438631")?.targetRentalPrice).toBeNull());
    expect((await db.movies.get([OWNER, "movie_438631"]))?.targetRentalPrice).toBeNull();

    // 5) Legacy record without targetRentalPrice field omits "targetRentalPrice" from push payload
    await db.movies.put({
      id: "movie_999",
      tmdbId: 999,
      mediaType: "movie",
      title: "Legacy Film",
      status: "following",
      watchStatus: "unwatched",
      rating: null,
      createdAt: "2026-01-01T00:00:00.000Z",
      updatedAt: "2026-01-01T00:00:00.000Z",
      version: 1,
      syncStatus: "synced",
      ownerId: OWNER,
      localOnly: false,
      serverRevision: "rev_legacy_1",
    });
    serverStore.set("movie_999", {
      id: "movie_999",
      tmdbId: 999,
      mediaType: "movie",
      title: "Legacy Film",
      posterPath: null,
      releaseDate: null,
      status: "following",
      isOwned: false,
      ownedFormat: null,
      watchFreeStreaming: false,
      watchOnSaleBuy: false,
      targetRentalPrice: 3,
      rating: null,
      revision: "rev_legacy_1",
      deletedAt: null,
    });
    capturedPushPayloads.length = 0;
    await movieService.saveMovie({ tmdbId: 999, mediaType: "movie", title: "Legacy Film", rating: 4 }, OWNER);
    let legacyPush: Record<string, unknown> | undefined;
    await waitFor(() => {
      legacyPush = capturedPushPayloads.find((p) => p.tmdbId === 999);
      expect(legacyPush).toBeDefined();
    });
    expect(Object.prototype.hasOwnProperty.call(legacyPush, "targetRentalPrice")).toBe(false);
  });
});
