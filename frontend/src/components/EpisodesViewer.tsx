import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import type {
  EpisodeCastMember,
  MediaItem,
  TvEpisodeDetail,
  TvEpisodeSummary,
  TvSeasonResponse,
  TvSeasonSummary,
} from "../types";

interface Props {
  tmdbId: number;
  showTitle: string;
  initialSeasons?: MediaItem["seasons"];
}

function safeImageUrl(rawUrl?: string | null): string | null {
  if (!rawUrl) return null;
  const trimmed = rawUrl.trim();
  if (!trimmed || /["'()<>\s\r\n]/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
      return null;
    }
    return parsed.href;
  } catch {
    return null;
  }
}

function normalizeInitialSeasons(raw?: MediaItem["seasons"]): TvSeasonSummary[] {
  if (!Array.isArray(raw) || raw.length === 0) return [];
  const regular: TvSeasonSummary[] = [];
  const specials: TvSeasonSummary[] = [];
  for (const s of raw) {
    if (s.season_number === undefined || s.season_number === null) continue;
    const epCount = Number(s.episode_count ?? 0);
    if (s.season_number === 0 && epCount <= 0) continue;
    const airDate = s.air_date ?? null;
    const year = airDate && /^\d{4}/.test(airDate) ? airDate.slice(0, 4) : null;
    const entry: TvSeasonSummary = {
      season_number: s.season_number,
      name: s.name || (s.season_number === 0 ? "Specials" : `Season ${s.season_number}`),
      air_date: airDate,
      year,
      episode_count: epCount,
      poster_url: null,
    };
    if (s.season_number === 0) {
      specials.push(entry);
    } else if (s.season_number > 0) {
      regular.push(entry);
    }
  }
  regular.sort((a, b) => a.season_number - b.season_number);
  return [...regular, ...specials];
}

function formatCode(seasonNumber: number, episodeNumber: number): string {
  return `S${String(seasonNumber).padStart(2, "0")}E${String(episodeNumber).padStart(2, "0")}`;
}

function getInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function CastAvatarGrid({ members }: { members: EpisodeCastMember[] }) {
  return (
    <div className="episode-cast-grid">
      {members.map((member, idx) => {
        const photo = safeImageUrl(member.profile_url);
        return (
          <div className="episode-cast-card" key={`${member.id ?? member.name}-${member.character ?? idx}-${idx}`}>
            {photo ? (
              <img className="episode-cast-photo" src={photo} alt={member.name} loading="lazy" />
            ) : (
              <div className="episode-cast-avatar-fallback" aria-hidden="true">
                {getInitials(member.name)}
              </div>
            )}
            <div className="episode-cast-info">
              <div className="episode-cast-name">{member.name}</div>
              {member.character ? <div className="episode-cast-role">{member.character}</div> : null}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function EpisodesViewer({ tmdbId, showTitle, initialSeasons }: Props) {
  const seededSeasons = useMemo(() => normalizeInitialSeasons(initialSeasons), [initialSeasons]);
  const [seasons, setSeasons] = useState<TvSeasonSummary[]>(seededSeasons);
  const [seasonsLoading, setSeasonsLoading] = useState(seededSeasons.length === 0);
  const [seasonsError, setSeasonsError] = useState<string | null>(null);

  const [selectedSeasonNum, setSelectedSeasonNum] = useState<number | null>(null);
  const [seasonData, setSeasonData] = useState<TvSeasonResponse | null>(null);
  const [seasonLoading, setSeasonLoading] = useState(false);
  const [seasonError, setSeasonError] = useState<string | null>(null);

  const [selectedEpisodeNum, setSelectedEpisodeNum] = useState<number | null>(null);
  const [episodeDetail, setEpisodeDetail] = useState<TvEpisodeDetail | null>(null);
  const [episodeLoading, setEpisodeLoading] = useState(false);
  const [episodeError, setEpisodeError] = useState<string | null>(null);
  const [showExpanded, setShowExpanded] = useState(false);

  const seasonCacheRef = useRef<Map<number, TvSeasonResponse>>(new Map());
  const episodeCacheRef = useRef<Map<string, TvEpisodeDetail>>(new Map());

  useEffect(() => {
    seasonCacheRef.current.clear();
    episodeCacheRef.current.clear();
    setSelectedSeasonNum(null);
    setSeasonData(null);
    setSeasonError(null);
    setSelectedEpisodeNum(null);
    setEpisodeDetail(null);
    setEpisodeError(null);
    setShowExpanded(false);
    setSeasons(seededSeasons);
    setSeasonsError(null);

    let cancelled = false;
    setSeasonsLoading(seededSeasons.length === 0);
    api
      .tvSeasons(tmdbId)
      .then((res) => {
        if (cancelled) return;
        if (Array.isArray(res.seasons)) {
          setSeasons(res.seasons);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        if (seededSeasons.length === 0) {
          setSeasonsError(err?.message || "Failed to load seasons.");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setSeasonsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [tmdbId, seededSeasons]);

  const handleSelectSeason = async (seasonNumber: number) => {
    setSelectedSeasonNum(seasonNumber);
    setSelectedEpisodeNum(null);
    setEpisodeDetail(null);
    setEpisodeError(null);
    setShowExpanded(false);
    setSeasonError(null);

    const memCached = seasonCacheRef.current.get(seasonNumber);
    if (memCached) {
      setSeasonData(memCached);
      setSeasonLoading(false);
      return;
    }

    setSeasonData(null);
    setSeasonLoading(true);
    try {
      const data = await api.tvSeasonEpisodes(tmdbId, seasonNumber);
      seasonCacheRef.current.set(seasonNumber, data);
      setSeasonData(data);
    } catch (err: any) {
      setSeasonError(err?.message || "Failed to load episodes for this year.");
    } finally {
      setSeasonLoading(false);
    }
  };

  const handleSelectEpisode = async (ep: TvEpisodeSummary) => {
    const sNum = ep.season_number ?? selectedSeasonNum;
    if (sNum === null || sNum === undefined) return;
    const epNum = ep.episode_number;
    const cacheKey = `${sNum}:${epNum}`;

    setSelectedEpisodeNum(epNum);
    setShowExpanded(false);
    setEpisodeError(null);

    const memCached = episodeCacheRef.current.get(cacheKey);
    if (memCached) {
      setEpisodeDetail(memCached);
      setEpisodeLoading(false);
      return;
    }

    setEpisodeDetail(null);
    setEpisodeLoading(true);
    try {
      const detail = await api.tvEpisodeDetail(tmdbId, sNum, epNum);
      episodeCacheRef.current.set(cacheKey, detail);
      setEpisodeDetail(detail);
    } catch (err: any) {
      setEpisodeError(err?.message || "Failed to load episode details.");
    } finally {
      setEpisodeLoading(false);
    }
  };

  const handleRefreshEpisode = async () => {
    const sNum = episodeDetail?.season_number ?? selectedSeasonNum;
    const epNum = episodeDetail?.episode_number ?? selectedEpisodeNum;
    if (sNum === null || sNum === undefined || epNum === null || epNum === undefined) return;
    const cacheKey = `${sNum}:${epNum}`;
    setEpisodeError(null);
    setEpisodeLoading(true);
    try {
      const detail = await api.tvEpisodeDetail(tmdbId, sNum, epNum, true);
      episodeCacheRef.current.set(cacheKey, detail);
      setEpisodeDetail(detail);
    } catch (err: any) {
      setEpisodeError(err?.message || "Failed to refresh episode details.");
    } finally {
      setEpisodeLoading(false);
    }
  };

  const detailStillUrl = safeImageUrl(episodeDetail?.still_url);
  const distinctSpoilerRecap =
    episodeDetail?.expanded_description?.trim() &&
    episodeDetail.expanded_description.trim() !== (episodeDetail.summary || "").trim()
      ? episodeDetail.expanded_description.trim()
      : "";
  const funnyLines = episodeDetail?.funny_lines ?? [];
  const futureReferences = episodeDetail?.future_references ?? [];
  const contradictions = episodeDetail?.contradictions ?? [];
  const productionNotes = (episodeDetail?.production_notes || "").trim();
  const hasExpandedContent = Boolean(
    distinctSpoilerRecap ||
      funnyLines.length > 0 ||
      futureReferences.length > 0 ||
      contradictions.length > 0 ||
      productionNotes
  );

  useEffect(() => {
    if (selectedEpisodeNum === null) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setSelectedEpisodeNum(null);
      }
    };
    window.addEventListener("keydown", handleKeyDown, true);
    return () => {
      window.removeEventListener("keydown", handleKeyDown, true);
    };
  }, [selectedEpisodeNum]);

  const closeEpisodePopup = () => {
    setSelectedEpisodeNum(null);
  };

  const episodePopupNode =
    selectedEpisodeNum !== null ? (
      <div
        className="episode-popup-overlay"
        onClick={(e) => {
          e.stopPropagation();
          closeEpisodePopup();
        }}
      >
        <div
          className="episode-popup-dialog"
          role="dialog"
          aria-modal="true"
          aria-label={episodeDetail ? `${episodeDetail.name} details` : "Episode details"}
          aria-live="polite"
          onClick={(e) => e.stopPropagation()}
        >
          <div className="episode-popup-topbar">
            <span className="episode-popup-kicker">{showTitle}</span>
            <div className="episode-popup-actions">
              <button
                type="button"
                className="icon-button episode-popup-refresh-btn"
                onClick={handleRefreshEpisode}
                disabled={episodeLoading}
                aria-label="Refresh episode details"
                title="Re-fetch and update saved episode guide"
              >
                ↻ Refresh
              </button>
              <button
                type="button"
                className="icon-button episode-popup-close-btn"
                onClick={closeEpisodePopup}
                aria-label="Close episode details"
              >
                × Close
              </button>
            </div>
          </div>
          {episodeLoading ? (
            <p className="episodes-status-msg">Loading episode summary, easter eggs &amp; full cast…</p>
          ) : episodeError ? (
            <p className="episodes-error-msg">{episodeError}</p>
          ) : episodeDetail ? (
            <>
              <div className="episode-detail-header">
                {detailStillUrl ? (
                  <img
                    className="episode-detail-still"
                    src={detailStillUrl}
                    alt={`${episodeDetail.name} cover`}
                  />
                ) : null}
                <div className="episode-detail-title-block">
                  <div className="episode-detail-badges">
                    <span className="episode-detail-code">
                      {formatCode(episodeDetail.season_number, episodeDetail.episode_number)}
                    </span>
                    {episodeDetail.cached ? (
                      <span className="episode-cached-badge" title="Loaded instantly from saved database">
                        ⚡ Saved in DB
                      </span>
                    ) : null}
                  </div>
                  <h5 className="episode-detail-title">{episodeDetail.name}</h5>
                  <div className="episode-detail-meta">
                    {episodeDetail.air_date ? <span>Aired: {episodeDetail.air_date}</span> : null}
                    {episodeDetail.runtime ? <span>{episodeDetail.runtime} min</span> : null}
                    {episodeDetail.vote_average ? <span>★ {episodeDetail.vote_average.toFixed(1)}</span> : null}
                  </div>
                </div>
              </div>

              <div className="episode-detail-section">
                <h6>Summary</h6>
                <p className="episode-summary-text">{episodeDetail.summary}</p>
                {hasExpandedContent ? (
                  <div className="episode-expanded-controls">
                    <button
                      type="button"
                      className="pill-button secondary episode-expand-btn"
                      aria-expanded={showExpanded}
                      onClick={() => setShowExpanded((prev) => !prev)}
                    >
                      {showExpanded ? "Hide Expanded Description" : "Show Expanded Description & Deep Dive"}
                    </button>
                    {showExpanded ? (
                      <div className="episode-expanded-box">
                        {distinctSpoilerRecap ? (
                          <div className="episode-deepdive-block">
                            <div className="episode-deepdive-heading">Full Spoiler Recap</div>
                            {distinctSpoilerRecap.split(/\n{2,}/).map((para, idx) => (
                              <p key={idx}>{para}</p>
                            ))}
                          </div>
                        ) : null}

                        {funnyLines.length > 0 ? (
                          <div className="episode-deepdive-block">
                            <div className="episode-deepdive-heading">Funny &amp; Memorable Lines</div>
                            <ul className="episode-quotes-list">
                              {funnyLines.map((line, idx) => (
                                <li key={idx}>{line}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {futureReferences.length > 0 ? (
                          <div className="episode-deepdive-block">
                            <div className="episode-deepdive-heading">Callbacks &amp; Future Episode References</div>
                            <ul className="episode-deepdive-list">
                              {futureReferences.map((refItem, idx) => (
                                <li key={idx}>{refItem}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {contradictions.length > 0 ? (
                          <div className="episode-deepdive-block">
                            <div className="episode-deepdive-heading">Continuity Goofs &amp; Contradictions</div>
                            <ul className="episode-deepdive-list">
                              {contradictions.map((item, idx) => (
                                <li key={idx}>{item}</li>
                              ))}
                            </ul>
                          </div>
                        ) : null}

                        {productionNotes ? (
                          <div className="episode-deepdive-block">
                            <div className="episode-deepdive-heading">Credits &amp; Behind the Scenes</div>
                            {productionNotes.split(/\n{2,}/).map((para, idx) => (
                              <p key={idx}>{para}</p>
                            ))}
                          </div>
                        ) : null}

                        {!episodeDetail.ai_enriched ? (
                          <p className="episode-ai-hint">
                            Tip: Enable <code>GEMINI_API_KEY</code> and <code>ENABLE_AI_CALLS=true</code> in your server config, then click <strong>↻ Refresh</strong> for AI-searched funny lines, future callbacks, and continuity contradictions.
                          </p>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>

              <div className="episode-detail-section">
                <h6>Easter Eggs &amp; Trivia</h6>
                {episodeDetail.easter_eggs.length > 0 ? (
                  <ul className="episode-easter-eggs">
                    {episodeDetail.easter_eggs.map((egg, idx) => (
                      <li key={idx}>{egg}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="episodes-status-msg">No easter eggs recorded for this episode yet.</p>
                )}
              </div>

              <div className="episode-detail-section">
                <h6>Guest Actors ({episodeDetail.guest_stars.length})</h6>
                {episodeDetail.guest_stars.length > 0 ? (
                  <CastAvatarGrid members={episodeDetail.guest_stars} />
                ) : (
                  <p className="episodes-status-msg">No guest actors credited for this episode.</p>
                )}
              </div>

              <div className="episode-detail-section">
                <h6>Main Cast ({episodeDetail.cast.length})</h6>
                {episodeDetail.cast.length > 0 ? (
                  <CastAvatarGrid members={episodeDetail.cast} />
                ) : (
                  <p className="episodes-status-msg">No main cast credits listed.</p>
                )}
              </div>
            </>
          ) : null}
        </div>
      </div>
    ) : null;

  return (
    <section className="panel episodes-viewer" aria-label={`${showTitle} Episodes Viewer`}>
      <div className="episodes-viewer-header">
        <div>
          <h4 style={{ margin: 0 }}>Episodes Guide</h4>
          <p className="episodes-viewer-subtitle">
            Select a year to browse episodes, covers, summaries, easter eggs, and full guest cast.
          </p>
        </div>
      </div>

      {seasonsLoading && seasons.length === 0 ? (
        <p className="episodes-status-msg">Loading seasons…</p>
      ) : seasonsError ? (
        <p className="episodes-error-msg">{seasonsError}</p>
      ) : seasons.length === 0 ? (
        <p className="episodes-status-msg">No season or episode data available yet.</p>
      ) : (
        <div className="episodes-year-pills" role="tablist" aria-label="Select year or season">
          {seasons.map((season) => {
            const isSelected = selectedSeasonNum === season.season_number;
            const yearLabel =
              season.season_number === 0
                ? season.year
                  ? `Specials (${season.year})`
                  : "Specials"
                : season.year || season.name;
            const subLabel =
              season.season_number === 0
                ? `${season.episode_count} ep`
                : season.year
                ? `S${season.season_number}`
                : `${season.episode_count} ep`;

            return (
              <button
                key={season.season_number}
                type="button"
                role="tab"
                aria-selected={isSelected}
                className={`episodes-year-pill ${isSelected ? "active" : ""}`}
                onClick={() => handleSelectSeason(season.season_number)}
              >
                <span className="episodes-year-main">{yearLabel}</span>
                <span className="episodes-year-sub">{subLabel}</span>
              </button>
            );
          })}
        </div>
      )}

      {selectedSeasonNum !== null && (
        <div className="episodes-season-stage">
          {seasonLoading ? (
            <p className="episodes-status-msg">Loading episodes…</p>
          ) : seasonError ? (
            <p className="episodes-error-msg">{seasonError}</p>
          ) : seasonData && seasonData.episodes.length > 0 ? (
            <>
              <div className="episodes-season-meta">
                <strong>
                  {seasonData.name}
                  {seasonData.year ? ` (${seasonData.year})` : ""}
                </strong>
                <span>{seasonData.episodes.length} episodes</span>
              </div>

              <div className="episodes-grid">
                {seasonData.episodes.map((ep) => {
                  const isActive =
                    selectedEpisodeNum === ep.episode_number &&
                    selectedSeasonNum === (ep.season_number ?? selectedSeasonNum);
                  const stillUrl = safeImageUrl(ep.still_url);
                  const code = formatCode(ep.season_number ?? selectedSeasonNum, ep.episode_number);

                  return (
                    <button
                      key={`${ep.season_number}-${ep.episode_number}`}
                      type="button"
                      className={`episode-card ${isActive ? "active" : ""}`}
                      onClick={() => handleSelectEpisode(ep)}
                    >
                      <div className="episode-still-wrapper">
                        {stillUrl ? (
                          <img src={stillUrl} alt={`${ep.name} cover`} loading="lazy" />
                        ) : (
                          <div className="episode-still-placeholder">{code}</div>
                        )}
                        <span className="episode-code-badge">{code}</span>
                      </div>
                      <div className="episode-card-body">
                        <div className="episode-card-title">{ep.name}</div>
                        <div className="episode-card-meta">
                          {ep.air_date ? <span>{ep.air_date}</span> : null}
                          {ep.runtime ? <span>{ep.runtime}m</span> : null}
                          {ep.vote_average ? <span>★ {ep.vote_average.toFixed(1)}</span> : null}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            </>
          ) : seasonData ? (
            <p className="episodes-status-msg">No episodes listed for this season.</p>
          ) : null}
        </div>
      )}

      {episodePopupNode
        ? typeof document !== "undefined"
          ? createPortal(episodePopupNode, document.body)
          : episodePopupNode
        : null}
    </section>
  );
}
