"""Административная навигация. Данные и решения о черновиках — в services."""
from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.admin_menu import ADMIN_TITLE, EXIT_ADMIN, SECTIONS, UNAVAILABLE, admin_menu
from keyboards.main_menu import ADMIN, main_menu_for
from services.admin_access import allowed
from services.admin_workflows import LABELS
from services.crm.drafts import DraftError
from services.conversation import clear_session
from handlers.search_return import return_keyboard

router = Router(name="admin_mode")


class InAdmin(Filter):
    async def __call__(self, message: Message, admin_workflows=None):
        return bool(admin_workflows and message.from_user and allowed(message.from_user.id, message)
                    and admin_workflows.store.session(message.from_user.id, message.chat.id)["mode"] == "admin")


async def pending(message, owner, service, *, purpose="guard"):
    active = service.active(owner, message.chat.id)
    if not active:
        return await home(message, owner, service)
    text = "У вас есть незавершённая операция."
    if len(active) > 1:
        text = "Найдено несколько незавершённых операций. Отмените лишние, чтобы продолжить одну из них."
    if purpose == "exit":
        text += "\n\nПеред выходом продолжите её или явно отмените."
    rows = []
    for workflow in active:
        token = service.store.prompt(owner, message.chat.id, purpose, workflow.target)
        label = LABELS.get(workflow.kind, "Операция")
        if len(active) == 1:
            rows.extend([
                [InlineKeyboardButton(text="Продолжить", callback_data=f"ap:{token}:continue")],
                [InlineKeyboardButton(text="Отменить операцию и выйти" if purpose == "exit" else "Отменить операцию",
                                      callback_data=f"ap:{token}:cancel")],
            ])
            text += "\n\n" + label
        else:
            rows.append([InlineKeyboardButton(text="Отменить: " + label, callback_data=f"ap:{token}:cancel")])
    await message.answer(text, parse_mode=None, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def home(message, owner, service):
    if not allowed(owner, message):
        return
    service.store.set_mode(owner, message.chat.id, "admin")
    service.store.clear_input(owner, message.chat.id)
    clear_session(owner)
    await message.answer(ADMIN_TITLE, reply_markup=admin_menu)
    if service.active(owner, message.chat.id):
        await pending(message, owner, service)


async def leave(message, owner, service):
    service.leave(owner, message.chat.id)
    clear_session(owner)
    await message.answer("Вы вышли из админки.", reply_markup=main_menu_for(owner, message.chat.type))


async def resume(message, owner, service, workflow, customer_workflow=None, order_workflow=None):
    if workflow.legacy:
        from handlers import add_product, add_media, edit_product
        show = {"add_product": add_product.show, "edit_product": edit_product.show,
                "add_media": add_media.show, "main_photo": add_media.show, "gallery": add_media.show}[workflow.kind]
        await message.answer("Продолжаем операцию: " + LABELS[workflow.kind], reply_markup=admin_menu)
        await show(message, workflow.draft)
    elif workflow.kind in ("create_customer", "edit_customer") and customer_workflow:
        from handlers.customers import show_draft, failure
        try:
            await show_draft(message, workflow.draft, customer_workflow)
        except Exception as error:
            await failure(message, owner, customer_workflow, error)
    elif workflow.kind == "create_order" and order_workflow:
        from handlers.orders import show_draft, failure
        try:
            await show_draft(message, workflow.draft, order_workflow)
        except Exception as error:
            await failure(message, owner, order_workflow, error)
    else:
        # Следующие этапы подключают свои обработчики к этому же persistent draft.
        await message.answer(f"Черновик «{LABELS.get(workflow.kind, 'Операция')}» сохранён. "
                             "Продолжение этого сценария пока недоступно.", reply_markup=admin_menu)


@router.message(Command("admin"))
@router.message(F.text == ADMIN)
async def enter(message: Message, admin_workflows=None):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Админка доступна только администратору в личном чате.")
        return
    if admin_workflows is None:
        await message.answer("Административное меню временно недоступно.")
        return
    await home(message, message.from_user.id, admin_workflows)


@router.message(Command("start"), InAdmin())
@router.message(F.text == "🏠 Главное меню", InAdmin())
async def back_to_admin(message: Message, admin_workflows):
    await home(message, message.from_user.id, admin_workflows)


@router.message(Command("exit_admin"))
@router.message(F.text == EXIT_ADMIN)
async def exit_admin(message: Message, admin_workflows=None):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Доступно только администратору в личном чате.")
        return
    if admin_workflows is None:
        await message.answer("Административное меню временно недоступно.")
        return
    owner = message.from_user.id
    if admin_workflows.active(owner, message.chat.id):
        await pending(message, owner, admin_workflows, purpose="exit")
    else:
        await leave(message, owner, admin_workflows)


@router.message(F.text.in_(SECTIONS), InAdmin())
async def section(message: Message):
    label = next((key for key, value in UNAVAILABLE.items() if value == message.text), message.text)
    await message.answer(f"Раздел «{label}» пока недоступен. Выберите другое действие в админке.",
                         reply_markup=admin_menu)


@router.callback_query(F.data.in_({"am:home", "am:exit"}))
async def navigation(callback: CallbackQuery, admin_workflows=None):
    if not allowed(callback.from_user.id, callback.message) or admin_workflows is None:
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    await callback.answer()
    owner, message = callback.from_user.id, callback.message
    if callback.data == "am:home":
        await home(message, owner, admin_workflows)
    elif admin_workflows.active(owner, message.chat.id):
        await pending(message, owner, admin_workflows, purpose="exit")
    else:
        await leave(message, owner, admin_workflows)


@router.callback_query(F.data.startswith("ap:"))
async def confirmation(callback: CallbackQuery, admin_workflows=None, customer_workflow=None, order_workflow=None):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message) or admin_workflows is None:
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    try:
        _, token, action = callback.data.split(":")
        if action not in ("continue", "cancel"):
            raise DraftError("Неизвестное действие")
        prompt = admin_workflows.store.get_prompt(owner, message.chat.id, token)
        workflow = admin_workflows.current(owner, message.chat.id, prompt["target"])
        if action == "continue" and len(admin_workflows.active(owner, message.chat.id)) != 1:
            raise DraftError("Сначала отмените лишние незавершённые операции")
    except (ValueError, DraftError) as error:
        await callback.answer(str(error)[:180], show_alert=True)
        return
    await callback.answer()
    if action == "continue":
        admin_workflows.store.consume_prompt(owner, message.chat.id, token)
        await resume(message, owner, admin_workflows, workflow, customer_workflow, order_workflow)
        return
    try:
        result = await admin_workflows.cancel(owner, message.chat.id, prompt["target"])
    except ValueError as error:
        await message.answer(str(error), parse_mode=None)
        return
    except Exception:
        await message.answer("Не удалось завершить отмену. Операция сохранена; повторите позже.")
        return
    admin_workflows.store.consume_prompt(owner, message.chat.id, token)
    await message.answer(result, parse_mode=None, reply_markup=return_keyboard(workflow.draft))
    if prompt["purpose"] == "exit" and not admin_workflows.active(owner, message.chat.id):
        await leave(message, owner, admin_workflows)
    else:
        await home(message, owner, admin_workflows)


@router.callback_query(F.data.startswith("am:"))
async def unknown_navigation(callback: CallbackQuery):
    text = "Неизвестная кнопка админки" if allowed(callback.from_user.id, callback.message) else "Доступно только администратору в личном чате"
    await callback.answer(text, show_alert=True)
