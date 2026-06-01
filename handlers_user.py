"""User-facing bot handlers."""
import logging
import os
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message, ReplyKeyboardRemove

import database as db
import keyboards as kb
from config import ADMIN_IDS
from states import OrderForm, SelectorForm

router = Router()
BASE_DIR = Path(__file__).resolve().parent
ASSETS = BASE_DIR / "assets"
logger = logging.getLogger(__name__)


async def _image_source(key: str):
    configured = await db.get_text(f"image_{key}", "")
    candidates = []
    if configured:
        candidates.extend([Path(configured), BASE_DIR / configured])
    candidates.append(ASSETS / f"{key}.png")

    for path in candidates:
        if path.exists() and path.is_file():
            return FSInputFile(str(path))

    return configured or None


def _product_photo_source(value: str):
    if not value:
        return None
    for path in [Path(value), BASE_DIR / value]:
        if path.exists() and path.is_file():
            return FSInputFile(str(path))
    return value


async def _send_screen(call: CallbackQuery, text: str, reply_markup=None, image_key: str | None = None):
    try:
        await call.answer()
    except Exception:
        pass

    photo = await _image_source(image_key) if image_key else None
    if photo:
        try:
            sent = await call.message.answer_photo(photo=photo, caption=text, reply_markup=reply_markup)
            try:
                await call.message.delete()
            except Exception:
                pass
            return sent
        except Exception as exc:
            logger.exception("Failed to send %s image: %s", image_key, exc)

    try:
        return await call.message.edit_text(text, reply_markup=reply_markup)
    except Exception:
        return await call.message.answer(text, reply_markup=reply_markup)


async def _send_start(message: Message):
    text = await db.get_text("start_text", "Натуральный шелк Premium Turkey\nВыберите нужный раздел:")
    photo = await _image_source("start")
    markup = await kb.main_menu()

    if photo:
        try:
            await message.answer_photo(photo=photo, caption=f"<b>{text}</b>", reply_markup=markup)
            return
        except Exception as exc:
            logger.exception("Failed to send start image: %s", exc)

    await message.answer(f"<b>{text}</b>", reply_markup=markup)


def _format_product(product) -> str:
    text = f"<b>{product['name']}</b>\n💰 {int(product['price'])}₽"
    if product["sizes"]:
        text += f"\n📏 Размеры: {product['sizes']}"
    if product["colors"]:
        text += f"\n🎨 Цвета: {product['colors']}"
    if product["material"]:
        text += f"\n🧵 Материал: {product['material']}"
    if product["country"]:
        text += f"\n🌍 Страна: {product['country']}"
    if product["description"]:
        text += f"\n\n{product['description']}"
    return text


async def _show_products(call: CallbackQuery, products, title: str, back_callback: str = "selector"):
    if not products:
        await _send_screen(
            call,
            f"{title}\n\nПодходящих товаров пока нет. Напишите оператору, и мы подберем вариант вручную.",
            kb.selector_kb(await db.get_text("operator_username", "")),
            "selector",
        )
        return

    text = f"{title}\nНайдено товаров: {len(products)}"
    await _send_screen(call, text, kb.products_kb(products, back_callback), "selector")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await db.upsert_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await _send_start(message)


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext):
    await state.clear()
    await _send_start(message)


@router.message(Command("myid"))
async def cmd_myid(message: Message):
    await message.answer(f"🆔 Ваш ID: <code>{message.from_user.id}</code>")


@router.callback_query(F.data == "main")
async def to_main(call: CallbackQuery, state: FSMContext):
    await state.clear()
    text = await db.get_text("start_text", "Натуральный шелк Premium Turkey\nВыберите нужный раздел:")
    await _send_screen(call, f"<b>{text}</b>", await kb.main_menu(), "start")


@router.callback_query(F.data == "catalog")
async def show_catalog(call: CallbackQuery):
    categories = await db.list_visible_categories()
    if not categories:
        await _send_screen(call, "📋 <b>Каталог</b>\nПока нет добавленных товаров.", kb.back_kb(), "catalog")
        return

    await _send_screen(
        call,
        "📋 <b>Каталог</b>\nВыберите категорию:",
        kb.categories_kb(categories),
        "catalog",
    )


@router.callback_query(F.data.startswith("cat:"))
async def show_category(call: CallbackQuery):
    cat_id = int(call.data.split(":")[1])
    category = await db.get_category(cat_id)
    products = await db.list_products(cat_id, include_hidden=False)

    if not category:
        await call.answer("Категория не найдена", show_alert=True)
        return

    if not products:
        await _send_screen(
            call,
            f"<b>{category['name']}</b>\n\nВ этой категории пока нет товаров.",
            kb.categories_kb(await db.list_visible_categories()),
            "catalog",
        )
        return

    await _send_screen(
        call,
        f"<b>{category['name']}</b>\nВыберите товар:",
        kb.products_kb(products, "catalog"),
        "catalog",
    )


@router.callback_query(F.data.startswith("prod:"))
async def show_product(call: CallbackQuery, bot: Bot):
    try:
        await call.answer()
    except Exception:
        pass

    prod_id = int(call.data.split(":")[1])
    product = await db.get_product(prod_id)
    if not product or not product["in_stock"]:
        await call.message.answer("Товар не найден или скрыт.", reply_markup=kb.back_kb())
        return

    text = _format_product(product)
    photo = _product_photo_source(product["photo_file_id"])
    markup = kb.product_kb(product["id"], product["category_id"], await db.get_text("operator_username", ""))

    try:
        if photo:
            await bot.send_photo(call.from_user.id, photo=photo, caption=text, reply_markup=markup)
        else:
            await bot.send_message(call.from_user.id, text, reply_markup=markup)
        try:
            await call.message.delete()
        except Exception:
            pass
    except Exception as exc:
        logger.exception("Failed to send product %s: %s", prod_id, exc)
        await bot.send_message(call.from_user.id, text, reply_markup=markup)


@router.callback_query(F.data.startswith("ask_size:"))
async def ask_size(call: CallbackQuery):
    prod_id = int(call.data.split(":")[1])
    product = await db.get_product(prod_id)
    if not product:
        await call.answer("Товар не найден", show_alert=True)
        return
    operator = await db.get_text("operator_username", "@manager")
    await call.answer("Размеры показаны в карточке. Для точной консультации напишите менеджеру.", show_alert=True)
    await call.message.answer(
        f"📏 <b>{product['name']}</b>\n"
        f"Размеры: {product['sizes'] or 'уточняются'}\n\n"
        f"Консультант: {operator}",
        reply_markup=kb.back_kb(),
    )


@router.callback_query(F.data.startswith("add:"))
async def add_cart(call: CallbackQuery):
    prod_id = int(call.data.split(":")[1])
    product = await db.get_product(prod_id)
    if not product or not product["in_stock"]:
        await call.answer("Товар недоступен", show_alert=True)
        return
    await db.add_to_cart(call.from_user.id, prod_id)
    await call.answer("✅ Добавлено в корзину", show_alert=True)


@router.callback_query(F.data.startswith("rm:"))
async def rm_cart(call: CallbackQuery):
    prod_id = int(call.data.split(":")[1])
    await db.remove_from_cart(call.from_user.id, prod_id)
    await show_cart(call)


@router.callback_query(F.data == "clear_cart")
async def clear_cart(call: CallbackQuery):
    await db.clear_cart(call.from_user.id)
    await show_cart(call)


@router.callback_query(F.data == "cart")
async def show_cart(call: CallbackQuery):
    items = await db.get_cart(call.from_user.id)
    pay = await db.get_payment_info()

    if not items:
        text = "🛒 <b>Корзина пуста</b>"
    else:
        total = sum(item["price"] * item["qty"] for item in items)
        lines = ["🛒 <b>Ваша корзина</b>\n"]
        for item in items:
            lines.append(f"• {item['name']} x{item['qty']} = {int(item['price'] * item['qty'])}₽")
        lines.append(f"\n<b>Итого: {int(total)}₽</b>")
        lines.append("\n<b>Реквизиты для оплаты:</b>")
        lines.append(f"Карта: <code>{pay['card']}</code>")
        lines.append(f"Получатель: {pay['holder']}")
        lines.append(f"Банк: {pay['bank']}")
        text = "\n".join(lines)

    await _send_screen(call, text, kb.cart_kb(items), "cart")


@router.callback_query(F.data == "checkout")
async def checkout(call: CallbackQuery, state: FSMContext):
    items = await db.get_cart(call.from_user.id)
    if not items:
        await call.answer("Корзина пуста", show_alert=True)
        return

    await state.clear()
    await state.set_state(OrderForm.name)
    await call.answer()
    await call.message.answer("Введите ваше <b>имя</b>:")


@router.message(OrderForm.name)
async def order_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if not name:
        await message.answer("Имя не должно быть пустым. Введите имя:")
        return
    await state.update_data(name=name)
    await state.set_state(OrderForm.phone)
    await message.answer("Введите <b>телефон</b>:", reply_markup=kb.phone_kb())


@router.message(OrderForm.phone)
async def order_phone(message: Message, state: FSMContext):
    phone = message.contact.phone_number if message.contact else (message.text or "").strip()
    if not phone:
        await message.answer("Телефон не должен быть пустым. Введите телефон:")
        return

    await state.update_data(phone=phone)
    data = await state.get_data()
    items = await db.get_cart(message.from_user.id)
    total = sum(item["price"] * item["qty"] for item in items)
    items_text = "\n".join(f"• {item['name']} x{item['qty']}" for item in items)
    await state.set_state(OrderForm.confirm)
    await message.answer(
        "<b>Проверьте заказ</b>\n\n"
        f"Имя: {data['name']}\n"
        f"Телефон: {phone}\n\n"
        f"{items_text}\n\n"
        f"<b>Итого: {int(total)}₽</b>",
        reply_markup=kb.order_confirm_kb(),
    )


@router.callback_query(OrderForm.confirm, F.data == "order_confirm")
async def order_confirm(call: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    items = await db.get_cart(call.from_user.id)
    if not items:
        await state.clear()
        await call.answer("Корзина пуста", show_alert=True)
        return

    total = sum(item["price"] * item["qty"] for item in items)
    items_text = "; ".join(f"{item['name']} x{item['qty']}" for item in items)
    order_id = await db.create_order(
        {
            "user_id": call.from_user.id,
            "name": data.get("name"),
            "phone": data.get("phone"),
            "delivery": "Почта России / Ozon / самовывоз уточняется с менеджером",
            "items": items_text,
            "total": total,
            "status": "awaiting_payment",
        }
    )
    await db.clear_cart(call.from_user.id)
    await state.clear()

    pay = await db.get_payment_info()
    operator = await db.get_text("operator_username", "@manager")
    await call.answer("✅ Заказ создан", show_alert=True)
    await call.message.answer(
        f"✅ <b>Заказ #{order_id} создан</b>\n"
        "Статус: ожидает оплаты.\n\n"
        "<b>Реквизиты:</b>\n"
        f"Карта: <code>{pay['card']}</code>\n"
        f"Получатель: {pay['holder']}\n"
        f"Банк: {pay['bank']}\n\n"
        f"После оплаты отправьте чек менеджеру: {operator}",
        reply_markup=kb.back_kb(),
    )

    admins = set(ADMIN_IDS)
    admins.update(admin["user_id"] for admin in await db.list_admins())
    for admin_id in admins:
        try:
            await bot.send_message(
                admin_id,
                f"🆕 <b>Заказ #{order_id}</b>\n"
                f"Статус: awaiting_payment\n"
                f"👤 {data.get('name')}\n"
                f"📞 {data.get('phone')}\n"
                f"💰 {int(total)}₽\n\n{items_text}",
            )
        except Exception:
            pass


@router.callback_query(F.data == "info")
async def show_info(call: CallbackQuery):
    await _send_screen(call, "ℹ️ <b>Информация</b>", kb.info_kb(), "info")


@router.callback_query(F.data.startswith("info:"))
async def info_page(call: CallbackQuery):
    key = call.data.split(":")[1]
    operator = await db.get_text("operator_username", "@manager")
    texts = {
        "addr": ("shop_addresses", "📍 Адреса"),
        "schedule": ("shop_schedule", "🕐 График работы"),
        "delivery": ("delivery_info", "🚚 Доставка"),
        "pay": ("payment_info", "💳 Оплата"),
        "inst": ("instagram_url", "📷 Instagram"),
        "operator": ("operator_username", "💬 Оператор"),
    }

    if key not in texts:
        await _send_screen(call, "Раздел не найден", kb.info_kb(), "info")
        return

    db_key, label = texts[key]
    value = await db.get_text(db_key)
    if key == "inst" and value.startswith("http"):
        value = f'<a href="{value}">{value}</a>'
    if key == "operator" and operator:
        value = operator

    await _send_screen(call, f"<b>{label}</b>\n\n{value}", kb.info_kb(), "info")


@router.callback_query(F.data == "selector")
async def show_selector(call: CallbackQuery, state: FSMContext):
    await state.clear()
    text = "🔎 <b>Подбор товара</b>\nВыберите параметр, по которому подобрать товары:"
    await _send_screen(call, text, kb.selector_kb(await db.get_text("operator_username", "")), "selector")


@router.callback_query(F.data == "sel:size")
async def selector_size_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(SelectorForm.size)
    await call.answer()
    await call.message.answer("Введите размер, например: <b>S</b>, <b>M</b>, <b>75B</b>, <b>80C</b>.")


@router.message(SelectorForm.size)
async def selector_size_result(message: Message, state: FSMContext):
    size = (message.text or "").strip()
    await state.clear()
    if not size:
        await message.answer("Размер не должен быть пустым.", reply_markup=kb.back_kb())
        return

    products = await db.find_products(size=size)
    if not products:
        await message.answer("По этому размеру товары не найдены.", reply_markup=kb.back_kb())
        return
    await message.answer(
        f"📏 <b>Подбор по размеру: {size}</b>\nНайдено товаров: {len(products)}",
        reply_markup=kb.products_kb(products, "selector"),
    )


@router.callback_query(F.data == "sel:color")
async def selector_color(call: CallbackQuery):
    await _send_screen(call, "🎨 <b>Выберите цвет</b>", kb.color_selector_kb(), "selector")


@router.callback_query(F.data == "sel:price")
async def selector_price(call: CallbackQuery):
    await _send_screen(call, "💰 <b>Выберите диапазон цены</b>", kb.price_selector_kb(), "selector")


@router.callback_query(F.data == "sel:material")
async def selector_material(call: CallbackQuery):
    await _send_screen(call, "🧵 <b>Выберите материал</b>", kb.material_selector_kb(), "selector")


@router.callback_query(F.data == "sel:gift")
async def selector_gift(call: CallbackQuery):
    products = await db.find_products(price_min=2000, limit=20)
    await _show_products(call, products, "🎁 <b>Подборка для подарка</b>")


@router.callback_query(F.data.startswith("sel_filter:"))
async def selector_filter(call: CallbackQuery):
    parts = call.data.split(":")
    kind = parts[1]
    if kind == "color":
        value = parts[2]
        products = await db.find_products(color=value)
        await _show_products(call, products, f"🎨 <b>Подбор по цвету: {value}</b>")
    elif kind == "material":
        value = parts[2]
        products = await db.find_products(material=value)
        await _show_products(call, products, f"🧵 <b>Подбор по материалу: {value}</b>")
    elif kind == "price":
        price_min = float(parts[2])
        price_max = float(parts[3])
        products = await db.find_products(price_min=price_min, price_max=price_max)
        await _show_products(call, products, f"💰 <b>Подбор по цене: {int(price_min)}-{int(price_max)} ₽</b>")
    else:
        await call.answer("Фильтр не найден", show_alert=True)


@router.message(F.text)
async def product_search(message: Message):
    query = (message.text or "").strip()
    if len(query) < 2 or query.startswith("/"):
        return

    products = await db.find_products(query_text=query, limit=10)
    if not products:
        return

    await message.answer(
        f"🔍 Нашла похожие товары по запросу: <b>{query}</b>",
        reply_markup=kb.products_kb(products, "catalog"),
    )
