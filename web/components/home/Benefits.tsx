import { Icon, type IconName } from "@/components/ui/Icon";
const benefits: { icon: IconName; title: string; text: string }[] = [
  {
    icon: "grid",
    title: "Большой каталог",
    text: "Мебель для разных комнат и интерьеров",
  },
  {
    icon: "search",
    title: "Умный поиск",
    text: "По модели, характеристикам и размерам",
  },
  {
    icon: "camera",
    title: "Поиск по фото",
    text: "Загрузите фото — найдём похожую мебель",
  },
  {
    icon: "chat",
    title: "Помощь менеджера",
    text: "Уточните наличие и детали выбранной модели",
  },
];
export function Benefits() {
  return (
    <section className="container benefits" aria-label="Возможности магазина">
      {benefits.map((item) => (
        <div key={item.title}>
          <Icon name={item.icon} />
          <div>
            <h3>{item.title}</h3>
            <p>{item.text}</p>
          </div>
        </div>
      ))}
    </section>
  );
}
