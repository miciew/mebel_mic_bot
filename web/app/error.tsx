"use client";
import { useRouter } from "next/navigation";
import { ErrorState } from "@/components/ui/ErrorState";
export default function ErrorPage({ reset }: { reset: () => void }) {
  const router = useRouter();
  return (
    <div className="container page-content">
      <h1>Не удалось загрузить страницу</h1>
      <ErrorState
        message="Сервис временно недоступен или товар требует уточнения. Попробуйте ещё раз."
        retry={() => {
          router.refresh();
          reset();
        }}
      />
    </div>
  );
}
