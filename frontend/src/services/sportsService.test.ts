import { describe, expect, it } from "vitest";
import { smallLogo } from "./sportsService";

describe("smallLogo", () => {
  it("rewrites ESPN 500px team logo URLs to the 64px combiner endpoint", () => {
    expect(smallLogo("https://a.espncdn.com/i/teamlogos/nfl/500/sf.png")).toBe(
      "https://a.espncdn.com/combiner/i?img=/i/teamlogos/nfl/500/sf.png&w=64&h=64"
    );
    expect(smallLogo("https://a.espncdn.com/i/teamlogos/nba/500/lal.png", 48)).toBe(
      "https://a.espncdn.com/combiner/i?img=/i/teamlogos/nba/500/lal.png&w=48&h=48"
    );
  });

  it("passes non-ESPN or empty URLs through unchanged", () => {
    expect(smallLogo("https://example.com/logo.png")).toBe("https://example.com/logo.png");
    expect(smallLogo("")).toBe("");
    expect(smallLogo(undefined)).toBeUndefined();
    expect(smallLogo(null)).toBeUndefined();
  });
});
