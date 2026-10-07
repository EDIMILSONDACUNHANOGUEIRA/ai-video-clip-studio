import type { CSSProperties } from "react";
const paths: Record<string, string> = {
  spark: "m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5L12 3Z",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  plus: "M12 5v14M5 12h14",
  upload: "M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5",
  film: "M3 4h18v16H3zM7 4v16M17 4v16M3 9h4m-4 6h4m10-6h4m-4 6h4",
  play: "m8 4 13 8-13 8V4Z",
  edit: "m15 4 5 5M4 20l4-1L21 6l-5-5L3 14l1 6Z",
  download: "M12 3v13m-5-5 5 5 5-5M4 17v4h16v-4",
  close: "m6 6 12 12M6 18 18 6",
  check: "m4 12 5 5L20 6",
  lock: "M6 10h12v11H6zM8 10V6a4 4 0 0 1 8 0v4",
  clock: "M12 8v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  settings: "M4 7h16M4 17h16M8 4v6m8 4v6",
};
export function Icon({ name, size = 20, style }: { name: string; size?: number; style?: CSSProperties }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={style}><path d={paths[name] || paths.spark} /></svg>;
}
