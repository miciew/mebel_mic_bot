import type { Metadata } from "next";
import { getProducts } from "@/lib/api/products";
import { navigationCategories } from "@/lib/navigation-categories";
import { siteConfig } from "@/lib/site-config";
import { Hero } from "@/components/home/Hero";
import { Categories } from "@/components/home/Categories";
import { Hits } from "@/components/home/Hits";
import { Benefits } from "@/components/home/Benefits";
import { HelpSection } from "@/components/home/HelpSection";
import { ContactCTA } from "@/components/home/ContactCTA";

export const dynamic = "force-dynamic";
export function generateMetadata(): Metadata {
  const { origin } = siteConfig();
  return { alternates: origin ? { canonical: origin } : undefined };
}
export default async function HomePage() {
  const [categories, hits] = await Promise.all([
    navigationCategories(),
    getProducts({ hit: true, limit: 4 }).catch(() => null),
  ]);
  const config = siteConfig();
  return (
    <>
      <Hero />
      <Categories items={categories} />
      <Benefits />
      <Hits items={hits?.items ?? []} />
      <HelpSection />
      <ContactCTA
        managerUrl={config.managerUrl}
        address={config.address}
        hours={config.hours}
      />
    </>
  );
}
