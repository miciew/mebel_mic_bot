"""Политика статуса клиента; денежное покрытие здесь не рассчитывается."""
import calendar
from datetime import date

from .schema import CANCELLED_ORDERS, CUSTOMER_STATUSES, IntegrityError

NEW, RELIABLE, OVERDUE, HEAVY, BLACKLIST = CUSTOMER_STATUSES


def add_months(day, count):
    year, month = divmod(day.year * 12 + day.month - 1 + count, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def automatic_status(overdue_dates, reliable_history, *, today, current_status=None):
    if current_status == BLACKLIST:
        return BLACKLIST
    earliest = min(overdue_dates, default=None)
    if earliest:
        if today > add_months(earliest, 6):
            return HEAVY
        if today >= add_months(earliest, 2):
            return OVERDUE
    return RELIABLE if reliable_history else NEW


def status_after_unblacklist(snapshot, customer_id, *, today):
    # Используем сохранённое покрытие графика. PaymentEngine будет вызывать ту же
    # чистую политику после своего пересчёта; движение денег здесь не дублируется.
    records = snapshot.records
    orders = {key: row for key, row in records["orders"].items()
              if row["customer_id"] == customer_id and row["status"] not in CANCELLED_ORDERS}
    reliable = any(type(o.get("total")) is int and o["total"] > 0 and o.get("net_paid") == o["total"] for o in orders.values())
    reliable = reliable or any(e["object_type"] == "Клиент" and e["object_id"] == customer_id and e["field"] in ("status", "Статус")
        and (e["old_value"] in (RELIABLE, OVERDUE, HEAVY) or e["new_value"] in (RELIABLE, OVERDUE, HEAVY))
        for e in records["history"].values())
    dates = []
    for row in records["schedule"].values():
        if row["order_id"] not in orders or row["status"] == "Отменён":
            continue
        if type(row.get("balance")) is not int or type(row.get("due_date")) is not date:
            raise IntegrityError("Для смены статуса необходимо проверить покрытие графика платежей")
        if row["balance"] > 0 and row["due_date"] < today:
            dates.append(row["due_date"])
    return automatic_status(dates, reliable, today=today)
