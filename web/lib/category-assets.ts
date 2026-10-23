import type { FilterValue } from "@/types/api";
// Presentation only: API category values and counts are never rewritten.
const groups = [
  {
    title: "Спальни",
    names: ["спальня", "спальни"],
    image: "category-bedroom.webp",
  },
  { title: "Кухни", names: ["кухня", "кухни"], image: "category-kitchen.webp" },
  { title: "Диваны", names: ["диван", "диваны"], image: "category-sofa.webp" },
  { title: "Шкафы", names: ["шкаф", "шкафы"], image: "category-wardrobe.webp" },
  {
    title: "Столы и стулья",
    names: ["столы и стулья", "стол", "столы", "стул", "стулья"],
    image: "category-tables.webp",
  },
  {
    title: "Гостиные",
    names: ["гостиная", "гостиные"],
    image: "category-living.webp",
  },
] as const;
export function categoryTiles(items: FilterValue[]) {
  if (!items.length) return [];
  return groups.map((group, order) => ({
    title: group.title,
    image: "/images/" + group.image,
    members: items.filter(
      (item) => categoryPresentation(item.value).order === order,
    ),
  }));
}
export function categoryPresentation(value: string) {
  const key = value.trim().toLocaleLowerCase("ru");
  const index = groups.findIndex((group) =>
    (group.names as readonly string[]).includes(key),
  );
  if (index < 0) return { title: value, image: null, order: groups.length };
  const group = groups[index];
  const separateTable = ["стол", "столы", "стул", "стулья"].includes(key);
  return {
    title: separateTable ? value : group.title,
    image: "/images/" + group.image,
    order: index,
  };
}

export function missingCategoryPresentations(values: string[]) {
  if (!values.length) return [];
  const present = new Set(
    values.map((value) => categoryPresentation(value).order),
  );
  return groups.flatMap((group, order) =>
    present.has(order)
      ? []
      : [
          {
            title: group.title,
            image: "/images/" + group.image,
            order,
            value: null,
            count: null,
          },
        ],
  );
}
