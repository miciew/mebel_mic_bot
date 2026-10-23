export function formatPrice(price: number | null) {
  return price === null
    ? "Цену уточнит менеджер"
    : new Intl.NumberFormat("ru-RU", {
        style: "currency",
        currency: "RUB",
        maximumFractionDigits: 0,
      }).format(price);
}
export function productHref(id: string) {
  return `/catalog/${encodeURIComponent(id)}`;
}
