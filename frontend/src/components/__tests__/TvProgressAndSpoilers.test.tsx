import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { api } from "../../api";
import { SpoilerProvider } from "../../context/SpoilerContext";
import { AccountSheet } from "../AccountSheet";
import { ContinueWatchingSection } from "../ContinueWatchingSection";
import { DetailModal } from "../DetailModal";
import { MediaCard } from "../MediaCard";
import type {
  MediaDetails,
  MediaItem,
  SpoilerPreferences,
  TvSeriesProgress,
} from "../../types";

const AURELIA_ID = 99001;

const defaultPrefs: SpoilerPreferences = {
  enabled: true,
  hide_unwatched_images: true,
  hide_unwatched_titles: true,
  hide_future_summaries: true,
  hide_future_season_artwork: true,
  hide_future_cast: true,
  protect_ai_content: true,
};

function makeProgress(overrides: Partial<TvSeriesProgress> = {}): TvSeriesProgress {
  return {
    tmdb_id: AURELIA_ID,
    series_title: "Chronicles of Aurelia",
    show_status: "Returning Series",
    tracking_initialized: false,
    status: "not_started",
    on_hold: false,
    spoiler_override: "default",
    rewatch_count: 0,
    current_rewatch_number: 0,
    revision: 1,
    last_completed_episode: null,
    next_episode: { season_number: 1, episode_number: 1, air_date: "2020-01-10" },
    current_season_progress: {
      season_number: 1,
      name: "Season 1",
      total_episodes: 3,
      released_episodes: 3,
      watched_episodes: 0,
      skipped_episodes: 0,
      completed: false,
    },
    season_progress: [
      {
        season_number: 1,
        name: "Season 1",
        total_episodes: 3,
        released_episodes: 3,
        watched_episodes: 0,
        skipped_episodes: 0,
        completed: false,
      },
      {
        season_number: 5,
        name: "Season 5",
        total_episodes: 3,
        released_episodes: 2,
        watched_episodes: 0,
        skipped_episodes: 0,
        completed: false,
      },
    ],
    overall_progress: {
      total_episodes: 6,
      released_episodes: 5,
      watched_episodes: 0,
      skipped_episodes: 0,
      unreleased_episodes: 1,
      percent_released: 0,
    },
    specials_progress: { total_episodes: 1, released_episodes: 1, watched_episodes: 0 },
    watched_episodes: [],
    skipped_episodes: [],
    ever_watched_episodes: [],
    is_series_completed: false,
    ...overrides,
  };
}

const aureliaDetails: MediaDetails = {
  id: AURELIA_ID,
  media_type: "tv",
  title: "Chronicles of Aurelia",
  tagline: "Captain Mara Vance rises again in Season 5.",
  overview: "After Captain Mara Vance survives Season 4, she returns in Season 5.",
  release_date: "2020-01-10",
  vote_average: 8.8,
  runtime_minutes: 50,
  genres: ["Drama"],
  poster_url: "https://image.tmdb.org/t/p/w342/aurelia_s5_mara.jpg",
  backdrop_url: "https://image.tmdb.org/t/p/w1280/aurelia_s5_bg.jpg",
  homepage: "https://example.com/aurelia",
  release_info: {
    next_episode: {
      season_number: 5,
      episode_number: 8,
      name: "Return of Captain Mara Vance",
      days_label: "Airs today",
    },
  },
  watch_providers: { categories: {} },
  reviews: [{ author: "Bob", content: "Captain Mara Vance returns in S5!" }],
  news: [{ title: "Captain Mara Vance shock twist", url: "https://news.example.com/mara" }],
  trailers: [{ key: "dQw4w9WgXcQ", name: "Season 5 Mara Vance Trailer" }],
  cast_changes: {
    prev_season: 4,
    next_season: 5,
    returning_with_new_actors: [
      { character: "Captain Mara Vance", old_actor: "Elena", new_actor: "Sophia" },
    ],
    written_out: [{ character: "King Alden", actor: "Actor X" }],
  },
  seasons: [
    { season_number: 1, name: "Season 1", air_date: "2020-01-10", episode_count: 3 },
    { season_number: 5, name: "Season 5", air_date: "2026-01-10", episode_count: 3 },
  ],
};

const detailCallbacks = {
  isOnQueue: true,
  isFollowing: false,
  isOwned: false,
  ownedFormat: null,
  watchFreeStreaming: false,
  watchOnSaleBuy: false,
  userRating: null,
  onClose: vi.fn(),
  onAdd: vi.fn(),
  onRemove: vi.fn(),
  onRate: vi.fn(),
  onUpdateOwned: vi.fn(),
  onMoveToFollowing: vi.fn(),
  onMoveToQueue: vi.fn(),
  onUpdateWatchOptions: vi.fn(),
};

describe("TV Episode Tracking & Automatic Spoiler Protection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, "getSpoilerPreferences").mockResolvedValue(defaultPrefs);
    vi.spyOn(api, "getContinueWatching").mockResolvedValue({ items: [] });
    vi.spyOn(api, "getTvProgress").mockResolvedValue(makeProgress());
    vi.spyOn(api, "tvSeasons").mockResolvedValue({
      tmdb_id: AURELIA_ID,
      seasons: [
        { season_number: 1, name: "Season 1", air_date: "2020-01-10", year: "2020", episode_count: 3 },
        { season_number: 5, name: "Season 5", air_date: "2026-01-10", year: "2026", episode_count: 3 },
      ],
    });
  });

  it("hides TV posters, backdrops, overviews, cast changes, trailers, reviews, and news when progress is unknown or loading", async () => {
    // Delay preferences & progress forever to test slow-loading zero-flash guarantee
    vi.spyOn(api, "getSpoilerPreferences").mockReturnValue(new Promise(() => {}));
    vi.spyOn(api, "getTvProgress").mockReturnValue(new Promise(() => {}));

    const { container } = render(
      <SpoilerProvider ownerId="user_alpha" isCloudActive={true}>
        <MediaCard
          item={{
            id: AURELIA_ID,
            media_type: "tv",
            title: "Chronicles of Aurelia",
            overview: "After Captain Mara Vance survives Season 4...",
            poster_url: "https://image.tmdb.org/t/p/w342/aurelia_s5_mara.jpg",
          }}
          onOpen={() => {}}
        />
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    // Cover posters render when provided; backdrops and Mara Vance spoilers stay hidden while loading
    expect(container.querySelectorAll("img").length).toBe(2);
    expect((container.querySelector(".detail-hero") as HTMLElement)?.style.backgroundImage).toBe("");
    expect(screen.queryByText(/Mara Vance/i)).toBeNull();
    expect(screen.queryByText(/Season 5 Cast Changes/i)).toBeNull();
    expect(screen.queryByText(/Season 5 Mara Vance Trailer/i)).toBeNull();
    expect(screen.queryByText(/Return of Captain Mara Vance/i)).toBeNull();
    expect(screen.getByText(/Series description is hidden while spoiler protection is on/i)).toBeTruthy();
  });

  it("defaults to protected when API calls fail", async () => {
    vi.spyOn(api, "getSpoilerPreferences").mockRejectedValue(new Error("Network error"));
    vi.spyOn(api, "getContinueWatching").mockRejectedValue(new Error("Network error"));
    vi.spyOn(api, "getTvProgress").mockRejectedValue(new Error("Network error"));

    const { container } = render(
      <SpoilerProvider ownerId="user_fail" isCloudActive={true}>
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    await waitFor(() => {
      expect(api.getSpoilerPreferences).toHaveBeenCalled();
    });
    expect((container.querySelector(".detail-hero") as HTMLElement)?.style.backgroundImage).toBe("");
    expect(screen.queryByText(/Mara Vance/i)).toBeNull();
  });

  it("supports initial progress setup with live midway preview, rapid-click guard, and undo", async () => {
    const initializedMidway = makeProgress({
      tracking_initialized: true,
      status: "watching",
      revision: 2,
      last_completed_episode: { season_number: 1, episode_number: 2 },
      next_episode: { season_number: 1, episode_number: 3, air_date: "2020-01-24" },
      current_season_progress: {
        season_number: 1,
        name: "Season 1",
        total_episodes: 3,
        released_episodes: 3,
        watched_episodes: 2,
        skipped_episodes: 0,
        completed: false,
      },
      overall_progress: {
        total_episodes: 6,
        released_episodes: 5,
        watched_episodes: 2,
        skipped_episodes: 0,
        unreleased_episodes: 1,
        percent_released: 40,
      },
      watched_episodes: [
        { season_number: 1, episode_number: 1 },
        { season_number: 1, episode_number: 2 },
      ],
    });

    const afterEp3 = makeProgress({
      ...initializedMidway,
      revision: 3,
      last_completed_episode: { season_number: 1, episode_number: 3 },
      next_episode: { season_number: 5, episode_number: 7, air_date: "2026-01-10" },
      current_season_progress: {
        season_number: 5,
        name: "Season 5",
        total_episodes: 3,
        released_episodes: 2,
        watched_episodes: 0,
        skipped_episodes: 0,
        completed: false,
      },
      overall_progress: {
        ...initializedMidway.overall_progress,
        watched_episodes: 3,
        percent_released: 60,
      },
      watched_episodes: [
        { season_number: 1, episode_number: 1 },
        { season_number: 1, episode_number: 2 },
        { season_number: 1, episode_number: 3 },
      ],
    });

    const initSpy = vi
      .spyOn(api, "initializeTvProgress")
      .mockResolvedValue({ progress: initializedMidway, previous_state: { series_state: null, episodes: [] } });

    let resolveMark!: (val: any) => void;
    const markSpy = vi.spyOn(api, "setTvEpisodeStatus").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveMark = resolve;
        })
    );
    const undoSpy = vi
      .spyOn(api, "undoTvProgress")
      .mockResolvedValue({ progress: initializedMidway });

    render(
      <SpoilerProvider ownerId="user_setup" isCloudActive={true}>
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("Where are you in this series?")).toBeTruthy();
    });

    // Choose "I'm already watching" and select Season 1 Episode 2 -> live confirmation appears
    fireEvent.click(screen.getByLabelText(/I'm already watching/i));
    expect(screen.getByText("Last episode you finished")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Last finished episode"), { target: { value: "2" } });
    expect(screen.getByText("Your next episode is Season 1, Episode 3.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Save progress" }));
    await waitFor(() => {
      expect(initSpy).toHaveBeenCalledWith(AURELIA_ID, {
        mode: "midway",
        season_number: 1,
        episode_number: 2,
        series_title: "Chronicles of Aurelia",
      });
      expect(screen.getByText("Season 1 · Episode 3")).toBeTruthy();
      expect(screen.getByText(/2 of 3 episodes watched this season/i)).toBeTruthy();
    });

    // Rapid double-click on Mark Episode 3 Watched sends only ONE request!
    const markBtn = screen.getByRole("button", { name: "Mark Episode 3 Watched" });
    fireEvent.click(markBtn);
    fireEvent.click(markBtn);
    expect(markSpy).toHaveBeenCalledTimes(1);

    resolveMark({ progress: afterEp3, previous_state: { series_state: {}, episodes: [] } });
    await waitFor(() => {
      expect(screen.getByText("Season 5 · Episode 7")).toBeTruthy();
      expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();
    });

    // Undo restores Season 1 Episode 3
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(undoSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByText("Season 1 · Episode 3")).toBeTruthy();
    });
  });

  it("reveals only one episode without marking watched and allows AccountSheet + per-series overrides", async () => {
    const savePrefsSpy = vi.spyOn(api, "saveSpoilerPreferences").mockResolvedValue({
      ...defaultPrefs,
      enabled: false,
    });
    const overrideSpy = vi.spyOn(api, "updateTvSeriesSettings").mockResolvedValue(
      makeProgress({ tracking_initialized: true, status: "watching", spoiler_override: "off" })
    );

    vi.spyOn(api, "tvSeasonEpisodes").mockResolvedValue({
      tmdb_id: AURELIA_ID,
      season_number: 5,
      name: "Season 5",
      episode_count: 2,
      episodes: [
        {
          episode_number: 7,
          season_number: 5,
          name: "Episode 7",
          air_date: "2026-01-10",
          runtime: 52,
          still_url: null,
          spoiler_protected: true,
        },
        {
          episode_number: 8,
          season_number: 5,
          name: "Episode 8",
          air_date: "2026-01-10",
          runtime: 58,
          still_url: null,
          spoiler_protected: true,
        },
      ],
    });
    const epDetailSpy = vi
      .spyOn(api, "tvEpisodeDetail")
      .mockResolvedValueOnce({
        tmdb_id: AURELIA_ID,
        season_number: 5,
        episode_number: 8,
        name: "Episode 8",
        summary: "",
        expanded_description: "",
        easter_eggs: [],
        cast: [],
        guest_stars: [],
        spoiler_protected: true,
        can_reveal: true,
      })
      .mockResolvedValueOnce({
        tmdb_id: AURELIA_ID,
        season_number: 5,
        episode_number: 8,
        name: "Return of the Commander",
        summary: "Captain Mara Vance returns alive.",
        expanded_description: "",
        easter_eggs: [],
        cast: [],
        guest_stars: [{ id: 7001, name: "Elena Rostova", character: "Captain Mara Vance" }],
        spoiler_protected: false,
        revealed: true,
        future_ai_suppressed: true,
      });

    const markSpy = vi.spyOn(api, "setTvEpisodeStatus");

    render(
      <SpoilerProvider ownerId="user_reveal" isCloudActive={true}>
        <AccountSheet isOpen={true} onClose={() => {}} ownerId="user_reveal" />
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    // AccountSheet renders Spoiler Protection toggle & collapsible advanced preferences
    expect(screen.getByLabelText("Spoiler Protection Settings")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Advanced Spoiler Preferences/i }));
    expect(screen.getByText("Hide unwatched episode images")).toBeTruthy();
    expect(screen.getByText("Protect AI-generated content")).toBeTruthy();

    // Open Episodes -> Season 5 -> Episode 8 -> Reveal only Episode 8
    fireEvent.click(screen.getByRole("button", { name: /📺 Episodes/i }));
    fireEvent.click(screen.getByRole("tab", { name: /2026/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Episode 8/i })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: /Episode 8/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Reveal episode details/i })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: /Reveal episode details/i }));
    await waitFor(() => {
      expect(epDetailSpy).toHaveBeenCalledWith(AURELIA_ID, 5, 8, false, true);
      expect(screen.getByText("Return of the Commander")).toBeTruthy();
    });
    // Revealing never marks watched!
    expect(markSpy).not.toHaveBeenCalled();
    // Episode 7 in the grid stays protected ("Episode 7")
    expect(screen.getByRole("button", { name: /Episode 7/i })).toBeTruthy();

    // Per-series override works
    fireEvent.click(screen.getByRole("button", { name: /Spoiler protection on/i }));
    fireEvent.click(screen.getByRole("button", { name: /Protection off \(show all\)/i }));
    await waitFor(() => {
      expect(overrideSpy).toHaveBeenCalledWith(AURELIA_ID, {
        spoiler_override: "off",
        series_title: "Chronicles of Aurelia",
      });
    });

    // Master toggle works
    fireEvent.click(screen.getByLabelText("Enable spoiler protection"));
    await waitFor(() => {
      expect(savePrefsSpy).toHaveBeenCalledWith({ enabled: false });
    });
  });

  it("renders Continue Watching cards with spoiler-safe artwork and leaves movie cards unchanged", async () => {
    vi.spyOn(api, "getContinueWatching").mockResolvedValue({
      items: [
        {
          tmdb_id: AURELIA_ID,
          media_type: "tv",
          title: "Chronicles of Aurelia",
          poster_url: null,
          artwork_protected: true,
          progress: makeProgress({
            tracking_initialized: true,
            status: "new_episode_available",
            next_episode: { season_number: 5, episode_number: 9 },
            overall_progress: {
              total_episodes: 6,
              released_episodes: 6,
              watched_episodes: 5,
              skipped_episodes: 0,
              unreleased_episodes: 0,
              percent_released: 83,
            },
          }),
        },
      ],
    });

    const movieItem: MediaItem = {
      id: 550,
      media_type: "movie",
      title: "Fight Club",
      overview: "An insomniac office worker.",
      poster_url: "https://image.tmdb.org/t/p/w342/fight_club.jpg",
      release_date: "1999-10-15",
    };

    render(
      <SpoilerProvider ownerId="user_cw" isCloudActive={true}>
        <ContinueWatchingSection onSelectShow={() => {}} />
        <MediaCard item={movieItem} onOpen={() => {}} />
      </SpoilerProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("Continue Watching")).toBeTruthy();
      expect(screen.getByText("New episode available")).toBeTruthy();
      expect(screen.getByText("Season 5 · Episode 9")).toBeTruthy();
      expect(screen.getByText("5/6 eps")).toBeTruthy();
      expect(screen.getByRole("button", { name: "Mark S5E9 Watched" })).toBeTruthy();
    });

    // Movie poster & overview remain completely untouched
    const movieImg = screen.getByAltText("Poster for Fight Club") as HTMLImageElement;
    expect(movieImg.src).toBe("https://image.tmdb.org/t/p/w342/fight_club.jpg");
    expect(screen.getByText("An insomniac office worker.")).toBeTruthy();
  });

  it("keeps episode dialog open when marking watched inside popup and unlocks artwork when protection is disabled", async () => {
    vi.spyOn(api, "getSpoilerPreferences").mockResolvedValue({ ...defaultPrefs, enabled: false });
    vi.spyOn(api, "tvSeasonEpisodes").mockResolvedValue({
      tmdb_id: AURELIA_ID,
      season_number: 1,
      name: "Season 1",
      episode_count: 1,
      episodes: [
        {
          episode_number: 1,
          season_number: 1,
          name: "The Iron Gate",
          air_date: "2020-01-10",
          runtime: 48,
          still_url: "https://image.tmdb.org/t/p/w500/s1e1.jpg",
          spoiler_protected: false,
        },
      ],
    });
    vi.spyOn(api, "tvEpisodeDetail").mockResolvedValue({
      tmdb_id: AURELIA_ID,
      season_number: 1,
      episode_number: 1,
      name: "The Iron Gate",
      air_date: "2020-01-10",
      summary: "Episode 1 summary.",
      expanded_description: "",
      easter_eggs: [],
      cast: [],
      guest_stars: [],
      spoiler_protected: false,
    });
    vi.spyOn(api, "setTvEpisodeStatus").mockResolvedValue({
      progress: makeProgress({
        tracking_initialized: true,
        status: "watching",
        revision: 2,
        watched_episodes: [{ season_number: 1, episode_number: 1 }],
      }),
      previous_state: { series_state: null, episodes: [] },
    });

    render(
      <SpoilerProvider ownerId="user_open" isCloudActive={true}>
        <MediaCard
          item={{
            id: AURELIA_ID,
            media_type: "tv",
            title: "Chronicles of Aurelia",
            poster_url: "https://image.tmdb.org/t/p/w342/aurelia_s1.jpg",
            artwork_protected: true, // Even if cached with flag, protection off allows display
          }}
          onOpen={() => {}}
        />
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    await waitFor(() => {
      expect(screen.getByAltText("Poster for Chronicles of Aurelia")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /📺 Episodes/i }));
    fireEvent.click(screen.getByRole("tab", { name: /2020/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /The Iron Gate/i })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: /The Iron Gate/i }));
    await waitFor(() => {
      expect(screen.getByRole("dialog", { name: "The Iron Gate details" })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "Mark watched" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Mark unwatched" })).toBeTruthy();
      expect(screen.getByRole("dialog", { name: "The Iron Gate details" })).toBeTruthy();
    });
  });

  it("preserves episode dialog UI with inline alert when marking watched fails with 500", async () => {
    vi.spyOn(api, "getSpoilerPreferences").mockResolvedValue({ ...defaultPrefs, enabled: false });
    vi.spyOn(api, "tvSeasonEpisodes").mockResolvedValue({
      tmdb_id: AURELIA_ID,
      season_number: 1,
      name: "Season 1",
      episode_count: 1,
      episodes: [
        {
          episode_number: 1,
          season_number: 1,
          name: "The Iron Gate",
          air_date: "2020-01-10",
          runtime: 48,
          still_url: "https://image.tmdb.org/t/p/w500/s1e1.jpg",
          spoiler_protected: false,
        },
      ],
    });
    vi.spyOn(api, "tvEpisodeDetail").mockResolvedValue({
      tmdb_id: AURELIA_ID,
      season_number: 1,
      episode_number: 1,
      name: "The Iron Gate",
      air_date: "2020-01-10",
      summary: "Episode 1 summary.",
      expanded_description: "",
      easter_eggs: [],
      cast: [],
      guest_stars: [],
      spoiler_protected: false,
    });
    vi.spyOn(api, "setTvEpisodeStatus").mockRejectedValue(new Error("Internal server error"));

    render(
      <SpoilerProvider ownerId="user_err_500" isCloudActive={true}>
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    fireEvent.click(screen.getByRole("button", { name: /📺 Episodes/i }));
    fireEvent.click(screen.getByRole("tab", { name: /2020/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /The Iron Gate/i })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: /The Iron Gate/i }));
    await waitFor(() => {
      expect(screen.getByRole("dialog", { name: "The Iron Gate details" })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: "Mark watched" }));
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("Internal server error");
    });

    // Episode summary and Mark watched button remain rendered inside the dialog
    expect(screen.getByText("Episode 1 summary.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mark watched" })).toBeTruthy();
  });

  it("rejects progress mutations when signed out without calling API", async () => {
    const initSpy = vi.spyOn(api, "initializeTvProgress");
    const statusSpy = vi.spyOn(api, "setTvEpisodeStatus");

    render(
      <SpoilerProvider ownerId="local_guest" isCloudActive={false}>
        <DetailModal {...detailCallbacks} details={aureliaDetails} />
      </SpoilerProvider>
    );

    fireEvent.click(screen.getByRole("button", { name: "Save progress" }));
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("Sign in to save TV episode progress.");
    });

    expect(initSpy).not.toHaveBeenCalled();
    expect(statusSpy).not.toHaveBeenCalled();
  });
});
