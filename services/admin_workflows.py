"""Общий контроль CRM и существующих черновиков каталога, без Telegram UI."""
import asyncio
import hashlib
from dataclasses import dataclass

from .crm.drafts import CRMDrafts, DraftError, FINISHED
from .crm.journal import dumps

LABELS = {"add_product": "Добавление товара", "edit_product": "Редактирование товара",
          "gallery": "Галерея товара",
          "add_media": "Добавление фото и видео", "main_photo": "Главное фото товара",
          "create_customer": "Новый клиент", "edit_customer": "Редактирование клиента",
          "create_order": "Новый заказ", "edit_order": "Редактирование заказа",
          "add_payment": "Оплата", "refund": "Возврат", "edit_schedule": "Изменение графика", "delivery": "Доставка"}


@dataclass(frozen=True)
class Workflow:
    kind: str
    token: str
    revision: int
    draft: dict
    legacy: bool = False

    @property
    def target(self):
        return {"kind": self.kind, "token": self.token, "revision": self.revision,
                "fingerprint": hashlib.sha256(dumps(self.draft).encode("utf-8")).hexdigest()}


class AdminWorkflows:
    def __init__(self, store: CRMDrafts, *, product_creator=None, product_editor=None, media_addition=None):
        self.store = store
        self.legacy = {"add_product": product_creator, "edit_product": product_editor, "add_media": media_addition}
        self.locks = {}

    def lock(self, owner):
        return self.locks.setdefault(owner, asyncio.Lock())

    def active(self, owner, chat_id):
        self.store.identity(owner, chat_id)
        result = []
        draft = self.store.active(owner, chat_id)
        if draft:
            result.append(Workflow(draft["kind"], draft["token"], draft["revision"], draft))
        for kind, service in self.legacy.items():
            if service is None:
                continue
            draft = service.store.get(owner)
            if draft and draft["stage"] not in FINISHED:
                if draft["chat"] != chat_id:
                    raise DraftError("Черновик связан с другим чатом. Требуется проверка администратора.")
                selected = "main_photo" if kind == "add_media" and draft.get("mode") == "main_photo" else kind
                if kind == "add_media" and draft.get("mode") == "gallery":
                    selected = "gallery"
                result.append(Workflow(selected, draft["token"], draft["revision"], draft, True))
        return result

    def current(self, owner, chat_id, target):
        matches = [w for w in self.active(owner, chat_id) if w.target == target]
        if len(matches) != 1:
            raise DraftError("Операция изменилась. Откройте актуальное подтверждение.")
        return matches[0]

    def begin(self, owner, chat_id, kind, payload=None, *, stage="editing"):
        # Telegram вызывает этот метод под owner_lock middleware. Будущий импорт
        # тоже должен захватывать lock перед проверкой и созданием сценария.
        if self.store.session(owner, chat_id)["mode"] != "admin":
            raise DraftError("Сначала откройте админку")
        if self.active(owner, chat_id):
            raise DraftError("У вас уже есть незавершённая операция")
        self.store.clear_input(owner, chat_id)
        return self.store.create(owner, chat_id, kind, payload, stage=stage)

    async def cancel(self, owner, chat_id, target):
        workflow = self.current(owner, chat_id, target)
        if not workflow.legacy:
            self.store.cancel(owner, chat_id, workflow.token, workflow.revision)
            return "Операция отменена."
        service = self.legacy["add_media" if workflow.kind in ("main_photo", "gallery") else workflow.kind]
        async with service.lock:
            with service.store.exclusive():
                workflow = self.current(owner, chat_id, target)
                result = await service.cancel(owner, workflow.draft)
        if any(w.token == workflow.token for w in self.active(owner, chat_id)):
            raise DraftError("Сохранение ещё не завершено. Продолжите текущую операцию.")
        if workflow.kind == "gallery":
            return "Галерея закрыта. Сохранённые изменения остаются у товара."
        return result if isinstance(result, str) else (
            "Изменения уже сохранены." if result["stage"] == "complete" else "Операция отменена.")

    def leave(self, owner, chat_id):
        if self.active(owner, chat_id):
            raise DraftError("Сначала завершите или отмените незавершённую операцию")
        self.store.clear_input(owner, chat_id)
        return self.store.set_mode(owner, chat_id, "client")
