"use client";
export function ErrorState({
  message,
  retry,
}: {
  message: string;
  retry?: () => void;
}) {
  return (
    <div className="error-state" role="alert">
      <p>{message}</p>
      {retry && (
        <button
          className="button button-secondary"
          type="button"
          onClick={retry}
        >
          Попробовать ещё раз
        </button>
      )}
    </div>
  );
}
