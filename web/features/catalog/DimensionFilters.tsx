import {
  dimensionAxes,
  type DimensionAxis,
  type CatalogParams,
} from "@/types/api";

const labels: Record<DimensionAxis, string> = {
  length_cm: "Длина",
  width_cm: "Ширина",
  height_cm: "Высота",
  depth_cm: "Глубина",
};
export function DimensionFilters({ filters }: { filters: CatalogParams }) {
  return (
    <fieldset className="dimension-fields">
      <legend>Размеры, см</legend>
      <p className="field-hint">
        Укажите нужные границы. Для точного размера заполните одинаковые «от» и
        «до».
      </p>
      {dimensionAxes.map((axis) => (
        <div key={axis} className="dimension-row">
          <span>{labels[axis]}</span>
          <div className="range-inputs">
            <label>
              <span className="sr-only">{labels[axis]} от</span>
              <input
                type="number"
                name={`min_${axis}`}
                min="0.1"
                step="any"
                placeholder="от"
                defaultValue={filters[`min_${axis}`] ?? ""}
              />
            </label>
            <span aria-hidden="true">—</span>
            <label>
              <span className="sr-only">{labels[axis]} до</span>
              <input
                type="number"
                name={`max_${axis}`}
                min="0.1"
                step="any"
                placeholder="до"
                defaultValue={filters[`max_${axis}`] ?? filters[axis] ?? ""}
              />
            </label>
          </div>
        </div>
      ))}
      <p className="field-hint">
        Для угловой мебели укажите обе стороны и категорию. Все оси
        соответствуют размерам в каталоге.
      </p>
    </fieldset>
  );
}
