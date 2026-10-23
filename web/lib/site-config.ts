import "server-only";

export function siteConfig() {
  const phone = (process.env.SITE_MANAGER_PHONE ?? "").replace(/\D/g, "");
  const origin = process.env.SITE_URL;
  return {
    managerUrl:
      process.env.SITE_WHATSAPP_URL ||
      (phone ? `https://wa.me/${phone}` : undefined),
    telegramUrl: process.env.SITE_TELEGRAM_URL || undefined,
    instagramUrl: process.env.SITE_INSTAGRAM_URL || undefined,
    address: process.env.SITE_ADDRESS ?? "",
    hours: process.env.SITE_WORKING_HOURS ?? "",
    origin:
      origin && /^https?:\/\//.test(origin)
        ? origin.replace(/\/$/, "")
        : undefined,
  };
}
