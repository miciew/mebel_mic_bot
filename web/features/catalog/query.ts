import { dimensionAxes, type CatalogParams, type Sort } from "@/types/api";

export const textFilterKeys = [
  "category",
  "subcategory",
  "color",
  "material",
  "mechanism",
  "style",
  "room",
  "factory",
] as const;
export const numericFilterKeys = [
  "min_price",
  "max_price",
  ...dimensionAxes,
  ...dimensionAxes.map((axis) => `min_${axis}` as const),
  ...dimensionAxes.map((axis) => `max_${axis}` as const),
] as const;
export const sorts: Record<Sort, string> = {
  default: "Рекомендуемые",
  price_asc: "Сначала дешевле",
  price_desc: "Сначала дороже",
  name_asc: "По названию",
};
const labels: Record<string, string> = {
  category: "Категория",
  subcategory: "Тип",
  color: "Цвет",
  material: "Материал",
  mechanism: "Механизм",
  style: "Стиль",
  room: "Комната",
  factory: "Фабрика",
  min_price: "Цена от",
  max_price: "Цена до",
  length_cm: "Длина",
  width_cm: "Ширина",
  height_cm: "Высота",
  depth_cm: "Глубина",
  name: "Модель",
  ids: "Артикулы",
  sub_category: "Тип",
};
export function filterCaption(key: string, value: string | number | boolean) {
  if (key === "photo") return "По фотографии";
  if (key === "hit") return value ? "Хиты продаж" : "Обычная коллекция";
  const axis = key.replace(/^(min_|max_)/, "");
  const label =
    labels[key] ??
    `${labels[axis] ?? "Размер"} ${key.startsWith("min_") ? "от" : "до"}`;
  return `${label}: ${value}${key.endsWith("_cm") ? " см" : key.endsWith("price") ? " ₽" : ""}`;
}
export function queryCaptions(query: Record<string, unknown>): string[] {
  const visibleKeys = new Set([
    ...Object.keys(labels),
    "photo",
    ...numericFilterKeys,
  ]);
  return Object.entries(query).flatMap(([key, value]) => {
    if (!visibleKeys.has(key)) return [];
    if (
      typeof value === "string" ||
      typeof value === "number" ||
      typeof value === "boolean"
    )
      return [filterCaption(key, value)];
    if (Array.isArray(value) && value.every((part) => typeof part === "string"))
      return [filterCaption(key, value.join(", "))];
    return [];
  });
}

export function parseCatalogSearchParams(
  params: URLSearchParams,
): CatalogParams {
  const result: CatalogParams = {};
  for (const key of textFilterKeys) {
    const value = params.get(key)?.trim();
    if (value) result[key] = value;
  }
  for (const key of numericFilterKeys) {
    const value = params.get(key);
    if (value === null || value === "") continue;
    const number = Number(value);
    if (
      !Number.isFinite(number) ||
      number < 0 ||
      (key.endsWith("_cm") && number === 0)
    ) {
      throw new Error("Проверьте числовые значения фильтров.");
    }
    result[key] = number;
  }
  for (const field of ["price", ...dimensionAxes]) {
    const min = params.get(`min_${field}`),
      max = params.get(`max_${field}`);
    if (min && max && Number(min) > Number(max))
      throw new Error("Граница «от» не должна превышать «до».");
  }
  const sort = params.get("sort");
  if (sort) {
    if (!(sort in sorts))
      throw new Error("Выберите доступный порядок сортировки.");
    result.sort = sort as Sort;
  }
  const hit = params.get("hit");
  if (hit !== null) {
    if (hit !== "true" && hit !== "false")
      throw new Error("Некорректный фильтр хитов.");
    result.hit = hit === "true";
  }
  return result;
}

export function buildCatalogQuery(
  filters: CatalogParams,
  cursor?: string | null,
): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters).sort(([a], [b]) =>
    a.localeCompare(b),
  )) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}
