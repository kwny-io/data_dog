import { useId } from "react";

export function Logo({ compact = false }: { compact?: boolean }) {
  const id = useId();
  return (
    <span className="dd-logo">
      <svg width="37" height="37" viewBox="0 0 40 40" aria-hidden="true">
        <defs>
          <linearGradient id={id} x1="0" y1="0" x2="0.85" y2="1">
            <stop stopColor="#d9cfff" /><stop offset=".45" stopColor="#9980ff" />
            <stop offset="1" stopColor="#6645eb" />
          </linearGradient>
        </defs>
        <path fill={`url(#${id})`} d="M4 4h15a16 16 0 0 1 0 32H4l7-8h8a8 8 0 1 0 0-16h-8z" />
        <path fill="#a996ff" d="M4 9l9.6 11L4 31h8l9.6-11L12 9z" />
        <path fill="#e2dcff" d="M4 9h8l9.6 11h-8z" />
      </svg>
      {!compact && <span>Data Dog</span>}
    </span>
  );
}
