import type { MediaItem, Provider, SportsGame } from "../types";

export interface PlayTarget {
  playable: boolean;
  url: string | null;
  serviceName: string | null;
  label: string;
  reason: string;
}

const SPORTS_SERVICE_URLS: Record<string, string> = {
  fox_one: "https://www.foxsports.com/live",
  peacock: "https://www.peacocktv.com/",
  paramount_plus: "https://www.paramountplus.com/",
  prime_video: "https://www.amazon.com/gp/video/storefront",
  espn_plus: "https://www.espn.com/watch/",
  max: "https://play.max.com/",
  youtube_tv: "https://tv.youtube.com/",
  netflix: "https://www.netflix.com/",
  nfl_plus: "https://www.nfl.com/plus/",
  nba_league_pass: "https://www.nba.com/watch/league-pass-stream",
};

interface MediaProviderConfig {
  match: (normalizedName: string) => boolean;
  serviceId?: string;
  displayName: string;
  buildUrl: (encodedTitle: string) => string;
}

const MEDIA_PROVIDER_CONFIGS: MediaProviderConfig[] = [
  {
    match: (n) => n.includes("netflix"),
    serviceId: "netflix",
    displayName: "Netflix",
    buildUrl: (q) => `https://www.netflix.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("hulu"),
    displayName: "Hulu",
    buildUrl: (q) => `https://www.hulu.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("disney"),
    displayName: "Disney+",
    buildUrl: (q) => `https://www.disneyplus.com/search?q=${q}`,
  },
  {
    match: (n) => n === "max" || n.startsWith("max ") || n.includes("hbo max"),
    serviceId: "max",
    displayName: "Max",
    buildUrl: (q) => `https://play.max.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("prime video") || n.includes("amazon prime"),
    serviceId: "prime_video",
    displayName: "Prime Video",
    buildUrl: (q) => `https://www.amazon.com/s?k=${q}&i=instant-video`,
  },
  {
    match: (n) => n.includes("peacock"),
    serviceId: "peacock",
    displayName: "Peacock",
    buildUrl: (q) => `https://www.peacocktv.com/watch/search?q=${q}`,
  },
  {
    match: (n) => n.includes("paramount"),
    serviceId: "paramount_plus",
    displayName: "Paramount+",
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
    buildUrl: (q) => `https://tv.youtube.com/search/${q}`,
  },
  {
    match: (n) => n.includes("espn"),
    serviceId: "espn_plus",
    displayName: "ESPN+",
    buildUrl: (q) => `https://www.espn.com/search/_/q/${q}`,
  },
  {
    match: (n) => n.includes("tubi"),
    displayName: "Tubi",
    buildUrl: (q) => `https://tubitv.com/search/${q}`,
  },
  {
    match: (n) => n.includes("pluto"),
    displayName: "Pluto TV",
    buildUrl: (q) => `https://pluto.tv/en/search/details/${q}`,
  },
  {
    match: (n) => n.includes("crunchyroll"),
    displayName: "Crunchyroll",
    buildUrl: (q) => `https://www.crunchyroll.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("starz"),
    displayName: "Starz",
    buildUrl: (q) => `https://www.starz.com/us/en/search?q=${q}`,
  },
  {
    match: (n) => n.includes("amc"),
    displayName: "AMC+",
    buildUrl: (q) => `https://www.amcplus.com/search?q=${q}`,
  },
  {
    match: (n) => n.includes("fubo"),
    displayName: "fuboTV",
    buildUrl: () => "https://www.fubo.tv/welcome",
  },
  {
    match: (n) => n.includes("plex"),
    displayName: "Plex",
    buildUrl: (q) => `https://watch.plex.tv/search?query=${q}`,
  },
  {
    match: (n) => n.includes("roku"),
    displayName: "Roku Channel",
    buildUrl: (q) => `https://therokuchannel.roku.com/search/${q}`,
  },
  {
    match: (n) => n.includes("freevee"),
    displayName: "Freevee",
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

export function launchStreamUrl(url: string | null | undefined): boolean {
  const safe = toSafeHttpUrl(url);
  if (!safe) return false;
  window.open(safe, "_blank", "noopener,noreferrer");
  return true;
}

export function resolveGamePlayTarget(
  game: SportsGame,
  userServices: Set<string>
): PlayTarget {
  const matching = game.streaming_services.find(
    (svc) => userServices.has(svc.id) && Boolean(SPORTS_SERVICE_URLS[svc.id])
  );

  if (matching) {
    const url = SPORTS_SERVICE_URLS[matching.id];
    const shortName = matching.short_name || matching.name;
    return {
      playable: true,
      url,
      serviceName: shortName,
      label: `▶ Play on ${shortName}`,
      reason: `Open ${matching.name} in a new browser tab`,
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
      serviceName: chosenConfig.displayName,
      label: `▶ Play on ${chosenConfig.displayName}`,
      reason: `Open ${item.title} on ${chosenConfig.displayName} in a new browser tab`,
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
      reason: `Open ${fallbackName} availability in a new browser tab`,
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
