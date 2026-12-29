"""Telegram-бот: открывает Mini App, показывает магазин текстом и принимает ссылку входа."""

import contextlib
import logging
import time
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)

from .riot.errors import RiotError, SessionExpired
from .service import NotLinked, StoreService

log = logging.getLogger(__name__)
router = Router()
# Бот работает только в личных чатах: магазин и ссылка входа — личные данные.
router.message.filter(F.chat.type == "private")

TIER_MARKS = {"select": "🔵", "deluxe": "🟢", "premium": "🟣", "ultra": "🟡", "exclusive": "🟠"}
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

WELCOME = (
    "Здесь можно посмотреть свой ежедневный магазин VALORANT, не запуская игру.\n\n"
    "Откройте приложение и войдите через Riot Mobile. Это нужно один раз, дальше магазин открывается сам.\n\n"
    "/store — магазин сообщением\n"
    "/logout — отключить аккаунт и удалить данные\n\n"
    "Неофициальный сервис, не связан с Riot Games."
)


def app_button(url: str, text: str = "Открыть магазин") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))]]
    )


def format_store(store: dict, now: float | None = None) -> str:
    left = max(0, int(store["skins_expire_at"] - (now or time.time())))
    lines = ["<b>Магазин на сегодня</b>", ""]
    if any(i.get("favorite") for i in store["skins"]):
        lines[0] = "<b>В магазине скин из избранного</b>"
    lines += [_line(item) for item in store["skins"]]
    if night := store.get("night_market"):
        lines += ["", "<b>Ночной рынок</b>", ""]
        lines += [f"{_line(i)} (−{i['discount']}%)" for i in night["items"]]
    lines += ["", f"Обновится через {left // 3600} ч {left % 3600 // 60} мин"]
    if store.get("wallet"):
        lines.append(f"На счёте {_num(store['wallet']['vp'])} VP")
    return "\n".join(lines)


def _line(item: dict) -> str:
    mark = "❤️" if item.get("favorite") else TIER_MARKS.get((item.get("tier") or {}).get("key"), "⚪️")
    price = f"{_num(item['price'])} VP" if item.get("price") else "цена неизвестна"
    return f"{mark} {escape(item['name'])}: {price}"


def _num(value: int) -> str:
    return f"{value:,}".replace(",", "\u00a0")


@router.message(CommandStart())
@router.message(Command("help"))
async def on_start(message: Message, app_url: str) -> None:
    await message.answer(WELCOME, reply_markup=app_button(app_url))


@router.message(Command("store"))
async def on_store(message: Message, service: StoreService, app_url: str) -> None:
    try:
        store = await service.store(message.from_user.id)
    except (NotLinked, SessionExpired) as exc:
        await message.answer(exc.message, reply_markup=app_button(app_url, "Войти в аккаунт"))
    except RiotError as exc:
        log.warning("store: %s", exc)
        await message.answer(exc.message, reply_markup=app_button(app_url))
    else:
        await message.answer(format_store(store), reply_markup=app_button(app_url), link_preview_options=NO_PREVIEW)


@router.message(Command("logout"))
async def on_logout(message: Message, service: StoreService) -> None:
    await service.unlink(message.from_user.id)
    await message.answer("Аккаунт отключён, сессия и все данные удалены.")


@router.message(F.text.contains("localhost/redirect"))
async def on_login_link(message: Message, service: StoreService, app_url: str) -> None:
    """Запасной путь: ссылку входа можно прислать боту, если вставить её в приложении не выходит."""
    with contextlib.suppress(TelegramBadRequest):
        await message.delete()
    try:
        profile = await service.link_finish(message.from_user.id, message.text)
    except RiotError as exc:
        log.warning("link: %s", exc)
        await message.answer(exc.message, reply_markup=app_button(app_url, "Открыть приложение"))
        return
    text = f"Аккаунт {escape(profile['name'])} подключён."
    if not profile["region"]:
        text += " Осталось выбрать регион в приложении."
    await message.answer(text, reply_markup=app_button(app_url))


@router.message()
async def on_other(message: Message, app_url: str) -> None:
    await message.answer("Магазин открывается по кнопке ниже.", reply_markup=app_button(app_url))


def build_dispatcher(service: StoreService, app_url: str) -> Dispatcher:
    dp = Dispatcher(service=service, app_url=app_url)
    dp.include_router(router)
    return dp


async def setup_bot(bot: Bot, app_url: str) -> None:
    # Пока у бота есть вебхук (например, от прежней версии), Telegram не отдаёт ему сообщения иначе
    await bot.delete_webhook()
    await bot.set_my_commands(
        [
            BotCommand(command="store", description="Магазин на сегодня"),
            BotCommand(command="logout", description="Отключить аккаунт"),
            BotCommand(command="help", description="Как это работает"),
        ]
    )
    await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Магазин", web_app=WebAppInfo(url=app_url)))
