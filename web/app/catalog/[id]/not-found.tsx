import { EmptyState } from "@/components/ui/EmptyState";
export default function NotFound() {
  return (
    <div className="container page-content">
      <EmptyState
        title="Товар больше недоступен"
        description="Он мог быть удалён из каталога. Посмотрите другие варианты."
        href="/catalog"
      />
    </div>
  );
}
