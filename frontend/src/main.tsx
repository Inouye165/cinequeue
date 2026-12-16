import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/400-italic.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/dm-sans/700.css";
import "@fontsource/instrument-serif/400.css";
import "@fontsource/instrument-serif/400-italic.css";
import App from "./App";
import "./index.css";
import {
  clearLegacyTmdbImageCache,
  registerServiceWorkerAutoReload,
  requestServiceWorkerUpdate,
} from "./utils/pwaCacheMigration";

registerServiceWorkerAutoReload();

// Render the local-first app shell immediately without waiting on async cache or SW tasks
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

// Defer legacy cache cleanup and service-worker update check until the browser is idle
const scheduleIdleMaintenance = () => {
  clearLegacyTmdbImageCache().catch((err) => {
    console.warn("[main] Background legacy cache cleanup failed:", err);
  });
  requestServiceWorkerUpdate().catch((err) => {
    console.warn("[main] Post-render service-worker update failed:", err);
  });
};

if (typeof window !== "undefined" && "requestIdleCallback" in window) {
  (window as Window & { requestIdleCallback: (cb: () => void, opts?: { timeout: number }) => number }).requestIdleCallback(
    scheduleIdleMaintenance,
    { timeout: 2500 }
  );
} else {
  setTimeout(scheduleIdleMaintenance, 1500);
}
