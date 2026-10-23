export default function Loading() {
  return (
    <div className="container page-content">
      <p role="status">Загружаем товар…</p>
      <div className="product-page" aria-hidden="true">
        <div className="gallery-loading">
          <span className="image-skeleton" />
        </div>
        <div className="summary-loading">
          <span />
          <span />
          <span />
          <span />
        </div>
      </div>
    </div>
  );
}
