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

export function formatProductCount(count: number) {
  const form = new Intl.PluralRules("ru-RU").select(count);
  return `${count} ${form === "one" ? "товар" : form === "few" ? "товара" : "товаров"}`;
}
