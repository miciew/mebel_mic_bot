import { EmptyState } from "@/components/ui/EmptyState";
export default function NotFound() {
  return (
    <div className="container page-content">
      <EmptyState title="Страница не найдена" href="/catalog" />
    </div>
  );
}
