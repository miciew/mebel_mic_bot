"use client";
import { useState } from "react";
import type { Clarification, Interpretation } from "@/types/api";

export function ClarificationPanel({
  clarification,
  query,
  submit,
}: {
  clarification: Clarification;
  query: string;
  submit: (
    q: string,
    interpretation?: Interpretation,
    categoryChoice?: string,
  ) => void;
}) {
  const [corrected, setCorrected] = useState(query);
  return (
    <section className="clarification-panel" aria-label="Уточнение поиска">
      <span className="eyebrow">Поможем уточнить</span>
      <h2>{clarification.message}</h2>
      {clarification.options.length > 0 && (
        <div className="choice-buttons">
          {clarification.options.map((option) => (
            <button
              type="button"
              className="button button-secondary"
              key={option}
              onClick={() =>
                clarification.type === "model_or_category"
                  ? submit(query, option === "category" ? "category" : "model")
                  : submit(query, undefined, option)
              }
            >
              {clarification.type === "model_or_category"
                ? option === "category"
                  ? "Подобрать категорию"
                  : "Искать модель"
                : option}
            </button>
          ))}
        </div>
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (corrected.trim()) submit(corrected.trim());
        }}
      >
        <label className="field">
          Полный запрос
          <textarea
            value={corrected}
            maxLength={1000}
            required
            onChange={(event) => setCorrected(event.target.value)}
          />
        </label>
        <p className="field-hint">
          Сохраните остальные условия и исправьте неоднозначный размер или
          добавьте недостающую сторону.
        </p>
        <button className="button" type="submit">
          Уточнить поиск
        </button>
      </form>
    </section>
  );
}
