export interface SummaryAttribute {
  label: string;
  value: string;
}
export interface Product {
  id: string;
  name: string;
  category: string;
  subcategory: string;
  price: number | null;
  colors: string[];
  availability: string;
  manufacturer: string;
  factory: string;
  materials: string[];
  delivery_time: string;
  rooms: string[];
  styles: string[];
  size: string;
  description: string;
  photos: string[];
  mechanism: string;
  hit: boolean | null;
  summary_attributes?: SummaryAttribute[];
}
export interface ProductFeed {
  items: Product[];
  total: number;
  next_cursor: string | null;
  has_more: boolean;
}
export interface FilterValue {
  value: string;
  count: number;
}
export interface FilterOptions {
  categories: FilterValue[];
  subcategories: FilterValue[];
  colors: FilterValue[];
  materials: FilterValue[];
  mechanisms: FilterValue[];
  styles: FilterValue[];
  rooms: FilterValue[];
  factories: FilterValue[];
  price: { min: number | null; max: number | null };
}
export const dimensionAxes = [
  "length_cm",
  "width_cm",
  "height_cm",
  "depth_cm",
] as const;
export type DimensionAxis = (typeof dimensionAxes)[number];
export type DimensionKey =
  DimensionAxis | `min_${DimensionAxis}` | `max_${DimensionAxis}`;
export type DimensionFilters = Partial<Record<DimensionKey, number>>;
export type Sort = "default" | "price_asc" | "price_desc" | "name_asc";
export type CatalogFilters = DimensionFilters & {
  category?: string;
  subcategory?: string;
  color?: string;
  material?: string;
  mechanism?: string;
  style?: string;
  room?: string;
  factory?: string;
  min_price?: number;
  max_price?: number;
  hit?: boolean;
};
export type CatalogParams = CatalogFilters & { sort?: Sort; limit?: number };
export type Interpretation = "category" | "model";
export interface SearchParameters extends Record<string, unknown> {
  ids?: string[];
  name?: string;
  category?: string;
  sub_category?: string;
  color?: string;
  mechanism?: string;
  min_price?: number;
  max_price?: number;
  photo?: boolean;
}
export interface Clarification {
  type:
    | "dimension"
    | "model_or_category"
    | "model_category"
    | "corner_side"
    | (string & {});
  field: string | null;
  message: string;
  options: string[];
  data: Record<string, unknown>;
}
export interface SearchResponse {
  query: SearchParameters;
  needs_clarification: boolean;
  clarification: Clarification | null;
  items: Product[];
  returned: number;
  missing_ids: string[];
  ambiguous_ids: string[];
}
export interface ApiErrorPayload {
  error: { code: string; message: string; fields?: string[] };
}
