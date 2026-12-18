"""Catalogue rules shared by custom news bundles and their local preview."""
from collections import Counter, defaultdict
from decimal import Decimal
from functools import lru_cache
from itertools import combinations
from math import comb

from artwork_titles import artwork_title, pair_conflict

CUSTOM_PREFIX = 'custom:'


def identity(items):
    return tuple(sorted(items))


def custom_items(sku):
    return tuple(sku[len(CUSTOM_PREFIX):].split('|')) if sku and sku.startswith(CUSTOM_PREFIX) else ()


def news_bundles(lib):
    """Use the same eligibility and order-independent composition as the preview."""
    cached = getattr(lib, '_news_bundles', None)
    if cached is not None:
        return cached
    candidates, _ = collect(lib, lib.products.values())
    entries = {identity(entry['items']): entry for entry in lib.sets if entry['items']}
    for item in candidates:
        skus = item['skus']
        total = sum(Decimal(str(lib.details(sku)['price'])) for sku in skus) - 30 * len(skus)
        price = int(total) if total == total.to_integral_value() else float(total)
        entries[skus] = {'sku': CUSTOM_PREFIX + '|'.join(skus), 'items': list(skus), 'price': price}
    lib._news_bundles = tuple(entries.values())
    return lib._news_bundles


NON_THEMES = {
    'kruhli-kartyny', 'kartyny-na-chornomu-polotni', 'kartyny-z-neonovymy-farbamy',
    'kartyny-poza-kolektsiiamy',
}


def marketplace_sets(products):
    existing = set()
    for product in products:
        if product.get('kind') != 'kit':
            continue
        skus = []
        for part in product.get('kitProducts') or ():
            sku = (part.get('product') or {}).get('articul')
            qty = part.get('amount') or 1
            if sku and type(qty) is int and qty > 0:
                skus.extend([sku] * qty)
        if len(skus) in (2, 3):
            existing.add(tuple(sorted(skus)))
    return existing


def sizes(entry, dimensions):
    dims = dimensions(entry['product'].get('size'))
    if entry['shape'] == 'round':
        return ('коло', dims[0]) if dims and dims[0] > 0 else None
    if len(dims) < 2 or min(dims[:2]) <= 0:
        return None
    a, b = sorted(dims[:2])
    shape = 'квадрат' if a == b else 'прямокутник'
    if (entry['orientation'] == 'square') != (a == b):
        return None
    return shape, a, b


def collect(lib, products):
    from assortment import collage_style
    from library import art_style, dimensions
    from palette import ROW_LIMIT, row_distance

    groups = defaultdict(list)
    shapes = {}
    styles, titles = {}, {}
    for sku, entry in lib.paintings.items():
        if sku not in lib.feat:
            continue
        shape = sizes(entry, dimensions)
        if not shape:
            continue
        shapes[sku] = shape
        product = entry['product']
        tags = product.get('categories') or ()
        style = collage_style(product)
        if style is None:
            style = art_style(product)
            if any(tag.endswith('/kartyny-dlia-ditei') for tag in tags):
                style = 'мультяшна'
        styles[sku] = style
        titles[sku] = artwork_title(product)
        for tag in tags:
            if tag in lib.leaf_categories and tag.rsplit('/', 1)[-1] not in NON_THEMES:
                groups[tag].append(sku)

    @lru_cache(maxsize=None)
    def pair_distance(left, right):
        return row_distance(lib.feat[left], lib.feat[right])

    existing = marketplace_sets(products)
    counts = {}
    valid = {}
    for count in (2, 3):
        memberships = defaultdict(set)
        for tag, group in groups.items():
            for combo in combinations(sorted(set(group)), count):
                memberships[combo].add(tag)
        passed = Counter()
        passed['та сама кінцева тема'] = len(memberships)
        for combo, themes in memberships.items():
            shape = shapes[combo[0]]
            if any(shapes[sku] != shape for sku in combo[1:]):
                continue
            passed['той самий розмір і форма'] += 1
            identities = frozenset(map(lib.identity, combo))
            if len(identities) != count:
                continue
            passed['різні сюжети'] += 1
            if any(pair_conflict(left, right, titles[left], titles[right]) for left, right in combinations(combo, 2)):
                continue
            passed['сумісні артикули й назви'] += 1
            if combo in existing:
                continue
            passed['відсутність готового набору на сайті'] += 1
            classes = {styles[sku] for sku in combo}
            if classes.intersection({'мультяшна', 'мультяшна й дитяча'}) and 'реалістична' in classes:
                continue
            passed['сумісність дитячих і реалістичних сюжетів'] += 1
            distances = tuple((left, right, pair_distance(left, right)) for left, right in combinations(combo, 2))
            if max(x[2] for x in distances) > ROW_LIMIT:
                continue
            passed['кольорова відстань до 0,215'] += 1
            valid[combo] = dict(skus=combo, identities=identities, shape=shape, themes=themes,
                                distances=distances, new=sum(bool(lib.paintings[sku]['new']) for sku in combo))
        counts[count] = {'після загального відбору картин': comb(len(shapes), count), **passed}
    return list(valid.values()), counts
