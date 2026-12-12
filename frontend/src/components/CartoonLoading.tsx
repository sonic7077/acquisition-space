export default function CartoonLoading({
  text = "加载中，请稍等…",
  compact = false,
  floating = false,
}: {
  text?: string;
  compact?: boolean;
  floating?: boolean;
}) {
  return (
    <div
      className={
        "cartoon-loading" +
        (compact ? " cartoon-loading-compact" : " cartoon-loading-page") +
        (floating ? " cartoon-loading-floating" : "")
      }
      role="status"
      aria-live="polite"
    >
      <div className="cartoon-track" aria-hidden="true">
        <span className="cartoon-sun" />
        <span className="cartoon-cloud cartoon-cloud-1" />
        <span className="cartoon-cloud cartoon-cloud-2" />
        <span className="cartoon-hill cartoon-hill-1" />
        <span className="cartoon-hill cartoon-hill-2" />
        <span className="cartoon-ground" />
        <span className="cartoon-paw cartoon-paw-1" />
        <span className="cartoon-paw cartoon-paw-2" />
        <span className="cartoon-paw cartoon-paw-3" />
        <div className="cartoon-walker">
          <svg
            className="cartoon-pet"
            viewBox="0 0 128 96"
            width={compact ? 48 : 164}
            height={compact ? 36 : 123}
            shapeRendering="geometricPrecision"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
          >
            {/* Soft ground shadow */}
            <ellipse cx="64" cy="86" rx="34" ry="5" fill="#D97706" opacity="0.16" />
            {/* Fluffy wagging tail */}
            <path
              className="pet-tail"
              d="M28 50C14 44 12 28 22 24C28 22 32 30 30 40"
              stroke="#F59E0B"
              strokeWidth="9"
              strokeLinecap="round"
            />
            <path
              className="pet-tail"
              d="M25 46C17 42 16 32 22 28"
              stroke="#FDE68A"
              strokeWidth="3.5"
              strokeLinecap="round"
            />
            {/* Back legs */}
            <g className="pet-leg pet-leg-bl">
              <path d="M40 66L36 83" stroke="#D97706" strokeWidth="8" strokeLinecap="round" />
              <ellipse cx="36" cy="84" rx="5" ry="3" fill="#FFFBEB" />
            </g>
            <g className="pet-leg pet-leg-br">
              <path d="M52 66L56 83" stroke="#B45309" strokeWidth="8" strokeLinecap="round" />
              <ellipse cx="56" cy="84" rx="5" ry="3" fill="#FFFBEB" />
            </g>
            {/* Body */}
            <rect x="28" y="38" width="56" height="32" rx="16" fill="#FBBF24" />
            <ellipse cx="58" cy="60" rx="20" ry="10" fill="#FEF3C7" />
            {/* Cute collar + golden bell */}
            <path d="M72 44C77 49 82 52 88 50" stroke="#EF4444" strokeWidth="4.5" strokeLinecap="round" />
            <circle cx="83" cy="53" r="4" fill="#FDE047" stroke="#D97706" strokeWidth="1.5" />
            <circle cx="83" cy="53.6" r="1.2" fill="#B45309" />
            {/* Front legs */}
            <g className="pet-leg pet-leg-fl">
              <path d="M70 66L66 83" stroke="#D97706" strokeWidth="8" strokeLinecap="round" />
              <ellipse cx="66" cy="84" rx="5" ry="3" fill="#FFFBEB" />
            </g>
            <g className="pet-leg pet-leg-fr">
              <path d="M80 66L86 83" stroke="#B45309" strokeWidth="8" strokeLinecap="round" />
              <ellipse cx="86" cy="84" rx="5" ry="3" fill="#FFFBEB" />
            </g>
            {/* Cute Shiba / Kitty head */}
            <circle cx="92" cy="38" r="22" fill="#FBBF24" />
            {/* Ears */}
            <path d="M76 24L80 8L90 20Z" fill="#F59E0B" />
            <path d="M80.5 21L82 13.5L87 19.5Z" fill="#FDE68A" />
            <path d="M96 20L106 8L110 24Z" fill="#F59E0B" />
            <path d="M99 19.5L104.5 13.5L106.5 21Z" fill="#FDE68A" />
            {/* Face & cheeks */}
            <ellipse cx="95" cy="44" rx="15" ry="11" fill="#FFFBEB" />
            {/* Expressive eyes with sparkle */}
            <circle cx="87" cy="36" r="3.2" fill="#1E293B" />
            <circle cx="88" cy="34.8" r="1.1" fill="#FFFFFF" />
            <circle cx="102" cy="36" r="3.2" fill="#1E293B" />
            <circle cx="103" cy="34.8" r="1.1" fill="#FFFFFF" />
            {/* Rosy cheeks */}
            <ellipse cx="81" cy="43" rx="4.2" ry="2.8" fill="#FDA4AF" opacity="0.72" />
            <ellipse cx="107" cy="43" rx="4.2" ry="2.8" fill="#FDA4AF" opacity="0.72" />
            {/* Nose & happy smile */}
            <ellipse cx="95" cy="41.4" rx="3.2" ry="2.2" fill="#1E293B" />
            <path d="M91 45.6Q95 49.4 99 45.6" stroke="#1E293B" strokeWidth="2.4" strokeLinecap="round" />
            <path d="M95 43.4V46.6" stroke="#1E293B" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </div>
      </div>
      <div className="cartoon-loading-copy">
        <span className="cartoon-loading-text">{text}</span>
        {!compact && <small className="cartoon-loading-sub">小柴正在快马加鞭拉取数据…</small>}
      </div>
    </div>
  );
}
