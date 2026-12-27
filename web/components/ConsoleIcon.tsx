const paths = {
  save: "M5 3h11l5 5v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM7 3v6h9V3m-9 18v-8h10v8",
  undo: "M9 5 3 11l6 6M3 11h12a6 6 0 0 1 6 6v2",
  reset: "M3 5v5h5M3.5 10A9 9 0 1 1 5 18M12 7v5l3 2",
  chip: "M7 4h10a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3ZM9 9h6v6H9zM9 1.5V4m6-2.5V4M9 20v2.5M15 20v2.5M1.5 9H4m-2.5 6H4m16-6h2.5M20 15h2.5",
  info: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5M12 8h.01",
  exit: "M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m6-13 5 5-5 5M9 12h12",
  minus: "M5 12h14",
  settings: "M3 6h4m4 0h10M3 12h11m4 0h3M3 18h6m4 0h8M7 4h4v4H7zM14 10h4v4h-4zM9 16h4v4H9z",
  users: "M15 20v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0M16 4a3 3 0 0 1 0 6m1 3a5 5 0 0 1 5 5v2",
  server: "M3 4h18v6H3z M3 14h18v6H3z M6 7h.1M6 17h.1M10 7h3m-3 10h3",
  database: "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0 M4 6v12c0 4 16 4 16 0V6M4 12c0 4 16 4 16 0",
  log: "M5 3h14v18H5zM9 8h6M9 12h6M9 16h3",
  version: "M3 4h10l8 8-9 9-9-9z M7 8a1 1 0 1 0 2 0 1 1 0 1 0-2 0",
  trial: "M5 3h14v4H5z M5 7v14h14V7 M8 14h2l2-4 2 7 1-3h2",
  overview: "M3 3h7v8H3z M14 3h7v5h-7z M3 15h7v6H3z M14 12h7v9h-7z",
  device: "m12 2 9 5v10l-9 5-9-5V7z M3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5",
  archive: "M3 5h7l2 3h9v12H3z M7 12h10m-10 4h7",
  monitor: "M2 12h5l3-9 4 18 3-9h5",
  inbox: "M3 13l3-9h12l3 9v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z M3 13h5l2 3h4l2-3h5 M9 8h6",
  repair: "M21 6a6 6 0 0 1-7 8l-7 7a3 3 0 0 1-4-4l7-7a6 6 0 0 1 8-7l-4 4 3 3z",
  search:
    "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5M7 11h2l1-3 2 5 1-2h1",
  alert: "M12 3c-4 0-7 3-7 8l-2 6h18l-2-6c0-5-3-8-7-8ZM10 20a2.5 2.5 0 0 0 4 0",
  code: "M7 7l-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  chart: "M3 3v18h18M8 16v-4m5 4V6m5 10V9",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  next: "m9 6 6 6-6 6",
  refresh: "M21 4v6h-6M3 20v-6h6M21 10A9 9 0 0 0 4 8m-1 6a9 9 0 0 0 17 2",
  time: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2",
  stack: "m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  check: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 5-6",
  plus: "M12 4v16M4 12h16",
  panel: "M3 4h18v16H3ZM9 4v16",
} as const;

export type IconName = keyof typeof paths;
export function ConsoleIcon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg
      aria-hidden
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={paths[name]} />
    </svg>
  );
}
