import type {
  FilterOptions,
  Product,
  ProductFeed,
  SearchResponse,
} from "@/types/api";
export function product(overrides: Partial<Product> = {}): Product {
  return {
    id: "00125",
    name: "Анна",
    category: "Кухня",
    subcategory: "Прямой",
    price: 70000,
    colors: ["белый"],
    availability: "Под заказ",
    manufacturer: "",
    factory: "",
    materials: ["МДФ"],
    delivery_time: "",
    rooms: [],
    styles: [],
    size: "220x60x90",
    description: "",
    photos: [],
    mechanism: "",
    hit: true,
    ...overrides,
  };
}
export function feed(
  items: Product[],
  overrides: Partial<ProductFeed> = {},
): ProductFeed {
  return {
    items,
    total: items.length,
    next_cursor: null,
    has_more: false,
    ...overrides,
  };
}
export function search(
  items: Product[],
  overrides: Partial<SearchResponse> = {},
): SearchResponse {
  return {
    items,
    query: {},
    returned: items.length,
    missing_ids: [],
    ambiguous_ids: [],
    needs_clarification: false,
    clarification: null,
    ...overrides,
  };
}
export const filters: FilterOptions = {
  categories: [
    { value: "Кухня", count: 2 },
    { value: "Шкаф", count: 1 },
  ],
  subcategories: [],
  colors: [{ value: "белый", count: 2 }],
  materials: [],
  mechanisms: [],
  factories: [],
  rooms: [],
  styles: [],
  price: { min: 1, max: 100000 },
};
export function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
