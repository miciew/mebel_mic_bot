# Миц Мебель — frontend

Next.js App Router + React + TypeScript. Общий поиск живёт в Python/FastAPI.

```powershell
npm.cmd ci
Copy-Item .env.example .env.local
npm.cmd run dev
```

Запустите FastAPI отдельно и укажите origin сайта в `API_CORS_ORIGINS`.

Страницы: `/`, `/catalog`, `/catalog/[id]`, `/favorites`. Фотопоиск доступен из основного поиска. Без регистрации, корзины и оплаты.

Конфигурация, архитектура и проверки: [docs/web.md](../docs/web.md).
