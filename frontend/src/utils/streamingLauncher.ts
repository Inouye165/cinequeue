import type { MediaItem, Provider, SportsGame } from "../types";

export interface PlayTarget {
  playable: boolean;
  url: string | null;
  androidPackage?: string;
  serviceName: string | null;
  label: string;
  reason: string;
}

interface SportsServiceTarget {
  url: string;
  androidPackage: string;
}

const SPORTS_SERVICE_TARGETS: Record<string, SportsServiceTarget> = {
  fox_one: { url: "https://www.foxsports.com/live", androidPackage: "com.foxsports.android" },
  peacock: { url: "https://www.peacocktv.com/", androidPackage: "com.peacocktv.peacockandroid" },
  paramount_plus: { url: "https://www.paramountplus.com/", androidPackage: "com.cbs.app" },
  prime_video: { url: "https://www.amazon.com/gp/video/storefront", androidPackage: "com.amazon.avod.thirdpartyclient" },
  espn_plus: { url: "https://www.espn.com/watch/", androidPackage: "com.espn.score_center" },
  max: { url: "https://play.max.com/", androidPackage: "com.wbd.stream" },
  youtube_tv: { url: "https://tv.youtube.com/", androidPackage: "com.google.android.apps.youtube.unplugged" },
  netflix: { url: "https://www.netflix.com/", androidPackage: "com.netflix.mediaclient" },
  nfl_plus: { url: "https://www.nfl.com/plus/", androidPackage: "com.gotv.nflgamecenter.us.lite" },
  nba_league_pass: { url: "https://www.nba.com/watch/league-pass-stream", androidPackage: "com.nbaimd.gametime.nba2011" },
};

interface MediaProviderConfig {
  match: (normalizedName: string) => boolean;
  serviceId?: string;
  displayName: string;
  androidPackage?: string;
  buildUrl: (encodedTitle: string) => string;
}

const MEDIA_PROVIDER_CONFIGS: MediaProviderConfig[] = [
  {
    match: (n) => n.includes("netflix"),
    serviceId: "netflix",
    displayName: "Netflix",
    androidPackage: "com.netflix.mediaclient",
    buildUrl: (q) => `https://www.netflix.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("hulu"),
    displayName: "Hulu",
    androidPackage: "com.hulu.plus",
    buildUrl: (q) => `https://www.hulu.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("disney"),
    displayName: "Disney+",
    androidPackage: "com.disney.disneyplus",
    buildUrl: (q) => `https://www.disneyplus.com/search?q=${q}`,
  },
  {
    match: (n) => n === "max" || n.startsWith("max ") || n.includes("hbo max"),
    serviceId: "max",
    displayName: "Max",
    androidPackage: "com.wbd.stream",
    buildUrl: (q) => `https://play.max.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("prime video") || n.includes("amazon prime"),
    serviceId: "prime_video",
    displayName: "Prime Video",
    androidPackage: "com.amazon.avod.thirdpartyclient",
    buildUrl: (q) => `https://www.amazon.com/s?k=${q}&i=instant-video`,
  },
  {
    match: (n) => n.includes("peacock"),
    serviceId: "peacock",
    displayName: "Peacock",
    androidPackage: "com.peacocktv.peacockandroid",
    buildUrl: (q) => `https://www.peacocktv.com/watch/search?q=${q}`,
  },
  {
    match: (n) => n.includes("paramount"),
    serviceId: "paramount_plus",
    displayName: "Paramount+",
    androidPackage: "com.cbs.app",
    buildUrl: (q) => `https://www.paramountplus.com/search/?q=${q}`,
  },
  {
    match: (n) => n.includes("apple tv"),
    displayName: "Apple TV+",
    buildUrl: (q) => `https://tv.apple.com/search?term=${q}`,
  },
  {
    match: (n) => n.includes("youtube tv"),
    serviceId: "youtube_tv",
    displayName: "YouTube TV",
    androidPackage: "com.google.android.apps.youtube.unplugged",
    buildUrl: (q) => `https://tv.youtube.com/search/${q}`,
  },
  {
    match: (n) => n.includes("espn"),
    serviceId: "espn_plus",
    displayName: "ESPN+",
    androidPackage: "com.espn.score_center",
    buildUrl: (q) => `https://www.espn.com/search/_/q/${q}`,
  },
  {
    match: (n) => n.includes("tubi"),
    displayName: "Tubi",
    androidPackage: "com.tubitv",
    buildUrl: (q) => `https://tubitv.com/search/${q}`,
  },
  {
    match: (n) => n.includes("pluto"),
    displayName: "Pluto TV",
    androidPackage: "tv.pluto.android",
    buildUrl: (q) => `https://pluto.tv/en/search/details/${q}`,
  },
  {
    match: (n) => n.includes("crunchyroll"),
    displayName: "Crunchyroll",
    androidPackage: "com.crunchyroll.crunchyroid",
    buildUrl: (q) => `https://www.crunchyroll.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("starz"),
    displayName: "Starz",
    androidPackage: "com.bydeluxe.d3.android.program.starz",
    buildUrl: (q) => `https://www.starz.com/us/en/search?q=${q}`,
  },
  {
    match: (n) => n.includes("amc"),
    displayName: "AMC+",
    androidPackage: "com.amcplus.amcfulleps",
    buildUrl: (q) => `https://www.amcplus.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("fubo"),
    displayName: "fuboTV",
    androidPackage: "tv.fubo.mobile",
    buildUrl: () => "https://www.fubo.tv/welcome",
  },
  {
    match: (n) => n.includes("plex"),
    displayName: "Plex",
    androidPackage: "com.plexapp.android",
    buildUrl: (q) => `https://watch.plex.tv/search?query=${q}`,
  },
  {
    match: (n) => n.includes("roku"),
    displayName: "Roku Channel",
    androidPackage: "com.roku.remote",
    buildUrl: (q) => `https://therokuchannel.roku.com/search/${q}`,
  },
  {
    match: (n) => n.includes("freevee"),
    displayName: "Freevee",
    androidPackage: "com.amazon.avod.thirdpartyclient",
    buildUrl: (q) => `https://www.amazon.com/s?k=${q}&i=instant-video`,
  },
];

function toSafeHttpUrl(raw?: string | null): string | null {
  if (!raw || typeof raw !== "string") return null;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

export function isAndroidDevice(userAgent?: string, platform?: string): boolean {
  const ua = userAgent ?? (typeof navigator !== "undefined" ? navigator.userAgent : "");
  if (!/Android/i.test(ua)) return false;

  if (platform !== undefined) {
    return !/^(Win|Mac)/i.test(platform);
  }

  if (typeof navigator !== "undefined") {
    const nav = navigator as Navigator & { userAgentData?: { platform?: string } };
    const uaDataPlatform = nav.userAgentData?.platform ?? "";
    const navPlatform = nav.platform ?? "";
    if (/^(Win|Mac)/i.test(uaDataPlatform) || /^(Win|Mac)/i.test(navPlatform)) {
      return false;
    }
  }

  return true;
}

const ANDROID_PACKAGE_RE = /^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$/;

export function buildAndroidIntentUrl(httpsUrl: string, androidPackage: string): string {
  const parsed = new URL(httpsUrl);
  parsed.hash = "";
  const sanitized = parsed.href.replace(/;/g, "%3B");
  const withoutScheme = sanitized.replace(/^https?:\/\//i, "");
  const scheme = parsed.protocol === "http:" ? "http" : "https";
  return `intent://${withoutScheme}#Intent;scheme=${scheme};package=${androidPackage};S.browser_fallback_url=${encodeURIComponent(sanitized)};end`;
}

export function launchStreamUrl(
  url: string | null | undefined,
  androidPackage?: string
): boolean {
  const safe = toSafeHttpUrl(url);
  if (!safe) return false;

  if (androidPackage && ANDROID_PACKAGE_RE.test(androidPackage) && isAndroidDevice()) {
    const intentUrl = buildAndroidIntentUrl(safe, androidPackage);
    window.location.assign(intentUrl);
    return true;
  }

  window.open(safe, "_blank", "noopener,noreferrer");
  return true;
}

export function resolveGamePlayTarget(
  game: SportsGame,
  userServices: Set<string>
): PlayTarget {
  const matching = game.streaming_services.find(
    (svc) => userServices.has(svc.id) && Boolean(SPORTS_SERVICE_TARGETS[svc.id])
  );

  if (matching) {
    const target = SPORTS_SERVICE_TARGETS[matching.id];
    const shortName = matching.short_name || matching.name;
    return {
      playable: true,
      url: target.url,
      androidPackage: target.androidPackage,
      serviceName: shortName,
      label: `▶ Play on ${shortName}`,
      reason: `Open ${matching.name} app or browser`,
    };
  }

  return {
    playable: false,
    url: null,
    serviceName: null,
    label: "▶ Play",
    reason:
      userServices.size === 0
        ? "Select a streaming service you own to play"
        : "Not available on your selected streaming services",
  };
}

function findProviderConfig(provider: Provider): MediaProviderConfig | null {
  const normalized = (provider.name || "").trim().toLowerCase();
  if (!normalized) return null;
  return MEDIA_PROVIDER_CONFIGS.find((cfg) => cfg.match(normalized)) ?? null;
}

export function resolveMediaPlayTarget(
  item: MediaItem,
  userServices?: Set<string>
): PlayTarget {
  const categories = item.watch_providers?.categories;
  const streamCandidates: Provider[] = [
    ...(categories?.streaming ?? []),
    ...(categories?.free ?? []),
  ];

  if (streamCandidates.length === 0) {
    return {
      playable: false,
      url: null,
      serviceName: null,
      label: "▶ Play",
      reason: "Not currently available on streaming",
    };
  }

  const encodedTitle = encodeURIComponent(item.title || "");

  // Prefer a provider matching the user's configured streaming services
  let chosenProvider: Provider | null = null;
  let chosenConfig: MediaProviderConfig | null = null;

  if (userServices && userServices.size > 0) {
    for (const p of streamCandidates) {
      const cfg = findProviderConfig(p);
      if (cfg?.serviceId && userServices.has(cfg.serviceId)) {
        chosenProvider = p;
        chosenConfig = cfg;
        break;
      }
    }
  }

  // Otherwise pick the first streaming/free provider with a known launcher URL
  if (!chosenProvider) {
    for (const p of streamCandidates) {
      const cfg = findProviderConfig(p);
      if (cfg) {
        chosenProvider = p;
        chosenConfig = cfg;
        break;
      }
    }
  }

  if (chosenProvider && chosenConfig) {
    return {
      playable: true,
      url: chosenConfig.buildUrl(encodedTitle),
      androidPackage: chosenConfig.androidPackage,
      serviceName: chosenConfig.displayName,
      label: `▶ Play on ${chosenConfig.displayName}`,
      reason: `Open ${item.title} on ${chosenConfig.displayName}`,
    };
  }

  // Fallback to TMDB/JustWatch watch link if provider is unknown
  const fallbackLink = toSafeHttpUrl(item.watch_providers?.link);
  const fallbackName = streamCandidates[0]?.name || "Streaming";
  if (fallbackLink) {
    return {
      playable: true,
      url: fallbackLink,
      serviceName: fallbackName,
      label: `▶ Play on ${fallbackName}`,
      reason: `Open ${fallbackName} availability`,
    };
  }

  return {
    playable: false,
    url: null,
    serviceName: null,
    label: "▶ Play",
    reason: "Streaming launch link unavailable",
  };
}
