import type { Metadata } from "next";
import type { ReactNode } from "react";
import { SiteHeader } from "@/components/layout/SiteHeader";
import { SiteFooter } from "@/components/layout/SiteFooter";
import { siteConfig } from "@/lib/site-config";
import { Providers } from "./providers";
import "./globals.css";

export const metadata: Metadata = {
  title: {
    default: "Миц Мебель — мебель для вашего дома",
    template: "%s | Миц Мебель",
  },
  description:
    "Кухни, диваны, шкафы и мебель для спальни. Подбор по модели, цене, размерам и фотографии.",
};
export default function RootLayout({ children }: { children: ReactNode }) {
  const config = siteConfig();
  return (
    <html lang="ru" data-scroll-behavior="smooth">
      <body>
        <Providers>
          <a href="#main" className="skip-link">
            Перейти к содержимому
          </a>
          <SiteHeader
            managerUrl={config.managerUrl}
            address={config.address}
            hours={config.hours}
          />
          <main id="main">{children}</main>
          <SiteFooter
            managerUrl={config.managerUrl}
            address={config.address}
            hours={config.hours}
          />
        </Providers>
      </body>
    </html>
  );
}
