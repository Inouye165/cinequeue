import "fake-indexeddb/auto";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { db, type SyncRecord } from "../../db/cinequeueDb";
import { movieService } from "../../services/movieService";
import { syncService } from "../../services/syncService";
import { CinequeueDashboard } from "../../pages/CinequeueDashboard";

const OWNER = "dashboard_sync_user_1";

const mockAuthValue = {
  user: { uid: OWNER, email: "user@example.com", display_name: "Test User" },
  firebaseUser: { uid: OWNER, email: "user@example.com", display_name: "Test User" },
  localOwnerId: OWNER,
  authInitialized: true,
  sessionReady: true,
  error: null,
  isAdmin: false,
  logout: vi.fn(),
  useDeviceWorkspace: vi.fn(),
};

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => mockAuthValue,
  useOptionalAuth: () => mockAuthValue,
}));

describe("CinequeueDashboard -> AgentModal -> SyncService End-to-End Integration", () => {
  beforeEach(async () => {
    Element.prototype.scrollIntoView = vi.fn();
    localStorage.clear();
    sessionStorage.clear();
    await movieService.clearLocalData();
    vi.stubGlobal("navigator", { onLine: true });
    vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }) as unknown as MediaQueryList);
  });

  afterEach(() => {
    cleanup();
    syncService.setAuthenticatedOwner(null);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("produces 1 push + 1 pull for confirmed AI action and for non-AI dashboard edit without redundant reloads", async () => {
    const serverStore = new Map<string, SyncRecord>();
    let pushCount = 0;
    let pullCount = 0;
    let rev = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/sync/movies/push")) {
        pushCount += 1;
        const body = JSON.parse(String(init?.body || "{}"));
        const applied: Array<{ operationId: string; revision: string }> = [];
        for (const op of body.operations || []) {
          rev += 1;
          const revision = `rev_${rev}`;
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
        return new Response(
          JSON.stringify({
            records: Array.from(serverStore.values()),
            full_snapshot: true,
            next_cursor: `cursor_${pullCount}`,
          }),
          { status: 200 }
        );
      }

      if (url.includes("/api/agent/briefing")) {
        return new Response(JSON.stringify({ enabled: true, briefing: null, updates_count: 0, updates: [] }), { status: 200 });
      }
      if (url.includes("/api/agent/settings")) {
        return new Response(
          JSON.stringify({
            personality_preset: "cinephile",
            custom_prompt: "",
            location: "",
            notify_on_login: true,
            auto_add_mentioned: true,
            track_price_drops: true,
            auto_speak_briefing: false,
            ai_calls_enabled: false,
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/agent/chat") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            message: {
              id: 700,
              role: "assistant",
              content: "Please confirm monitoring Dune under $3.00.",
              created_at: "2026-12-12T00:00:00Z",
              actions: [],
            },
            actions_taken: [],
            proposed_actions: [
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
            ],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/agent/chat")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/api/sports/catalog")) {
        return new Response(JSON.stringify({ leagues: {}, streaming_services: [] }), { status: 200 });
      }
      if (url.includes("/api/sports/preferences")) {
        return new Response(JSON.stringify({ tracked_teams: [], streaming_services: [] }), { status: 200 });
      }
      if (url.includes("/api/movies/trending")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    vi.stubGlobal("fetch", fetchMock);
    syncService.setAuthenticatedOwner(OWNER);

    render(<CinequeueDashboard onSignIn={vi.fn()} />);

    // Wait for initial mount pull to settle, then reset sync request counters
    await waitFor(() => expect(pullCount).toBeGreaterThanOrEqual(1));
    await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));
    pushCount = 0;
    pullCount = 0;

    // Open Account Menu -> Chat with AI Agent
    fireEvent.click(screen.getByRole("button", { name: /Open Account menu for Test User/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Chat with AI Agent/i }));

    const input = await screen.findByPlaceholderText(/Ask about movies/i);
    fireEvent.change(input, { target: { value: "Monitor Dune and let me know when the rental price drops below $3." } });
    fireEvent.submit(input.closest("form")!);

    expect(await screen.findByText(/Target \$3\.00/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Confirm & Apply \(1\)/i }));

    await waitFor(() => expect(pushCount).toBe(1));
    await waitFor(() => expect(pullCount).toBe(1));
    await waitFor(() => expect(syncService.getStatus().state).toBe("synced"));
    await new Promise((r) => setTimeout(r, 30));

    // Strictly 1 push + 1 pull from the dashboard + AgentModal flow!
    expect(pushCount).toBe(1);
    expect(pullCount).toBe(1);
    expect(serverStore.get("movie_438631")?.targetRentalPrice).toBe(3);

    // Close AgentModal and switch to "Monitoring" tab in the live dashboard to see Dune
    const closeBtns = screen.getAllByRole("button", { name: "×" });
    fireEvent.click(closeBtns[closeBtns.length - 1]);
    fireEvent.click(screen.getAllByRole("tab", { name: /Monitoring/i })[0]);
    await screen.findByRole("heading", { name: "Dune" });

    // Non-AI edit on the dashboard (Move to Queue) must also emit only 1 push + 1 pull
    pushCount = 0;
    pullCount = 0;
    fireEvent.click(screen.getByRole("button", { name: "Options for Dune" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Move to Queue/i }));
    await waitFor(() => expect(pushCount).toBe(1));
    await waitFor(() => expect(pullCount).toBe(1));
    await new Promise((r) => setTimeout(r, 30));

    expect(pushCount).toBe(1);
    expect(pullCount).toBe(1);
    expect((await db.movies.get([OWNER, "movie_438631"]))?.targetRentalPrice).toBe(3);
  });
});
