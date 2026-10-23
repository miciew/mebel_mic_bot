"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import type { CatalogParams, FilterOptions } from "@/types/api";
import { DimensionFilters } from "./DimensionFilters";
import { buildCatalogQuery, parseCatalogSearchParams } from "./query";
import { useFilterOptions } from "./useFilterOptions";
import { Icon } from "@/components/ui/Icon";

const selects = [
  ["category", "Категория", "categories"],
  ["subcategory", "Подкатегория", "subcategories"],
  ["color", "Цвет", "colors"],
  ["material", "Материал", "materials"],
  ["mechanism", "Механизм", "mechanisms"],
  ["factory", "Фабрика", "factories"],
  ["style", "Стиль", "styles"],
  ["room", "Комната", "rooms"],
] as const;
export function FilterPanel({
  filters,
  close,
}: {
  filters: CatalogParams;
  close?: () => void;
}) {
  const router = useRouter();
  const { options, error } = useFilterOptions(filters);
  const [invalid, setInvalid] = useState("");
  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const params = new URLSearchParams();
    for (const [key, value] of new FormData(event.currentTarget))
      if (typeof value === "string" && value) params.set(key, value);
    try {
      const next = parseCatalogSearchParams(params);
      if (filters.sort) next.sort = filters.sort;
      router.push(`/catalog?${buildCatalogQuery(next)}`);
      close?.();
    } catch (error) {
      setInvalid(error instanceof Error ? error.message : "Проверьте фильтры");
    }
  }
  return (
    <form className="filters-form" onSubmit={apply}>
      <div className="filter-heading">
        <h2>Фильтры</h2>
      </div>
      {!options && !error && (
        <p role="status" className="field-hint">
          Загружаем варианты фильтров…
        </p>
      )}
      {error && (
        <p role="status" className="field-hint">
          Варианты временно недоступны. Введённые фильтры сохранены.
        </p>
      )}
      {selects.map(([key, label, facet]) => (
        <details
          className="filter-section"
          key={key}
          open={key === "category" || !!filters[key]}
        >
          <summary>
            {label}
            <Icon name="chevron" />
          </summary>
          <label className="field">
            <span className="sr-only">{label}</span>
            <select
              name={key}
              defaultValue={filters[key] ?? ""}
              aria-label={label}
            >
              <option value="">Все варианты</option>
              {filters[key] &&
                !(
                  options?.[facet] as FilterOptions[typeof facet] | undefined
                )?.some((item) => item.value === filters[key]) && (
                  <option value={filters[key]}>{filters[key]}</option>
                )}
              {options?.[facet].map((item) => (
                <option key={item.value} value={item.value}>
                  {item.value} · {item.count}
                </option>
              ))}
            </select>
          </label>
        </details>
      ))}
      <fieldset className="price-fieldset">
        <legend>Цена, ₽</legend>
        <div className="range-inputs">
          <label>
            <span className="sr-only">Цена от</span>
            <input
              type="number"
              min="0"
              step="any"
              placeholder="от"
              name="min_price"
              defaultValue={filters.min_price ?? ""}
            />
          </label>
          <span aria-hidden="true">—</span>
          <label>
            <span className="sr-only">Цена до</span>
            <input
              type="number"
              min="0"
              step="any"
              placeholder="до"
              name="max_price"
              defaultValue={filters.max_price ?? ""}
            />
          </label>
        </div>
      </fieldset>
      <details
        className="dimension-details"
        open={Object.keys(filters).some((key) => key.endsWith("_cm"))}
      >
        <summary>
          Размеры
          <Icon name="chevron" />
        </summary>
        <DimensionFilters filters={filters} />
      </details>
      <label className="checkbox-field">
        <input
          type="checkbox"
          name="hit"
          value="true"
          defaultChecked={filters.hit === true}
        />{" "}
        Только хиты продаж
      </label>
      {invalid && (
        <p role="alert" className="form-error">
          {invalid}
        </p>
      )}
      <div className="filter-actions">
        <button className="button" type="submit">
          Показать товары <Icon name="arrow" />
        </button>
        <Link href="/catalog" onClick={close} className="filter-reset">
          Сбросить всё
        </Link>
      </div>
    </form>
  );
}
