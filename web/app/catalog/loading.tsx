import { Skeletons } from "@/components/ui/Skeletons";
export default function Loading() {
  return (
    <div className="container page-content">
      <h1>Каталог мебели</h1>
      <Skeletons />
    </div>
  );
}
