import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { DetailModal } from "../DetailModal";
import type { MediaDetails } from "../../types";
import { api } from "../../api";

const tvDetails: MediaDetails = {
  id: 1418,
  media_type: "tv",
  title: "The Big Bang Theory",
  tagline: "Smart is the new sexy.",
  overview: "Physicists meet their neighbor.",
  release_date: "2007-09-24",
  vote_average: 7.9,
  runtime_minutes: 22,
  genres: ["Comedy"],
  poster_url: "https://image.tmdb.org/t/p/w342/tbbt.jpg",
  backdrop_url: "https://image.tmdb.org/t/p/w780/tbbt_bg.jpg",
  homepage: "https://www.cbs.com",
  days_label: undefined,
  release_info: {},
  watch_providers: { categories: {} },
  reviews: [],
  news: [],
  trailers: [],
  seasons: [
    { season_number: 1, name: "Season 1", air_date: "2007-09-24", episode_count: 17 },
    { season_number: 2, name: "Season 2", air_date: "2008-09-22", episode_count: 23 },
  ],
};

const movieDetails: MediaDetails = {
  ...tvDetails,
  id: 550,
  media_type: "movie",
  title: "Fight Club",
  seasons: null,
};

const baseProps = {
  isOnQueue: false,
  isFollowing: true,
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

describe("EpisodesViewer in DetailModal", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("shows Episodes pill for TV series and hides it for movies", () => {
    const { rerender } = render(<DetailModal {...baseProps} details={movieDetails} />);
    expect(screen.queryByRole("button", { name: /Episodes/i })).toBeNull();

    rerender(<DetailModal {...baseProps} details={tvDetails} />);
    expect(screen.getAllByRole("button", { name: /Episodes/i }).length).toBeGreaterThanOrEqual(1);
  });

  it("loads years, episodes with cover images, summary, easter eggs, all guest actors, and expanded description", async () => {
    vi.spyOn(api, "tvSeasons").mockResolvedValue({
      tmdb_id: 1418,
      seasons: [
        { season_number: 1, name: "Season 1", air_date: "2007-09-24", year: "2007", episode_count: 17 },
        { season_number: 2, name: "Season 2", air_date: "2008-09-22", year: "2008", episode_count: 23 },
      ],
      cached: true,
    });

    vi.spyOn(api, "tvSeasonEpisodes").mockResolvedValue({
      tmdb_id: 1418,
      season_number: 1,
      name: "Season 1",
      air_date: "2007-09-24",
      year: "2007",
      episode_count: 1,
      episodes: [
        {
          episode_number: 1,
          season_number: 1,
          name: "Pilot",
          overview: "Leonard and Sheldon meet Penny.",
          air_date: "2007-09-24",
          runtime: 22,
          vote_average: 7.8,
          still_url: "https://image.tmdb.org/t/p/w500/pilot.jpg",
        },
      ],
      cached: false,
    });

    const guestActors = Array.from({ length: 12 }, (_, idx) => ({
      id: 900 + idx,
      name: `Guest Star ${idx + 1}`,
      character: `Guest Character ${idx + 1}`,
      profile_url: null,
    }));

    const detailSpy = vi.spyOn(api, "tvEpisodeDetail").mockResolvedValue({
      tmdb_id: 1418,
      season_number: 1,
      episode_number: 1,
      name: "Pilot",
      air_date: "2007-09-24",
      runtime: 22,
      vote_average: 7.8,
      still_url: "https://image.tmdb.org/t/p/w780/pilot.jpg",
      summary: "Short episode summary here.",
      expanded_description: "Deep dive paragraph one.\n\nDeep dive paragraph two.",
      easter_eggs: ["Physics whiteboard equation reference", "Original pilot differences"],
      funny_lines: ['Sheldon: "That is my spot."'],
      future_references: ["Sheldon's couch spot rule recurs across all 12 seasons."],
      contradictions: ["Early sperm bank scene contradicts Sheldon's later personality."],
      production_notes: "Directed by James Burrows.",
      cast: [{ id: 1, name: "Johnny Galecki", character: "Leonard", profile_url: null }],
      guest_stars: guestActors,
      ai_enriched: true,
      cached: true,
    });

    const onCloseParent = vi.fn();
    render(<DetailModal {...baseProps} onClose={onCloseParent} details={tvDetails} />);

    // Click Episodes pill
    fireEvent.click(screen.getByRole("button", { name: /📺 Episodes/i }));
    expect(screen.getByRole("tab", { name: /2007/i })).toBeTruthy();
    expect(screen.getByRole("tab", { name: /2008/i })).toBeTruthy();

    // Click 2007 year pill
    fireEvent.click(screen.getByRole("tab", { name: /2007/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Episode 1/i })).toBeTruthy();
    });
    // Unwatched episode still is protected (no img rendered)
    expect(screen.queryByAltText("Pilot cover")).toBeNull();

    // Click the Episode 1 card -> opens protected popup dialog
    fireEvent.click(screen.getByRole("button", { name: /Episode 1/i }));
    await waitFor(() => {
      expect(screen.getByRole("dialog", { name: "Episode details" })).toBeTruthy();
      expect(screen.getByRole("button", { name: /Reveal episode details/i })).toBeTruthy();
    });

    // Click deliberate Reveal episode details -> calls api.tvEpisodeDetail with reveal=true
    fireEvent.click(screen.getByRole("button", { name: /Reveal episode details/i }));
    await waitFor(() => {
      expect(detailSpy).toHaveBeenCalledWith(1418, 1, 1, false, true);
      expect(screen.getByRole("dialog", { name: "Pilot details" })).toBeTruthy();
      expect(screen.getByText("Short episode summary here.")).toBeTruthy();
    });

    // Easter eggs, main cast, and ALL 12 guest actors appear
    expect(screen.getByText("Physics whiteboard equation reference")).toBeTruthy();
    expect(screen.getByText("Original pilot differences")).toBeTruthy();
    expect(screen.getByText("Guest Actors (12)")).toBeTruthy();
    expect(screen.getByText("Guest Star 1")).toBeTruthy();
    expect(screen.getByText("Guest Star 12")).toBeTruthy();
    expect(screen.getByText("Johnny Galecki")).toBeTruthy();

    // Expanded description & deep dive is hidden until toggled (and future_references/contradictions are suppressed by AI protection)
    expect(screen.queryByText("Deep dive paragraph two.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Show Expanded Description & Deep Dive/i }));
    expect(screen.getByText("Deep dive paragraph one.")).toBeTruthy();
    expect(screen.getByText("Deep dive paragraph two.")).toBeTruthy();
    expect(screen.getByText('Sheldon: "That is my spot."')).toBeTruthy();
    expect(screen.queryByText("Sheldon's couch spot rule recurs across all 12 seasons.")).toBeNull();
    expect(screen.queryByText("Early sperm bank scene contradicts Sheldon's later personality.")).toBeNull();
    expect(screen.getByText("Directed by James Burrows.")).toBeTruthy();

    // Refresh button triggers force_refresh = true (preserving reveal=true)
    fireEvent.click(screen.getByRole("button", { name: "Refresh episode details" }));
    await waitFor(() => {
      expect(detailSpy).toHaveBeenCalledWith(1418, 1, 1, true, true);
    });

    // Pressing Escape closes ONLY the episode popup, NOT the parent DetailModal, and resets reveal state
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Pilot details" })).toBeNull();
    expect(onCloseParent).not.toHaveBeenCalled();

    // Re-open episode -> reset to protected until revealed again; close via Close button
    fireEvent.click(screen.getByRole("button", { name: /Episode 1/i }));
    await waitFor(() => {
      expect(screen.getByRole("dialog", { name: "Episode details" })).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: "Close episode details" }));
    expect(screen.queryByRole("dialog", { name: "Episode details" })).toBeNull();
    expect(onCloseParent).not.toHaveBeenCalled();
  });

  it("gates TV season and episode requests when isCloudActive is false and triggers onSignIn", () => {
    const seasonsSpy = vi.spyOn(api, "tvSeasons").mockResolvedValue({
      tmdb_id: 1418,
      seasons: [],
      cached: true,
    });
    const seasonEpisodesSpy = vi.spyOn(api, "tvSeasonEpisodes").mockResolvedValue({
      tmdb_id: 1418,
      season_number: 1,
      name: "Season 1",
      air_date: "2007-09-24",
      year: "2007",
      episode_count: 17,
      episodes: [],
      cached: true,
    });
    const onSignIn = vi.fn();

    render(<DetailModal {...baseProps} details={tvDetails} isCloudActive={false} onSignIn={onSignIn} />);

    fireEvent.click(screen.getByRole("button", { name: /📺 Episodes/i }));

    expect(seasonsSpy).not.toHaveBeenCalled();
    expect(screen.getByText(/Sign in to sync to load full episode lists and guides\./i)).toBeTruthy();

    // Cached season pills remain visible, but selecting one does not fire an unauthenticated API request
    fireEvent.click(screen.getByRole("tab", { name: /2007/i }));
    expect(seasonEpisodesSpy).not.toHaveBeenCalled();
    expect(screen.getByText(/Sign in to sync to load episode lists and guides\./i)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Sign in to sync" }));
    expect(onSignIn).toHaveBeenCalledTimes(1);
  });
});
