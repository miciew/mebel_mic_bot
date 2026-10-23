import { Skeletons } from "@/components/ui/Skeletons";
export default function Loading() {
  return (
    <div className="container page-content">
      <p role="status">Загружаем товар…</p>
      <Skeletons count={2} />
    </div>
  );
}
