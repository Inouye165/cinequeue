interface SpoilerSafeArtworkProps {
  label?: string;
  sublabel?: string;
  variant?: "poster" | "still" | "backdrop" | "compact";
  className?: string;
}

export function SpoilerSafeArtwork({
  label,
  sublabel,
  variant = "poster",
  className = "",
}: SpoilerSafeArtworkProps) {
  return (
    <div
      className={`spoiler-safe-artwork spoiler-safe-artwork--${variant} ${className}`.trim()}
      role="img"
      aria-label={label ? `${label} — spoiler protected artwork` : "Spoiler protected artwork"}
    >
      <div className="spoiler-safe-artwork-inner">
        <span className="spoiler-shield-badge" aria-hidden="true">
          <svg
            width={variant === "compact" ? 16 : 22}
            height={variant === "compact" ? 16 : 22}
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
          </svg>
        </span>
        {label ? <span className="spoiler-safe-artwork-label">{label}</span> : null}
        {sublabel ? <span className="spoiler-safe-artwork-sublabel">{sublabel}</span> : null}
      </div>
    </div>
  );
}
