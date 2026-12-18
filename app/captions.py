"""Public Instagram captions. Product data comes from the current site catalog."""
from decimal import Decimal, ROUND_HALF_UP

from accessories import ITEMS, WINTER
from library import IDEYKA, OWN, maker, price_of


KIT_INFO = """У картину для малювання входять:
- полотно, натягнуте на підрамник, з нанесеною пронумерованою схемою;
- 3 пензлі різної товщини;
- акрилові пронумеровані фарби."""
MIXED_KIT = 'Склад набору залежить від виробника - уточнюйте в директ \U0001F48C'


def kit_info(products):
    makers = {maker(product['articul']) for product in products}
    if makers == {IDEYKA}:
        return KIT_INFO
    if makers == {OWN} or makers == {'Brushme'}:
        sheet = 'друкований' if makers == {OWN} else 'електронний, за QR-кодом'
        return KIT_INFO[:-1] + ';\n- кріплення до стіни;\n- контрольний лист (' + sheet + ').'
    return MIXED_KIT


CAROUSEL_END = """\U0001F4CDМи знаходимось в м. Одеса (доступний самовивіз)
\U0001F69BНадсилаємо щоденно по Україні та закордон

Для замовлення звертайтесь у директ\U0001F48C"""

CLASSIC_HEAD = 'Оновлена підбірка сюжетів від Art by Numbers\U0001F924 у каруселі \U0001F449\U0001F3FB'
AUTHOR_HEAD = 'Авторські сюжети Art by Numbers\U0001F924 у каруселі \U0001F449\U0001F3FB'
PREMIUM_HEAD = 'Преміум подарункові набори Art by Numbers \U0001F381 у каруселі \U0001F449\U0001F3FB'
ASSORTMENT_HEADS = (
    'Більше сюжетів з нашого каталогу \U0001F60D Все в наявності, гортайте карусель \U0001F449\U0001F3FB',
    'Каталог картин за номерами в наявності \U0001F60D Гортайте карусель \U0001F449\U0001F3FB',
)
COLLAGE_HEAD = 'Підбірка картин за номерами, які є в наявності на сьогодні'
PREMIUM_INTRO = (
    'Все необхідне для малювання плюс аксесуари, які нададуть готовій картині завершеного вигляду. '
    'А завдяки брендовій коробці набір стане чудовим подарунком для себе або близьких \U0001F499'
)
PREMIUM_KIT = """\u2728 Що входить до преміум набору:
- подарункова брендована коробка;
- полотно, натягнуте на підрамник, з нанесеною пронумерованою схемою;
- акрилові фарби з нумерацією, готові до використання;
- 3 пензлі різної товщини та кріплення до стіни;
- акриловий глянцевий лак (20 мл) - додасть роботі блиску та захистить покриття;
- спонж для нанесення лаку."""

NEWS_HEAD = """Новинки \U0001F60D Картини за номерами від @art_bynumbers_ua \U0001F469\U0001F3FB\u200D\U0001F3A8

\U0001F525Набором дешевше\U0001F525:

{lines}

*Кожну картину можна придбати окремо, деталі уточнюйте в директ \U0001F48C

{kit}"""

REEL_HEAD = """Наш бестселер, картина за номерами\U0001F929 — «{name}»

Надихайся та малюй разом з нами \U0001F469\u200D\U0001F3A8

{kit}

Розмір: {size}
Ціна: \U0001F3F7\uFE0F{price} грн"""

REEL_END = """Ми знаходимось в м. Одеса (доступний самовивіз)
Надсилаємо щоденно по Україні та закордон \U0001F69B

Для оформлення замовлення або отримання додаткової інформації звертайтесь у директ\U0001F48C"""

LIMIT = 2200


def price_text(price):
    return str(Decimal(str(price)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def selection(paintings, products, style='classic', assortment_title=0):
    groups = {}
    for number, painting in enumerate(paintings, 2):
        pair = painting['size'], painting['price']
        groups.setdefault(pair, []).append(str(number))
    lines = []
    for (size, price), numbers in groups.items():
        index = f'№{", ".join(numbers)} - ' if len(groups) > 1 else ''
        lines.append(f'{index}{size} - \U0001F3F7\uFE0F{price_text(price)} грн')
    prices = '\n'.join(lines)
    if style == 'premium':
        return '\n\n'.join((PREMIUM_HEAD, PREMIUM_INTRO, prices, PREMIUM_KIT))
    if style == 'assortment_cards':
        detail = 'номер' if len(groups) > 1 else 'нам'
        cta = f'Такі картини розбирають швидко, тож якщо сподобалась - пишіть {detail} у директ \U0001F48C'
        return '\n\n'.join((ASSORTMENT_HEADS[assortment_title], prices, kit_info(products), cta))
    head = AUTHOR_HEAD if style == 'author' else CLASSIC_HEAD
    return '\n\n'.join((head, prices, kit_info(products)))


def news(set_slides, products):
    groups = {}
    for number, price in set_slides:
        groups.setdefault(price_text(price), []).append(str(number))
    lines = '\n'.join(f'\U0001F3F7\uFE0F{price} грн - набір {",".join(numbers)}' for price, numbers in groups.items())
    if not lines:
        return NEWS_HEAD.replace('\U0001F525Набором дешевше\U0001F525:\n\n{lines}\n\n', '').format(kit=kit_info(products))
    return NEWS_HEAD.format(lines=lines, kit=kit_info(products))


def reel(info, product):
    return REEL_HEAD.format(kit=kit_info([product]), name=info['name'], size=info['size'], price=price_text(info['price']))

def assortment(collages):
    intro = (
        COLLAGE_HEAD + ' \U0001F60D '
        'Гортайте колажі \u27A1\uFE0F і пишіть у директ номер колажу і картини, '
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
    return '\n\n'.join((intro, '\n'.join(lines), MIXED_KIT))


class CaptionLengthError(RuntimeError):
    report_detail = 'опис перевищує 2200 знаків навіть без основних аксесуарів'


def with_products(kind, start, products, accessories, winter):
    def block(heading, skus, names):
        lines = [f'• {names[sku]} \U0001F3F7\uFE0F{price_text(price_of(products[sku]))} грн' for sku in skus]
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
