import { Icon, type IconName } from "@/components/ui/Icon";
const benefits: { icon: IconName; title: string; text: string }[] = [
  {
    icon: "sofa",
    title: "Большой каталог",
    text: "Мебель для разных комнат и интерьеров",
  },
  {
    icon: "settings",
    title: "Умный подбор",
    text: "По параметрам, размерам и бюджету",
  },
  {
    icon: "camera",
    title: "Поиск по фото",
    text: "Загрузите фото — найдём похожую мебель",
  },
  {
    icon: "headset",
    title: "Помощь менеджера",
    text: "Уточните наличие и детали выбранной модели",
  },
];
export function Benefits() {
  return (
    <section className="container benefits" aria-label="Возможности магазина">
      {benefits.map((item) => (
        <div key={item.title}>
          <span className="benefit-icon">
            <Icon name={item.icon} />
          </span>
          <div>
            <h3>{item.title}</h3>
            <p>{item.text}</p>
          </div>
        </div>
      ))}
    </section>
  );
}
