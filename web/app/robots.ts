import type { MetadataRoute } from "next";
import { siteConfig } from "@/lib/site-config";
export default function robots(): MetadataRoute.Robots {
  const { origin } = siteConfig();
  return {
    rules: {
      userAgent: "*",
      allow: "/",
      disallow: ["/favorites", "/catalog?q=", "/catalog?mode=photo"],
    },
    sitemap: origin ? `${origin}/sitemap.xml` : undefined,
  };
}
