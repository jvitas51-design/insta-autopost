"""Public Instagram captions. Product data comes from the current site catalog."""
from decimal import Decimal, ROUND_HALF_UP

from accessories import ITEMS, WINTER
from library import price_of


KIT_INFO = """У картину для малювання входять:
- бавовняне полотно на дерев’яному підрамнику з нанесеною пронумерованою схемою майбутньої картини;
- кисті різної товщини;
- акрилові пронумеровані фарби;
- кріплення до стіни (не у всіх наборах, уточнюйте);
- контрольний лист."""

CAROUSEL_END = """📍Ми знаходимось в м. Одеса (доступний самовивіз)
🚛Надсилаємо щоденно по Україні та закордон

Для замовлення звертайтесь у дірект💌"""

SELECTION = """Оновлена підбірка сюжетів🤤 у каруселі 👉🏻

Номер картини вказаний у кутку біля неї на фото

{lines}

""" + KIT_INFO

NEWS_HEAD = """Новинки 😍 Картини за номерами від @art_bynumbers_ua 👩🏻‍🎨

🔥Набором дешевше🔥:

{lines}

*Кожну картину можна придбати окремо, деталі уточнюйте в дірект 💌

""" + KIT_INFO

REEL_HEAD = """Наш бестселер, картина за номерами🤩 — «{name}»

Надихайся та малюй разом з нами 👩‍🎨

У набір для малювання входять:
- бавовняне полотно на дерев’яному підрамнику з нанесеною пронумерованою схемою майбутньої картини;
- кисті різної товщини;
- акрилові пронумеровані фарби;
- кріплення до стіни для готової картини

Розмір: {size}
Ціна: 🏷️{price} грн"""

REEL_END = """Ми знаходимось в м. Одеса (доступний самовивіз)
Надсилаємо щоденно по Україні та закордон 🚛

Для оформлення замовлення або отримання додаткової інформації звертайтесь у дірект💌"""

LIMIT = 2200


def price_text(price):
    return str(Decimal(str(price)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def selection(paintings):
    groups = {}
    for number, painting in enumerate(paintings, 1):
        groups.setdefault((painting['size'], painting['price']), []).append(f'№{number}')
    lines = '\n'.join(f'{", ".join(numbers)} - {size} - {price_text(price)} грн'
                      for (size, price), numbers in groups.items())
    return SELECTION.format(lines=lines)


def news(set_slides):
    groups = {}
    for number, price in set_slides:
        groups.setdefault(price_text(price), []).append(str(number))
    lines = '\n'.join(f'🏷️{price} грн - набір {",".join(numbers)}' for price, numbers in groups.items())
    if not lines:
        return NEWS_HEAD.replace('🔥Набором дешевше🔥:\n\n{lines}\n\n', '')
    return NEWS_HEAD.format(lines=lines)


def reel(info):
    return REEL_HEAD.format(name=info['name'], size=info['size'], price=price_text(info['price']))

def assortment(collages):
    intro = (
        'Підбірка картин за номерами, які є в наявності на сьогодні \U0001F60D '
        'Гортайте колажі \u27A1\uFE0F і пишіть у дірект номер колажу і картини, '
        'яка сподобалась \U0001F48C'
    )
    lines = []
    for slide, collage in enumerate(collages, 1):
        groups = {}
        for number, painting in enumerate(collage.paintings, 1):
            groups.setdefault(painting.pair, []).append(f'№{number}')
        prefix = f'\U0001F3F7\uFE0F Колаж {slide}'
        if len(groups) == 1:
            (size, price), = groups
            lines.append(f'{prefix} - {size} - {price_text(price)} грн')
        else:
            prices = '; '.join(f'{", ".join(numbers)} - {size} - {price_text(price)} грн'
                               for (size, price), numbers in groups.items())
            lines.append(f'{prefix}: {prices}')
    return intro + '\n\n' + '\n'.join(lines)


class CaptionLengthError(RuntimeError):
    report_detail = 'опис перевищує 2200 знаків навіть без основних аксесуарів'


def with_products(kind, start, products, accessories, winter):
    def block(heading, skus, names):
        lines = [f'• {names[sku]} 🏷️{price_text(price_of(products[sku]))} грн' for sku in skus]
        return '\n'.join([heading, '', *lines]) if lines else ''

    accessories = list(accessories)
    festive = block('Святкове пакування:', winter, WINTER)
    end = REEL_END if kind == 'reel' else CAROUSEL_END
    while True:
        extra = block('Додатково можна придбати:', accessories, ITEMS)
        caption = '\n\n'.join(section for section in (start, extra, festive, end) if section)
        if len(caption) <= LIMIT:
            return caption, accessories + list(winter)
        if not accessories:
            raise CaptionLengthError()
        accessories.pop()
