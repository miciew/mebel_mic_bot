export class ApiRequestError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiRequestError";
  }
}

function baseUrl() {
  const value =
    typeof window === "undefined"
      ? (process.env.API_INTERNAL_BASE_URL ??
        process.env.NEXT_PUBLIC_API_BASE_URL)
      : process.env.NEXT_PUBLIC_API_BASE_URL;
  return (value ?? "http://127.0.0.1:8000").replace(/\/$/, "");
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await fetch(`${baseUrl()}${path}`, {
    ...options,
    cache: "no-store",
    headers: { Accept: "application/json", ...options.headers },
  });
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error =
      data && typeof data === "object" && "error" in data ? data.error : null;
    const code =
      error &&
      typeof error === "object" &&
      "code" in error &&
      typeof error.code === "string"
        ? error.code
        : "HTTP_ERROR";
    const message =
      error &&
      typeof error === "object" &&
      "message" in error &&
      typeof error.message === "string"
        ? error.message
        : "Не удалось выполнить запрос. Попробуйте ещё раз.";
    throw new ApiRequestError(response.status, code, message);
  }
  if (data === null)
    throw new ApiRequestError(
      502,
      "INVALID_RESPONSE",
      "Сервис вернул некорректный ответ.",
    );
  return data as T;
}

export function errorMessage(error: unknown) {
  if (error instanceof ApiRequestError) {
    const messages: Record<string, string> = {
      PHOTO_INDEX_NOT_READY:
        "Фотоиск ещё подготавливается. Попробуйте немного позже.",
      PHOTO_SEARCH_BUSY:
        "Сейчас много запросов по фото. Попробуйте ещё раз чуть позже.",
      PHOTO_SEARCH_UNAVAILABLE:
        "Фотоиск временно недоступен. Можно воспользоваться текстовым поиском.",
      CATALOG_UNAVAILABLE: "Каталог временно недоступен. Попробуйте позже.",
      DIMENSION_CONTEXT_REQUIRED:
        "Выберите категорию и укажите обе стороны угловой мебели.",
    };
    return messages[error.code] ?? error.message;
  }
  return "Не удалось связаться с магазином. Проверьте соединение и повторите запрос.";
}
export function isAbort(error: unknown) {
  return error instanceof Error && error.name === "AbortError";
}
