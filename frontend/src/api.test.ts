import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

describe("api cookie-first auth", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.cookie = "cinequeue_csrf=; Max-Age=0; path=/";
  });

  it("sends credentials=include without an Authorization header on regular API GET requests", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ tmdb_id: 1418, season_number: 1, episode_number: 3 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    await api.tvEpisodeDetail(1418, 1, 3, true);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/tv/1418/seasons/1/episodes/3?force_refresh=true");
    expect(init.credentials).toBe("include");
    const headers = (init.headers || {}) as Record<string, string>;
    expect(headers.Authorization).toBeUndefined();
    expect(headers.authorization).toBeUndefined();
  });

  it("attaches X-CSRF-Token on state-changing requests without an Authorization header", async () => {
    document.cookie = "cinequeue_csrf=test-csrf-token; path=/";
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    await api.removeFromWatchlist("movie", 550);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0];
    expect(init.credentials).toBe("include");
    const headers = (init.headers || {}) as Record<string, string>;
    expect(headers["X-CSRF-Token"]).toBe("test-csrf-token");
    expect(headers.Authorization).toBeUndefined();
  });

  it("still attaches explicit Authorization Bearer header for admin endpoints", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ username: "admin", is_admin: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    await api.adminMe("admin-id-token");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/admin/me");
    expect(init.credentials).toBe("include");
    const headers = (init.headers || {}) as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer admin-id-token");
  });

  it("calls /api/auth/session-status with credentials=include and no Authorization header", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ authenticated: false, user: null, reason: "unauthenticated" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await api.sessionStatus();

    expect(res.authenticated).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/auth/session-status");
    expect(init.credentials).toBe("include");
    const headers = (init.headers || {}) as Record<string, string>;
    expect(headers.Authorization).toBeUndefined();
    expect(headers.authorization).toBeUndefined();
  });

  it("does not dispatch cinequeue-unauthorized on 401 from /api/auth/session, but does for /api/watchlist", async () => {
    const onUnauthorized = vi.fn();
    window.addEventListener("cinequeue-unauthorized", onUnauthorized);
    try {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ detail: "Authentication time is too old" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          })
        )
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ detail: "Session cookie is missing" }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          })
        );
      vi.stubGlobal("fetch", fetchMock);

      await expect(api.createSession("tok", "csrf", true)).rejects.toThrow("Authentication time is too old");
      expect(onUnauthorized).not.toHaveBeenCalled();

      await expect(api.watchlist()).rejects.toThrow("Session cookie is missing");
      expect(onUnauthorized).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener("cinequeue-unauthorized", onUnauthorized);
    }
  });
});
