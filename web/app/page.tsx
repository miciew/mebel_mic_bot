import type { Metadata } from "next";
import { getProducts } from "@/lib/api/products";
import { getCategories } from "@/lib/api/filters";
import { siteConfig } from "@/lib/site-config";
import { Hero } from "@/components/home/Hero";
import { Categories } from "@/components/home/Categories";
import { Hits } from "@/components/home/Hits";
import { HelpSection } from "@/components/home/HelpSection";
import { ContactCTA } from "@/components/home/ContactCTA";

export const dynamic = "force-dynamic";
export function generateMetadata(): Metadata {
  const { origin } = siteConfig();
  return { alternates: origin ? { canonical: origin } : undefined };
}
export default async function HomePage() {
  const [categories, hits, selection] = await Promise.all([
    getCategories().catch(() => []),
    getProducts({ hit: true, limit: 4 }).catch(() => null),
    getProducts({ limit: 1 }).catch(() => null),
  ]);
  return (
    <>
      <Hero product={hits?.items[0] ?? selection?.items[0]} />
      <Categories items={categories} />
      <Hits items={hits?.items ?? []} />
      <HelpSection />
      <ContactCTA managerUrl={siteConfig().managerUrl} />
    </>
  );
}
