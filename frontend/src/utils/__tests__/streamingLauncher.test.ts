import { describe, expect, it, vi, afterEach } from "vitest";
import {
  buildAndroidIntentUrl,
  isAndroidDevice,
  launchStreamUrl,
  resolveGamePlayTarget,
  resolveMediaPlayTarget,
} from "../streamingLauncher";
import type { MediaItem, SportsGame } from "../../types";

function makeGame(overrides: Partial<SportsGame> = {}): SportsGame {
  return {
    id: "game_1",
    league: "NBA",
    title: "Boston Celtics at Los Angeles Lakers",
    short_title: "BOS @ LAL",
    start_time: "2026-12-08T20:00:00Z",
    status: "live",
    status_detail: "Q3 5:12",
    is_live: true,
    is_completed: false,
    away_team: { id: "nba_bos", league: "NBA", abbr: "BOS", name: "Boston Celtics", short_name: "Celtics", logo: "" },
    home_team: { id: "nba_lal", league: "NBA", abbr: "LAL", name: "Los Angeles Lakers", short_name: "Lakers", logo: "" },
    broadcasts: ["NBC", "Peacock"],
    streaming_service_ids: ["peacock", "youtube_tv"],
    streaming_services: [
      { id: "peacock", name: "Peacock", short_name: "Peacock", color: "#000", badge_bg: "#1e293b", description: "" },
      { id: "youtube_tv", name: "YouTube TV / Live TV", short_name: "YouTube TV", color: "#f00", badge_bg: "#991b1b", description: "" },
    ],
    ...overrides,
  };
}

describe("streamingLauncher", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("resolves a playable game when user owns a matching streaming service", () => {
    const target = resolveGamePlayTarget(makeGame(), new Set(["peacock"]));
    expect(target.playable).toBe(true);
    expect(target.url).toBe("https://www.peacocktv.com/");
    expect(target.serviceName).toBe("Peacock");
    expect(target.label).toBe("▶ Play on Peacock");
  });

  it("marks a game unavailable when user has no matching streaming service", () => {
    const target = resolveGamePlayTarget(makeGame(), new Set(["netflix"]));
    expect(target.playable).toBe(false);
    expect(target.url).toBeNull();
  });

  it("resolves a Netflix show with a search URL in a new browser", () => {
    const show: MediaItem = {
      id: 66732,
      media_type: "tv",
      title: "Stranger Things",
      watch_providers: {
        link: "https://www.themoviedb.org/tv/66732/watch",
        categories: {
          streaming: [{ name: "Netflix" }],
        },
      },
    };

    const target = resolveMediaPlayTarget(show, new Set(["netflix"]));
    expect(target.playable).toBe(true);
    expect(target.serviceName).toBe("Netflix");
    expect(target.url).toBe("https://www.netflix.com/search?q=Stranger%20Things");
  });

  it("prefers the user's configured streaming service when multiple providers exist", () => {
    const movie: MediaItem = {
      id: 100,
      media_type: "movie",
      title: "Example Movie",
      watch_providers: {
        categories: {
          streaming: [{ name: "Hulu" }, { name: "Max" }],
        },
      },
    };

    const target = resolveMediaPlayTarget(movie, new Set(["max"]));
    expect(target.playable).toBe(true);
    expect(target.serviceName).toBe("Max");
    expect(target.url).toBe("https://play.max.com/search?q=Example%20Movie");
  });

  it("marks a show/movie unavailable when no streaming or free providers exist", () => {
    const movie: MediaItem = {
      id: 101,
      media_type: "movie",
      title: "Rent Only Movie",
      watch_providers: {
        categories: {
          rent: [{ name: "Apple TV" }],
          buy: [{ name: "Amazon Video" }],
        },
      },
    };

    const target = resolveMediaPlayTarget(movie);
    expect(target.playable).toBe(false);
    expect(target.url).toBeNull();
  });

  it("opens safe http/https URLs in a new browser tab with noopener,noreferrer", () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    expect(launchStreamUrl("https://www.netflix.com/search?q=Dune")).toBe(true);
    expect(openSpy).toHaveBeenCalledWith(
      "https://www.netflix.com/search?q=Dune",
      "_blank",
      "noopener,noreferrer"
    );

    expect(launchStreamUrl("javascript:alert(1)")).toBe(false);
    expect(openSpy).toHaveBeenCalledTimes(1);
  });

  it("builds Android intent URLs with browser fallback when androidPackage is provided", () => {
    expect(isAndroidDevice("Mozilla/5.0 (Linux; Android 14; Pixel 8)")).toBe(true);
    expect(isAndroidDevice("Mozilla/5.0 (Windows NT 10.0; Win64; x64)")).toBe(false);

    const intent = buildAndroidIntentUrl(
      "https://www.netflix.com/search?q=Inception",
      "com.netflix.mediaclient"
    );
    expect(intent).toBe(
      "intent://www.netflix.com/search?q=Inception#Intent;scheme=https;package=com.netflix.mediaclient;S.browser_fallback_url=https%3A%2F%2Fwww.netflix.com%2Fsearch%3Fq%3DInception;end"
    );

    // Strips # fragments and encodes semicolons to prevent Android Intent parameter injection
    const injected = buildAndroidIntentUrl(
      "https://www.netflix.com/search?q=a;b#Intent;component=evil",
      "com.netflix.mediaclient"
    );
    expect(injected).not.toContain("component=evil");
    expect(injected.startsWith("intent://www.netflix.com/search?q=a%3Bb#Intent;")).toBe(true);
  });

  it("rejects invalid androidPackage values and falls back to window.open", () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    vi.stubGlobal("navigator", { userAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 8)" });

    expect(
      launchStreamUrl("https://www.netflix.com/search?q=Dune", "com.evil;end#Intent")
    ).toBe(true);
    expect(openSpy).toHaveBeenCalledWith(
      "https://www.netflix.com/search?q=Dune",
      "_blank",
      "noopener,noreferrer"
    );
    vi.unstubAllGlobals();
  });

  it("ignores spoofed Android user agents on Windows or macOS platforms", () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    const androidUa = "Mozilla/5.0 (Linux; Android 14; Pixel 8)";

    expect(isAndroidDevice(androidUa, "Win32")).toBe(false);
    expect(isAndroidDevice(androidUa, "MacIntel")).toBe(false);
    expect(isAndroidDevice(androidUa, "Windows")).toBe(false);
    expect(isAndroidDevice(androidUa, "Linux armv8l")).toBe(true);
    expect(isAndroidDevice(androidUa, "Android")).toBe(true);

    vi.stubGlobal("navigator", {
      userAgent: androidUa,
      platform: "Win32",
    });

    expect(launchStreamUrl("https://www.netflix.com/search?q=Dune", "com.netflix.mediaclient")).toBe(true);
    expect(openSpy).toHaveBeenCalledWith(
      "https://www.netflix.com/search?q=Dune",
      "_blank",
      "noopener,noreferrer"
    );
    vi.unstubAllGlobals();
  });
});
