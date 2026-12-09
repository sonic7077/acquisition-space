export default function CartoonLoading({
  text = "加载中，请稍等…",
  compact = false,
}: {
  text?: string;
  compact?: boolean;
}) {
  return (
    <div
      className={"cartoon-loading" + (compact ? " cartoon-loading-compact" : "")}
      role="status"
      aria-live="polite"
    >
      <div className="cartoon-track" aria-hidden="true">
        <span className="cartoon-cloud cartoon-cloud-1" />
        <span className="cartoon-cloud cartoon-cloud-2" />
        <span className="cartoon-ground" />
        <span className="cartoon-paw cartoon-paw-1" />
        <span className="cartoon-paw cartoon-paw-2" />
        <span className="cartoon-paw cartoon-paw-3" />
        <div className="cartoon-walker">
          <svg
            className="cartoon-pet"
            viewBox="0 0 64 48"
            width={compact ? 46 : 62}
            height={compact ? 34 : 46}
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
          >
            {/* Fluffy wagging tail */}
            <path
              className="pet-tail"
              d="M14 25C7 22 6 14 11 12C14 11 16 15 15 20"
              stroke="#F59E0B"
              strokeWidth="4.5"
              strokeLinecap="round"
            />
            {/* Back legs */}
            <path className="pet-leg-a" d="M20 33L18 42" stroke="#D97706" strokeWidth="4" strokeLinecap="round" />
            <path className="pet-leg-b" d="M26 33L28 42" stroke="#B45309" strokeWidth="4" strokeLinecap="round" />
            {/* Body */}
            <rect x="14" y="19" width="28" height="16" rx="8" fill="#FBBF24" />
            <ellipse cx="29" cy="30" rx="10" ry="5" fill="#FEF3C7" />
            {/* Front legs */}
            <path className="pet-leg-b" d="M35 33L33 42" stroke="#D97706" strokeWidth="4" strokeLinecap="round" />
            <path className="pet-leg-a" d="M40 33L43 42" stroke="#B45309" strokeWidth="4" strokeLinecap="round" />
            {/* Cute Shiba / Kitty head */}
            <circle cx="46" cy="19" r="11" fill="#FBBF24" />
            {/* Ears */}
            <path d="M38 12L40 4L45 10Z" fill="#F59E0B" />
            <path d="M40.3 10.5L41 6.7L43.5 9.8Z" fill="#FDE68A" />
            <path d="M48 10L53 4L55 12Z" fill="#F59E0B" />
            <path d="M49.5 9.8L52.3 6.7L53.2 10.5Z" fill="#FDE68A" />
            {/* Face & cheeks */}
            <ellipse cx="47.5" cy="22" rx="7.5" ry="5.5" fill="#FFFBEB" />
            <circle cx="43.5" cy="18" r="1.5" fill="#1E293B" />
            <circle cx="51" cy="18" r="1.5" fill="#1E293B" />
            <circle cx="40.5" cy="21.5" r="2" fill="#FDA4AF" opacity="0.7" />
            <circle cx="53.5" cy="21.5" r="2" fill="#FDA4AF" opacity="0.7" />
            <ellipse cx="47.5" cy="20.7" rx="1.6" ry="1.1" fill="#1E293B" />
            <path d="M45.5 22.8Q47.5 24.6 49.5 22.8" stroke="#1E293B" strokeWidth="1.3" strokeLinecap="round" />
          </svg>
        </div>
      </div>
      <span className="cartoon-loading-text">{text}</span>
    </div>
  );
}
