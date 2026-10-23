import type { MetadataRoute } from "next";
import { siteConfig } from "@/lib/site-config";
export default function sitemap(): MetadataRoute.Sitemap {
  const { origin } = siteConfig();
  return origin ? [{ url: origin }, { url: `${origin}/catalog` }] : [];
}
