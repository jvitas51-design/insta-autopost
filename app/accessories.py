"""Accessory stock, rotation and caption blocks."""
import random

from library import dimensions, price_of


ITEMS = {
    'ABN0020P': 'Акриловий лак 20 мл',
    'ABN0050': 'Акриловий лак 50 мл',
    'SP15': 'Спонж для лаку',
    'M14': 'Мольберт-тринога',
    'M01': 'Регульований портативний мольберт',
    'RN88': 'Багетна рамка',
    'DBS-003': 'Набір пензлів для деталізації',
    'ABN-KR01': 'Подарункова коробка',
    'PD-010': 'Підставка для пензликів',
    'KUB-0010': 'Склянка-непроливайка',
    'H777': 'Настільний хендхолдер',
    'KL6968799': 'Одноразовий прозорий фартух',
}
WINTER = {'PK-4XL': 'Новорічний подарунковий пакет', '2715-8': 'Новорічна листівка'}
EXCLUSIVE = {sku: group for group in (('ABN0020P', 'ABN0050'), ('M14', 'M01')) for sku in group}


def usable(products, sku):
    return sku in products and type(price_of(products[sku])) in (int, float)


PREMIUM_EXCLUSIONS = {'ABN0020P', 'ABN0050', 'SP15', 'ABN-KR01'}


def blocks(products, artworks, previous, used, date, *, premium=False):
    has_frame_size = any(tuple(sorted(dimensions(p.get('size'))[:2])) == (40, 50) for p in artworks)
    candidates = [sku for sku in ITEMS if usable(products, sku) and (sku != 'RN88' or has_frame_size)]
    if premium:
        candidates = [sku for sku in candidates if sku not in PREMIUM_EXCLUSIONS]
    random.shuffle(candidates)
    candidates.sort(key=lambda sku: (sku in previous, sku in used))
    groups = set()
    chosen = []
    for sku in candidates:
        group = EXCLUSIVE.get(sku, (sku,))
        if group not in groups:
            groups.add(group)
            chosen.append(sku)
        if len(chosen) == 4:
            break
    winter = [sku for sku in WINTER if usable(products, sku)] if date.month in (12, 1, 2) else []
    return chosen, winter
