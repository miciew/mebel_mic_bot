import type { Metadata } from "next";
import { FavoritesView } from "@/features/favorites/FavoritesView";
export const metadata: Metadata = {
  title: "Избранное",
  robots: { index: false, follow: false },
};
export default function FavoritesPage() {
  return (
    <div className="container page-content">
      <div className="page-heading">
        <span className="eyebrow">Ваш личный выбор</span>
        <h1>Избранное</h1>
        <p>Сохраняйте то, что понравилось. К выбору всегда можно вернуться.</p>
      </div>
      <FavoritesView />
    </div>
  );
}
