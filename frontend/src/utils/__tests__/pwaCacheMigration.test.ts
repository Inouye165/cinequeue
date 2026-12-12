import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  clearLegacyTmdbImageCache,
  registerServiceWorkerAutoReload,
  requestServiceWorkerUpdate,
} from "../pwaCacheMigration";

describe("pwaCacheMigration", () => {
  const originalCaches = window.caches;
  const originalServiceWorker = navigator.serviceWorker;

  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  afterEach(() => {
    Object.defineProperty(window, "caches", {
      writable: true,
      configurable: true,
      value: originalCaches,
    });
    Object.defineProperty(navigator, "serviceWorker", {
      writable: true,
      configurable: true,
      value: originalServiceWorker,
    });
  });

  describe("clearLegacyTmdbImageCache", () => {
    it("deletes tmdb-images and tmdb-images-* caches while preserving unrelated caches", async () => {
      const deletedCaches: string[] = [];
      const mockCaches = {
        keys: vi.fn().mockResolvedValue([
          "tmdb-images",
          "tmdb-images-v1",
          "workbox-precache-v2",
          "user-watchlist-cache",
        ]),
        delete: vi.fn().mockImplementation(async (key: string) => {
          deletedCaches.push(key);
          return true;
        }),
      };

      Object.defineProperty(window, "caches", {
        writable: true,
        configurable: true,
        value: mockCaches,
      });

      await clearLegacyTmdbImageCache();

      expect(mockCaches.keys).toHaveBeenCalledOnce();
      expect(mockCaches.delete).toHaveBeenCalledWith("tmdb-images");
      expect(mockCaches.delete).toHaveBeenCalledWith("tmdb-images-v1");
      expect(mockCaches.delete).not.toHaveBeenCalledWith("workbox-precache-v2");
      expect(mockCaches.delete).not.toHaveBeenCalledWith("user-watchlist-cache");
      expect(deletedCaches).toEqual(["tmdb-images", "tmdb-images-v1"]);
    });

    it("handles missing Cache Storage support harmlessly", async () => {
      Object.defineProperty(window, "caches", {
        writable: true,
        configurable: true,
        value: undefined,
      });

      await expect(clearLegacyTmdbImageCache()).resolves.not.toThrow();
    });

    it("handles Cache Storage errors safely without preventing startup", async () => {
      const consoleWarnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
      const mockCaches = {
        keys: vi.fn().mockRejectedValue(new Error("Cache Storage access denied")),
        delete: vi.fn(),
      };

      Object.defineProperty(window, "caches", {
        writable: true,
        configurable: true,
        value: mockCaches,
      });

      await expect(clearLegacyTmdbImageCache()).resolves.not.toThrow();
      expect(consoleWarnSpy).toHaveBeenCalled();
    });

    it("handles individual cache delete failures gracefully", async () => {
      const consoleWarnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
      const mockCaches = {
        keys: vi.fn().mockResolvedValue(["tmdb-images", "tmdb-images-old"]),
        delete: vi.fn().mockRejectedValue(new Error("Failed to delete entry")),
      };

      Object.defineProperty(window, "caches", {
        writable: true,
        configurable: true,
        value: mockCaches,
      });

      await expect(clearLegacyTmdbImageCache()).resolves.not.toThrow();
      expect(mockCaches.delete).toHaveBeenCalledTimes(2);
      expect(consoleWarnSpy).toHaveBeenCalled();
    });
  });

  describe("requestServiceWorkerUpdate", () => {
    it("calls update on all active service worker registrations", async () => {
      const updateMock1 = vi.fn().mockResolvedValue(undefined);
      const updateMock2 = vi.fn().mockResolvedValue(undefined);

      const mockServiceWorker = {
        getRegistrations: vi.fn().mockResolvedValue([
          { update: updateMock1 },
          { update: updateMock2 },
        ]),
      };

      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: mockServiceWorker,
      });

      await requestServiceWorkerUpdate();

      expect(mockServiceWorker.getRegistrations).toHaveBeenCalledOnce();
      expect(updateMock1).toHaveBeenCalledOnce();
      expect(updateMock2).toHaveBeenCalledOnce();
    });

    it("handles missing serviceWorker support harmlessly", async () => {
      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: undefined,
      });

      await expect(requestServiceWorkerUpdate()).resolves.not.toThrow();
    });

    it("handles service worker update errors safely", async () => {
      const consoleWarnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
      const mockServiceWorker = {
        getRegistrations: vi.fn().mockRejectedValue(new Error("SW registration failed")),
      };

      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: mockServiceWorker,
      });

      await expect(requestServiceWorkerUpdate()).resolves.not.toThrow();
      expect(consoleWarnSpy).toHaveBeenCalled();
    });

    it("handles individual registration update failures safely", async () => {
      const consoleWarnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
      const updateFailing = vi.fn().mockRejectedValue(new Error("Update failed"));
      const updateSucceeding = vi.fn().mockResolvedValue(undefined);

      const mockServiceWorker = {
        getRegistrations: vi.fn().mockResolvedValue([
          { update: updateFailing },
          { update: updateSucceeding },
        ]),
      };

      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: mockServiceWorker,
      });

      await requestServiceWorkerUpdate();

      expect(updateFailing).toHaveBeenCalledOnce();
      expect(updateSucceeding).toHaveBeenCalledOnce();
      expect(consoleWarnSpy).toHaveBeenCalled();
    });
  });

  describe("registerServiceWorkerAutoReload", () => {
    it("reloads once on controllerchange when an active SW controller was replaced", () => {
      const listeners = new Map<string, EventListener>();
      const mockSw = {
        controller: {} as ServiceWorker,
        addEventListener: vi.fn((type: string, fn: EventListener) => {
          listeners.set(type, fn);
        }),
        removeEventListener: vi.fn((type: string) => {
          listeners.delete(type);
        }),
      };
      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: mockSw,
      });

      const reloadFn = vi.fn();
      const cleanup = registerServiceWorkerAutoReload(reloadFn);

      listeners.get("controllerchange")?.(new Event("controllerchange"));
      expect(reloadFn).toHaveBeenCalledTimes(1);

      // Cooldown blocks immediate second reload within 15s
      listeners.get("controllerchange")?.(new Event("controllerchange"));
      expect(reloadFn).toHaveBeenCalledTimes(1);

      cleanup();
      expect(mockSw.removeEventListener).toHaveBeenCalledWith("controllerchange", expect.any(Function));
    });

    it("does not reload on first-time service worker installation (controller === null)", () => {
      const listeners = new Map<string, EventListener>();
      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: {
          controller: null,
          addEventListener: vi.fn((type: string, fn: EventListener) => {
            listeners.set(type, fn);
          }),
          removeEventListener: vi.fn(),
        },
      });

      const reloadFn = vi.fn();
      const cleanup = registerServiceWorkerAutoReload(reloadFn);

      listeners.get("controllerchange")?.(new Event("controllerchange"));
      expect(reloadFn).not.toHaveBeenCalled();

      cleanup();
    });

    it("updates service worker and reloads once on stale /assets/ stylesheet error, ignoring unrelated elements", async () => {
      const updateSpy = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "serviceWorker", {
        writable: true,
        configurable: true,
        value: {
          controller: null,
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          getRegistrations: vi.fn().mockResolvedValue([{ update: updateSpy }]),
        },
      });

      const reloadFn = vi.fn();
      const cleanup = registerServiceWorkerAutoReload(reloadFn);

      // External image error must NOT reload
      const img = document.createElement("img");
      img.src = "https://image.tmdb.org/t/p/w500/poster.jpg";
      document.body.appendChild(img);
      img.dispatchEvent(new Event("error", { bubbles: false }));
      expect(reloadFn).not.toHaveBeenCalled();

      // Same-origin /assets/*.css link error MUST request SW update and reload once
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = `${window.location.origin}/assets/index-OLDHASH.css`;
      document.head.appendChild(link);
      link.dispatchEvent(new Event("error", { bubbles: false }));

      expect(reloadFn).toHaveBeenCalledTimes(1);
      await Promise.resolve();
      expect(updateSpy).toHaveBeenCalledOnce();

      img.remove();
      link.remove();
      cleanup();
    });
  });
});
