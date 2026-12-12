/**
 * PWA Cache Migration Utilities for CineQueue.
 *
 * Removes defective legacy TMDB image cache storage entries while strictly preserving
 * IndexedDB, localStorage, cookies, user authentication, watchlists, ratings, and sync data.
 */

/**
 * Clears legacy TMDB image cache storage entries ("tmdb-images" or starting with "tmdb-images-").
 * Safe to execute when Cache Storage API is unavailable and will never throw errors to prevent app startup.
 */
export async function clearLegacyTmdbImageCache(): Promise<void> {
  try {
    if (typeof window === "undefined" || !("caches" in window) || !window.caches) {
      return;
    }
    const keys = await window.caches.keys();
    for (const key of keys) {
      if (key === "tmdb-images" || key.startsWith("tmdb-images-")) {
        try {
          await window.caches.delete(key);
          console.log(`[PWA Migration] Successfully deleted legacy cache: ${key}`);
        } catch (err) {
          console.warn(`[PWA Migration] Failed to delete legacy cache '${key}':`, err);
        }
      }
    }
  } catch (err) {
    console.warn("[PWA Migration] Error inspecting or clearing legacy TMDB caches:", err);
  }
}

/**
 * Requests an update for existing service worker registrations safely.
 * Will log warnings on failure without throwing or blocking application execution.
 */
export async function requestServiceWorkerUpdate(): Promise<void> {
  try {
    if (
      typeof navigator === "undefined" ||
      !("serviceWorker" in navigator) ||
      !navigator.serviceWorker
    ) {
      return;
    }
    const registrations = await navigator.serviceWorker.getRegistrations();
    for (const reg of registrations) {
      try {
        await reg.update();
      } catch (err) {
        console.warn("[PWA Migration] Failed to update service worker registration:", err);
      }
    }
  } catch (err) {
    console.warn("[PWA Migration] Error requesting service worker updates:", err);
  }
}

const SW_RELOAD_COOLDOWN_KEY = "cinequeue_sw_reload_at";
const SW_RELOAD_COOLDOWN_MS = 15_000;

function isSameOriginAssetUrl(rawUrl: string): boolean {
  if (!rawUrl || typeof window === "undefined") return false;
  try {
    const parsed = new URL(rawUrl, window.location.origin);
    return parsed.origin === window.location.origin && parsed.pathname.startsWith("/assets/");
  } catch {
    return rawUrl.startsWith("/assets/");
  }
}

/**
 * Reloads once (rate-limited via sessionStorage) when an updated Service Worker takes control
 * or when a stale HTML shell references a hashed `/assets/*` JS/CSS bundle that no longer exists.
 */
export function registerServiceWorkerAutoReload(reloadFn?: () => void): () => void {
  if (typeof window === "undefined") return () => {};

  const doReload = reloadFn ?? (() => window.location.reload());
  let reloadTriggered = false;

  const triggerGuardedReload = () => {
    if (reloadTriggered) return;
    try {
      const lastStr = window.sessionStorage?.getItem(SW_RELOAD_COOLDOWN_KEY);
      const lastAt = lastStr ? Number(lastStr) : 0;
      if (Number.isFinite(lastAt) && Date.now() - lastAt < SW_RELOAD_COOLDOWN_MS) {
        return;
      }
      window.sessionStorage?.setItem(SW_RELOAD_COOLDOWN_KEY, String(Date.now()));
    } catch {
      // Proceed even if sessionStorage is unavailable in restricted contexts
    }
    reloadTriggered = true;
    doReload();
  };

  const sw = typeof navigator !== "undefined" ? navigator.serviceWorker : undefined;
  const hadController = Boolean(sw?.controller);
  const onControllerChange = () => {
    if (hadController) {
      triggerGuardedReload();
    }
  };
  if (sw && typeof sw.addEventListener === "function") {
    sw.addEventListener("controllerchange", onControllerChange);
  }

  const onResourceError = (event: Event) => {
    const target = event.target as (HTMLElement & { href?: string; src?: string; rel?: string }) | null;
    if (!target || typeof target.tagName !== "string") return;
    const tag = target.tagName.toUpperCase();
    const isStylesheet = tag === "LINK" && target.rel === "stylesheet" && isSameOriginAssetUrl(target.href || "");
    const isScript = tag === "SCRIPT" && isSameOriginAssetUrl(target.src || "");
    if (isStylesheet || isScript) {
      void requestServiceWorkerUpdate();
      triggerGuardedReload();
    }
  };

  const onVitePreloadError = (event: Event) => {
    event.preventDefault?.();
    void requestServiceWorkerUpdate();
    triggerGuardedReload();
  };

  window.addEventListener("error", onResourceError, true);
  window.addEventListener("vite:preloadError", onVitePreloadError);

  return () => {
    if (sw && typeof sw.removeEventListener === "function") {
      sw.removeEventListener("controllerchange", onControllerChange);
    }
    window.removeEventListener("error", onResourceError, true);
    window.removeEventListener("vite:preloadError", onVitePreloadError);
  };
}
