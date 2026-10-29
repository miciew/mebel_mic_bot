"""Версионируемая схема: внутренние ключи не зависят от языка и порядка колонок."""
from dataclasses import dataclass

SCHEMA_VERSION = 1
VERSION_KEY = "mebelmic.crm.schema"
UNAVAILABLE = "CRM временно недоступна: структура Google Sheets не соответствует ожидаемой версии."

CUSTOMER_STATUSES = ("⚪ Новый", "🟢 Надёжный", "🟡 Есть просрочки", "🟠 Тяжёлый", "🔴 В чёрном списке")
ORDER_STATUSES = ("Новый", "Ожидает решения клиента", "Заказан у фабрики", "Ждёт доставки",
                  "Частично доставлен", "Выполнен", "Отменён", "Отменён клиентом")
CANCELLED_ORDERS = frozenset(("Отменён", "Отменён клиентом"))


class CRMError(RuntimeError):
    """Безопасное для журнала сообщение без содержимого ячеек."""


class SchemaError(CRMError):
    pass


class IntegrityError(CRMError):
    pass


class ConflictError(CRMError):
    pass


class PendingOperationError(CRMError):
    pass


@dataclass(frozen=True)
class Column:
    key: str
    title: str
    kind: str = "text"
    automatic: bool = False
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Table:
    key: str
    title: str
    columns: tuple[Column, ...]
    prefix: str

    @property
    def id_key(self):
        return self.columns[0].key

    @property
    def by_key(self):
        return {c.key: c for c in self.columns}


def col(key, title, kind="text", automatic=False, choices=()):
    return Column(key, title, kind, automatic, tuple(choices))


TIMESTAMPS = (
    col("created_at", "Дата создания", "datetime", True),
    col("created_by", "Кто создал", automatic=True),
    col("updated_at", "Дата изменения", "datetime", True),
    col("updated_by", "Кто изменил", automatic=True),
)
TABLES = (
    Table("customers", "Клиенты", (
        col("customer_id", "customer_id", automatic=True), col("name", "ФИО"),
        col("birth_date", "Дата рождения", "date"), col("phone", "Основной телефон"),
        col("extra_phones", "Доп телефоны"), col("passport_series", "Серия паспорта"),
        col("passport_number", "Номер паспорта"), col("registration_address", "Адрес прописки"),
        col("actual_address", "Фактический адрес"), col("guarantor_id", "Поручитель"),
        col("status", "Статус", automatic=True, choices=CUSTOMER_STATUSES),
        col("comment", "Комментарий"), *TIMESTAMPS,
    ), "CUST"),
    Table("orders", "Заказы", (
        col("order_id", "order_id", automatic=True), col("notebook", "Тетрадь"),
        col("customer_id", "customer_id", automatic=True), col("extra_phones", "Доп номер"),
        col("status", "Статус заказа", choices=ORDER_STATUSES), col("comment", "Комментарий менеджера"),
        col("payment_type", "Тип оплаты", choices=("Единовременно", "Рассрочка")),
        col("deposit", "Первый взнос", "integer"), col("monthly_payment", "Ежемесячный платёж", "integer"),
        col("payment_day", "День платежа", "integer"),
        col("subtotal", "Сумма без скидок", "integer", True), col("discount", "Скидка всего", "integer", True),
        col("total", "Итого", "integer", True), col("paid", "Оплачено", "integer", True),
        col("refunded", "Возвращено", "integer", True), col("net_paid", "Фактически оплачено", "integer", True),
        col("balance", "Остаток", "integer", True),
        col("payment_status", "Статус оплаты", automatic=True,
            choices=("Не оплачено", "Частично оплачено", "Оплачен", "Есть просрочка")),
        col("next_payment", "Следующий платёж", "integer", True),
        col("next_payment_date", "Дата следующего платежа", "date", True),
        col("max_overdue", "Максимальная просрочка", "integer", True), *TIMESTAMPS,
    ), "ORD"),
    Table("items", "Позиции заказа", (
        col("order_item_id", "order_item_id", automatic=True), col("order_id", "order_id", automatic=True),
        col("product_id", "product_id"), col("item_type", "Тип позиции", choices=("Каталожная", "Ручная")),
        col("name", "Название"), col("color", "Цвет"), col("size", "Размер"),
        col("quantity", "Количество", "integer"), col("unit_price", "Цена за единицу", "integer"),
        col("discount", "Скидка ₽", "integer"), col("total", "Итого позиции", "integer", True),
        col("comment", "Комментарий"),
        col("delivery_status", "Доставлено", choices=("Доставлено 🟩", "Не доставлено 🟧")),
    ), "ITEM"),
    Table("schedule", "График платежей", (
        col("schedule_id", "schedule_id", automatic=True), col("order_id", "order_id", automatic=True),
        col("number", "№ платежа", "integer"), col("due_date", "Плановая дата", "date"),
        col("amount", "Плановая сумма", "integer"), col("covered", "Покрыто", "integer", True),
        col("balance", "Остаток платежа", "integer", True),
        col("status", "Статус", automatic=True,
            choices=("Ожидается", "Частично оплачен", "Оплачен", "Просрочен", "Отменён")),
    ), "SCH"),
    Table("payments", "Платежи", (
        col("payment_id", "payment_id", automatic=True), col("order_id", "order_id", automatic=True),
        col("operation_type", "Тип операции", choices=("Оплата", "Возврат")),
        col("actual_date", "Фактическая дата", "date"), col("amount", "Сумма", "integer"),
        col("method", "Способ оплаты", choices=("Наличка", "На карту")), col("comment", "Комментарий"),
        col("created_by", "Кто внёс", automatic=True), col("created_at", "Дата внесения", "datetime", True),
        col("status", "Статус записи", choices=("Активен", "Аннулирован")),
    ), "PAY"),
    Table("history", "История", (
        col("event_id", "event_id", automatic=True), col("at", "Дата/время", "datetime", True),
        col("actor_id", "Telegram user_id", "integer", True), col("actor_name", "Администратор", automatic=True),
        col("object_type", "Тип объекта", automatic=True), col("object_id", "ID объекта", automatic=True),
        col("action", "Действие", automatic=True), col("field", "Поле", automatic=True),
        col("old_value", "Старое значение", automatic=True), col("new_value", "Новое значение", automatic=True),
        col("comment", "Комментарий", automatic=True),
    ), "EVT"),
)
BY_KEY = {table.key: table for table in TABLES}


def schema_version(structure):
    markers = [m for m in structure.get("developerMetadata", []) if m.get("metadataKey") == VERSION_KEY]
    if not markers:
        return 0
    if len(markers) != 1:
        raise SchemaError("Некорректная метка версии CRM")
    location = markers[0].get("location", {})
    # locationType — выходное поле Google API; в запросе создания его нет.
    if (not isinstance(location, dict) or location.get("spreadsheet") is not True
            or location.get("locationType", "SPREADSHEET") != "SPREADSHEET"
            or {"sheetId", "dimensionRange"} & location.keys()
            or markers[0].get("visibility") != "DOCUMENT"):
        raise SchemaError("Некорректная метка версии CRM")
    value = markers[0].get("metadataValue", "")
    if not value.isascii() or not value.isdigit():
        raise SchemaError("Некорректная версия CRM")
    return int(value)


def header_map(table, values, *, complete=True):
    headers = [str(v).strip() for v in (values[0] if values else [])]
    nonempty = [h for h in headers if h]
    if len(nonempty) != len(set(nonempty)):
        raise SchemaError(f"Повторяющиеся колонки: {table.title}")
    result = {c.key: headers.index(c.title) for c in table.columns if c.title in headers}
    if complete and len(result) != len(table.columns):
        raise SchemaError(f"Отсутствуют обязательные колонки: {table.title}")
    return result


def validate_structure(structure, values):
    if schema_version(structure) != SCHEMA_VERSION:
        raise SchemaError(UNAVAILABLE)
    sheets = {s["properties"]["title"]: s for s in structure.get("sheets", [])}
    for table in TABLES:
        if table.title not in sheets:
            raise SchemaError(f"Отсутствует лист: {table.title}")
        if sheets[table.title]["properties"].get("sheetType", "GRID") != "GRID":
            raise SchemaError(f"Некорректный тип листа: {table.title}")
        header_map(table, values.get(table.title, []))
