import type { SVGProps } from "react";

const paths = {
  telegram: "m3 10 18-7-4 18-6-5-4 3 1-6 10-7-9 9-6-5Z",
  instagram:
    "M7 3h10a4 4 0 0 1 4 4v10a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4V7a4 4 0 0 1 4-4Z M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z M17.5 6.5h.01",
  whatsapp:
    "M21 11.5a9 9 0 0 1-13 8L3 21l1.5-5a9 9 0 1 1 16.5-4.5Z M8 7l2 3-1 1 3 3 1-1 3 2-1 2C11 17 7 13 7 9l1-2Z",
  phone: "M7 3 3 5c-1 6 10 17 16 16l2-4-5-3-2 2-6-6 2-2-3-5Z",
  settings:
    "m10 2-1 3-3 1-3-1-2 4 2 2v3l-2 2 2 4 3-1 3 1 1 3h4l1-3 3-1 3 1 2-4-2-2v-3l2-2-2-4-3 1-3-1-1-3h-4Z M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  headset:
    "M3 13v-1a9 9 0 0 1 18 0v5c0 3-3 5-7 5M3 12h4v7H3v-7Zm14 0h4v7h-4v-7Z",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  heart:
    "M20.8 4.6a5.4 5.4 0 0 0-7.6 0L12 5.8l-1.2-1.2a5.4 5.4 0 0 0-7.6 7.6L12 21l8.8-8.8a5.4 5.4 0 0 0 0-7.6Z",
  camera:
    "M8 5l2-2h4l2 2h4a2 2 0 0 1 2 2v12H2V7a2 2 0 0 1 2-2h4Z M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  search: "M21 21l-5-5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z",
  menu: "M3 6h18M3 12h18M3 18h18",
  close: "m6 6 12 12M6 18 18 6",
  filters: "M3 6h5m4 0h9M3 12h11m4 0h3M3 18h3m4 0h11M8 3v6m6 0v6m-8 0v6",
  sofa: "M4 11V7a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3v4M5 20v-2m14 2v-2M4 10a2 2 0 0 1 2 2v2h12v-2a2 2 0 0 1 4 0v6H2v-6a2 2 0 0 1 2-2Z",
  dimensions: "M4 4h6M4 4v6m0-6 6 6m10 10h-6m6 0v-6m0 6-6-6M14 4h6v6M4 14v6h6",
  grid: "M3 3h7v7H3V3Zm11 0h7v7h-7V3ZM3 14h7v7H3v-7Zm11 0h7v7h-7v-7Z",
  chat: "M21 11a9 9 0 0 1-9 9H3l2-4a9 9 0 1 1 16-5Z M8 10h8m-8 4h5",
  pin: "M19 9c0 5-7 12-7 12S5 14 5 9a7 7 0 1 1 14 0Z M14 9a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  clock: "M12 7v5l3 2M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  chevron: "m6 9 6 6 6-6",
  image: "M3 3h18v18H3V3Zm0 14 6-6 5 5 3-3 4 4M16 7h.01",
  play: "m8 4 12 8-12 8V4Z",
} as const;
export type IconName = keyof typeof paths;
export function Icon({
  name,
  ...props
}: SVGProps<SVGSVGElement> & { name: IconName }) {
  return (
    <svg
      width="24"
      height="24"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d={paths[name]} />
    </svg>
  );
}
