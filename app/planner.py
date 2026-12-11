"""Choose the publication content using the existing palette and rotation rules."""
import palette
from library import sku_of

MIN_GAP = 4
NEWS_SLIDES = 10
SELECTION_CARDS = 9
GRID_CROP = 0.125


def recent(history, key, n=MIN_GAP):
    out = set()
    for record in history[-n:]:
        value = record.get(key)
        out.update(value if isinstance(value, list) else [value])
    return out


def last_used(history, key, value):
    for i in range(len(history) - 1, -1, -1):
        previous = history[i].get(key)
        if value == previous or (isinstance(previous, list) and value in previous):
            return len(history) - i
    return 10 ** 6


def interior_kinds(lib):
    kinds = {}
    for name, template in lib.templates['interiors'].items():
        if template.get('disabled'):
            continue
        shapes = {slot[0] for slot in template['slots']}
        if len(shapes) == 1:
            kinds.setdefault((len(template['slots']), shapes.pop()), []).append(name)
    return kinds


def fits_grid(template, size=None):
    size = size or template.get('size', [2048])[0]
    left, right = size * (GRID_CROP + 0.02), size * (1 - GRID_CROP - 0.02)
    return all(slot[1][0] >= left and slot[1][2] <= right for slot in template['slots'])


def plan(lib, history):
    features, pool = lib.feat, lib.paintings
    issues, warnings = {}, []
    seen = set().union(*(recent(history, key, 2) for key in ('reel_sku', 'photo_sku', 'news_first')))
    valid = [asset for asset in lib.reels if lib.reel_sku(asset) in features]
    shapes = {shape: {sku for sku in pool if pool[sku]['shape'] == shape} for shape in ('round', 'rect')}

    def can_pair(asset, excluded):
        sku = sku_of(asset)
        return sku in pool and bool(shapes[pool[sku]['shape']] - {sku, excluded})

    def colour(asset):
        return features[sku_of(asset)]

    def row_fit(asset):
        reel_sku = lib.reel_sku(asset)
        reel_colour = [features[reel_sku]]
        photos = [palette.group_distance(reel_colour, colour(photo)) for photo in lib.photos
                  if sku_of(photo) != reel_sku and sku_of(photo) not in seen
                  and photo not in recent(history, 'photo') and can_pair(photo, reel_sku)]
        news = [palette.group_distance(reel_colour, features[sku]) for sku in pool
                if sku != reel_sku and sku not in seen]
        return min(photos, default=1) + min(news, default=1)

    reel = None
    if valid:
        fresh = [asset for asset in valid if asset not in recent(history, 'reel')
                 and lib.reel_sku(asset) not in recent(history, 'reel_sku')]
        eligible = [asset for asset in fresh if lib.reel_sku(asset) not in seen] or fresh
        if eligible:
            def age(asset):
                exact = last_used(history, 'reel', asset)
                if asset in lib.channel_reels:
                    return min(exact, last_used(history, 'reel_sku', lib.reel_sku(asset)), 50)
                return min(exact, 50)

            oldest = max(age(asset) for asset in eligible)
            tier = [asset for asset in eligible if age(asset) >= oldest - 1]
        else:
            def last_repeated(asset):
                age = last_used(history, 'reel_sku', lib.reel_sku(asset))
                if asset in lib.channel_reels:
                    message_age = last_used(history, 'reel', asset)
                    return min(age, message_age), message_age
                return age, 0

            oldest = max(last_repeated(asset) for asset in valid)
            tier = [asset for asset in valid if last_repeated(asset) == oldest]
            warnings.append('Для рілса немає доступного відео поза останніми 4 публікаціями. Обрано картину, яка виходила найдавніше.')
        reel = min(tier, key=row_fit)
    else:
        issues['reel'] = 'немає доступного відео з даними картини на сайті'

    reel_sku = lib.reel_sku(reel) if reel else None
    anchor = [features[reel_sku]] if reel else []
    possible = [asset for asset in lib.photos if sku_of(asset) != reel_sku and can_pair(asset, reel_sku)]
    photos = [asset for asset in possible if asset not in recent(history, 'photo')
              and sku_of(asset) not in recent(history, 'photo_sku') and sku_of(asset) not in seen]
    if not photos:
        photos = possible

    def distance(colours, sku):
        return palette.group_distance(colours, features[sku]) if colours else 0

    photo = min(photos, key=lambda asset: distance(anchor, sku_of(asset)) -
                0.003 * min(last_used(history, 'photo', asset), 20)) if photos else None
    photo_sku = sku_of(photo) if photo else None
    if photo:
        anchor.append(colour(photo))
    else:
        issues['selection'] = 'немає доступного фото зі зйомки та іншої картини тієї ж форми для першої картки'

    busy = {sku for sku in (reel_sku, photo_sku) if sku}
    left_card = None
    if photo_sku:
        same_shape = shapes[pool[photo_sku]['shape']] - busy
        partner = min(sorted(same_shape), key=lambda sku: distance([features[photo_sku]], sku)
                      - 0.01 * min(last_used(history, 'selection', sku), 10))
        left_card = [photo_sku, partner]

    kinds = interior_kinds(lib)

    def fit(count, shape):
        return any(fits_grid(lib.templates['interiors'][name]) for name in kinds.get((count, shape), []))

    def free(items):
        return not (set(items) & (busy | seen | recent(history, 'news_first')))

    def tones(items):
        return sum(distance(anchor, sku) for sku in items) / len(items) if items else 0

    previous_count = len(history[-1].get('news_first') or []) if history else 1
    want_first = 2 if previous_count == 1 else 1
    singles = [[sku] for sku, product in pool.items() if fit(1, product['shape']) and free([sku])]
    duos = [entry for entry in lib.sets if len(entry['items']) == 2 and fit(2, entry['shape']) and free(entry['items'])]
    first_set = None
    first = []
    if duos and (want_first == 2 or not singles):
        first_set = min(duos, key=lambda entry: tones(entry['items']))
        first = list(first_set['items'])
    elif singles:
        first = min(singles, key=lambda items: tones(items) - (0.1 if pool[items[0]]['new'] else 0))
    busy.update(first)

    def kit_score(entry, used):
        return (tones(entry['items']) + (0.3 if last_used(history, 'news_sets', entry['sku']) <= 2 else 0)
                - (0.1 if any(pool[sku]['new'] for sku in entry['items']) else 0)
                + 0.5 * len(used & set(entry['items'])))

    chosen, used_items = [], set(busy)
    size = 3 if len(first) == 2 else 2
    left = [entry for entry in lib.sets if entry is not first_set
            and (not entry['items'] or (len(entry['items']), entry['shape']) in kinds)]
    while left and len(chosen) < NEWS_SLIDES - bool(first):
        usable = [entry for entry in left
                  if not entry['items'] or not set(entry['items']) <= used_items]
        candidates = [entry for entry in usable if len(entry['items']) == size] or usable
        if not candidates:
            break
        entry = min(candidates, key=lambda candidate: kit_score(candidate, used_items))
        left.remove(entry)
        chosen.append(entry)
        used_items.update(entry['items'])
        size = 5 - size
    if not first and not chosen:
        issues['news'] = 'немає доступних картин або наборів для слайдів'

    cards = []
    if left_card:
        cards.append(left_card)
        used = busy | set(left_card)
        candidates = sorted((sku for sku in pool if sku not in used),
                            key=lambda sku: distance([features[photo_sku]], sku)
                            - 0.01 * min(last_used(history, 'selection', sku), 10))

        def pairs(shape):
            group = [sku for sku in candidates if pool[sku]['shape'] == shape]
            return [[group[i], group[i + 1]] for i in range(0, len(group) - 1, 2)]

        groups = {shape: pairs(shape) for shape in ('round', 'rect')}
        alternate = {'round': 'rect', 'rect': 'round'}
        wanted = alternate[pool[photo_sku]['shape']]
        while len(cards) < SELECTION_CARDS:
            bucket = groups[wanted] or groups[alternate[wanted]]
            if not bucket:
                break
            cards.append(bucket.pop(0))
            wanted = alternate[wanted]
    return {'reel': reel, 'photo': photo, 'reel_sku': reel_sku, 'photo_sku': photo_sku,
            'news_first': first, 'news_sets': ([first_set['sku']] if first_set else []) + [s['sku'] for s in chosen],
            'selection': [sku for pair in cards for sku in pair], 'cards': cards,
            '_sets': chosen, '_first_set': first_set, '_issues': issues, '_warn': warnings}
