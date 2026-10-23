export function Skeletons({ count = 6 }: { count?: number }) {
  return (
    <div className="product-grid" role="status" aria-label="Загружаем товары">
      {Array.from({ length: count }, (_, index) => (
        <div className="skeleton-card" key={index}>
          <div />
          <span />
          <span />
        </div>
      ))}
      <span className="sr-only">Загружаем товары…</span>
    </div>
  );
}
