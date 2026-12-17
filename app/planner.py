"""Choose row content using the site palette, recent history and the grid layout."""
from collections import defaultdict
from itertools import combinations, product
from functools import lru_cache

import interiors

import palette
from library import IDEYKA, art_style, base_sku, sku_of
from assortment import THEMES

MIN_GAP = 4
NEWS_SLIDES = 10
MIN_NEWS_SLIDES = 5
NEWS_KIT_GAP = 2
SELECTION_CARDS = 9
MIN_CARDS = 5
GRID_CROP = 0.125


def recent(history, key, n=MIN_GAP):
    out = set()
    for record in history[-n:]:
        value = record.get(key)
        out.update(value if isinstance(value, list) else [value])
    return out


def kit_artwork(lib, sku):
    product = lib.products.get(sku, {})
    items = [part['product']['articul'] for part in product.get('kitProducts') or ()
             if (part.get('product') or {}).get('articul')]
    return items or lib.legacy_kit_artwork.get(sku, {}).get('artwork', ())


def recent_artwork(lib, history):
    used = {}
    for row in history[-3:]:
        groups = row.get('artwork_by_post')
        if groups is None:
            groups = {key: row.get(key) or [] for key in ('selection','news_first','assortment_skus','photo_sku','reel_sku')}
        groups = dict(groups)
        if row.get('news_slide_artwork'):
            groups['news_slides'] = [sku for slide in row['news_slide_artwork'] for sku in slide]
        else:
            groups['kit_parts'] = [item for sku in row.get('news_sets') or () for item in kit_artwork(lib, sku)]
        for kind, skus in groups.items():
            for sku in ([skus] if isinstance(skus,str) else skus):
                used[lib.identity(sku)] = (row.get('date') or 'попередній постинг', sku, kind)
    return used


def theme_paths(lib, product):
    categories = (product.get('categories') or ())
    return {path for path in categories if path in lib.leaf_categories
            and path.rsplit('/',1)[-1] in THEMES}


def last_used(history, key, value):
    for i in range(len(history) - 1, -1, -1):
        previous = history[i].get(key)
        if value == previous or (isinstance(previous, list) and value in previous):
            return len(history) - i
    return 10 ** 6


def colour_distance(colours, feature):
    return palette.group_distance(colours, feature) if colours else 0


def other_version(sku, block):
    base = base_sku(sku)
    return (base if sku != base else sku + 'P') in block


def carousel_pool(lib, style, excluded):
    result = {}
    for sku, entry in lib.card_paintings.items():
        if lib.identity(sku) in excluded or entry['card_error']:
            continue
        if style == 'premium':
            match = entry['premium']
        elif style == 'assortment_cards':
            match = entry['maker'] in ('Brushme', IDEYKA) and not entry['premium']
        else:
            match = entry['owned'] and (style != 'author' or entry['author'])
        if match:
            result[sku] = entry
    lib.load_features(result)
    return {sku: entry for sku, entry in result.items() if sku in lib.feat}


def photo_options(lib, history, pool, style, forbidden):
    suffix = 'P' if style == 'premium' else ''
    blocked = recent(history, 'photo') | recent(history, 'carousel_photos')
    blocked_skus = {base_sku(sku) for sku in recent(history, 'photo_sku') if sku}
    blocked_skus.update(sku_of(asset) for asset in blocked if asset)
    return [(asset, sku_of(asset) + suffix) for asset in lib.photos
            if asset not in blocked and sku_of(asset) not in blocked_skus and lib.identity(sku_of(asset) + suffix) not in forbidden
            and sku_of(asset) + suffix in pool]


def reel_options(lib, history, forbidden):
    valid = [asset for asset in lib.reels if lib.reel_sku(asset) in lib.card_paintings
             and lib.identity(lib.reel_sku(asset)) not in forbidden]
    fresh = [asset for asset in valid if asset not in recent(history, 'reel')
             and lib.reel_sku(asset) not in recent(history, 'reel_sku')]
    seen = recent(history, 'photo_sku', 2) | recent(history, 'news_first', 2)
    return sorted(fresh or valid, key=lambda asset: (
        lib.reel_sku(asset) in seen, -last_used(history, 'reel', asset), str(asset))), bool(fresh)


def assortment_options(lib, state, forbidden, anchor, seen):
    history = state.get('carousel_history', {}).get('assortment_cards', [])[-4:]
    past_cards = {lib.identity(sku) for post in history for sku in post['skus']}
    used_themes = {post.get('theme', '').rsplit('/', 1)[-1] for post in history}
    pool = carousel_pool(lib, 'assortment_cards', forbidden)
    preferred = state.get('assortment_maker_next', 'Brushme')
    makers = tuple(dict.fromkeys((preferred, 'Brushme')))
    for maker in makers:
        unique = {}
        for sku, info in pool.items():
            if info['maker'] == maker:
                unique.setdefault(lib.identity(sku), sku)
        skus = list(unique.values())
        if len(skus) < SELECTION_CARDS:
            continue
        themes = defaultdict(list)
        for sku in skus:
            product = pool[sku]['product']
            for tag in theme_paths(lib, product):
                if tag.rsplit('/', 1)[-1] not in used_themes:
                    themes[tag].append(sku)
        themes = {tag: group for tag,group in themes.items() if len(group)>=6}
        def theme_score(tag):
            themed = themes[tag]
            colour = palette.mix([lib.feat[sku] for sku in themed])
            return min(len(themed), 9) < 9, palette.row_score([*anchor, colour]), -len(themed), tag

        proposals = []
        for tag in sorted(themes, key=theme_score)[:8]:
            themed = themes[tag]
            colour = palette.mix([lib.feat[sku] for sku in themed])
            def priority(sku):
                key = lib.identity(sku)
                return key in seen, key in past_cards, palette.distance(anchor[0] if anchor else colour, lib.feat[sku]), sku

            selected = sorted(themed, key=priority)[:SELECTION_CARDS]
            styles = {art_style(pool[sku]['product']) for sku in selected} - {None}
            selected.extend(sorted(set(skus)-set(themed), key=lambda sku: (
                lib.identity(sku) in seen, lib.identity(sku) in past_cards,
                art_style(pool[sku]['product']) not in styles if styles else False,
                palette.distance(colour, lib.feat[sku]), sku))[:SELECTION_CARDS-len(selected)])
            if len(selected) != SELECTION_CARDS:
                continue
            leads = sorted((sku for sku in selected if sku in themed and lib.identity(sku) not in seen), key=priority)[:6]
            pairs = [group for group in combinations(leads, 2)
                     if (style := art_style(pool[group[0]]['product'])) and style == art_style(pool[group[1]]['product'])
                     and palette.row_distance(lib.feat[group[0]], lib.feat[group[1]]) <= palette.ROW_LIMIT]
            groups = [*pairs, *((sku,) for sku in leads)]
            for group in groups:
                names = list(interiors.options(lib, group, True, empty_only=True))
                if not names:
                    continue
                ordered = sorted(names, key=lambda name: (
                    palette.row_score([*anchor, interiors.predicted(lib,group,name)]),
                    name in {post.get('interior') for post in history}, name))
                for name in ordered[:3]:
                    feature = interiors.predicted(lib, group, name)
                    score = (sum(lib.identity(sku) in seen for sku in selected), len(group)==1,
                             palette.row_score([*anchor, feature]), -len(themed), name, group)
                    proposals.append((score, {'photo': None, 'skus': selected, 'style': 'assortment_cards',
                        'maker': maker, 'theme': tag, 'theme_count': sum(sku in themed for sku in selected),
                        'interior': name, 'cover_skus': list(group), '_colour': feature,
                        'title': state.get('assortment_title_next', 0)}))
        if proposals:
            proposals.sort(key=lambda item: item[0])
            candidates = []
            for _, candidate in proposals:
                if maker != preferred:
                    candidate['maker_note'] = f'Для Ідейки лише {len({lib.identity(sku) for sku in pool if pool[sku]["maker"] == IDEYKA})} придатних різних картин або немає вільної теми й обкладинки. Черга Ідейки збережена.'
                candidates.append(candidate)
            return candidates
    return []


def carousel_options(lib, history, style, forbidden, seen):
    pool = carousel_pool(lib, style, forbidden)
    if len({lib.identity(sku) for sku in pool}) < (SELECTION_CARDS if style == 'author' else MIN_CARDS):
        return ()
    return sorted(photo_options(lib, history, pool, style, forbidden | set(seen)),
                  key=lambda pair: (-last_used(history, 'photo', pair[0]), pair))


def assemble_carousel(lib, state, style, photo, lead, pool, block, seen):
    history_type = 'classic' if style == 'author' else style
    repeats = state.get('carousel_history', {}).get(history_type, [])
    selected = [lead]
    candidates = {sku for sku in pool if lib.identity(sku) != lib.identity(lead)}
    recent_skus = {lib.identity(sku) for post in repeats[-2:] for sku in post['skus']}
    protected = {lib.identity(sku_of(asset)) for asset in lib.photos}
    protected.update(lib.identity(lib.reel_sku(asset)) for asset in lib.reels)
    while candidates and len(selected) < SELECTION_CARDS:
        fresh = {sku for sku in candidates if lib.identity(sku) not in seen}
        source = fresh or candidates
        wanted = 'rect' if pool[selected[-1]]['shape'] == 'round' else 'round'
        eligible = {sku for sku in source if not other_version(sku, block)} or source
        eligible = {sku for sku in eligible if pool[sku]['shape'] == wanted} or eligible
        picked = min(eligible, key=lambda sku: (
            colour_distance([lib.feat[lead]], lib.feat[sku])
            + .12 * (lib.identity(sku) in recent_skus) + .36 * (lib.identity(sku) in protected), sku))
        selected.append(picked)
        candidates = {sku for sku in candidates if lib.identity(sku) != lib.identity(picked)}
    return {'photo': photo, 'skus': selected, 'style': style, '_colour': lib.photo_feature(photo),
            'title': state.get('assortment_title_next', 0)}


def news_cover_size(history):
    last = next((row['news_first'] for row in reversed(history) if row.get('news_first')), ())
    return 1 if len(last)==2 else 2


def news_cover_candidates(lib, history, forbidden, count):
    blocked = set(forbidden)
    previous_covers = [row for row in history if row.get('news_first')]
    blocked.update(lib.identity(sku) for sku in recent(previous_covers, 'news_first'))
    if count==1:
        blocked.update(recent_artwork(lib,history))

    def eligible(items):
        identities = {lib.identity(sku) for sku in items}
        return len(identities)==len(items) and not identities & blocked

    if count==1:
        return [((sku,),None) for sku in lib.paintings if eligible((sku,))]
    return [(tuple(entry['items']), entry) for entry in lib.sets
            if len(entry['items']) == 2 and eligible(entry['items'])
            and len({lib.paintings[sku]['shape'] for sku in entry['items']}) == 1]


def choose_news(lib, history, forbidden, block, anchor, exclude_interiors=(), *, cover_only=False, cover=None,
                interior_failures=None):
    if cover_only and cover is not None:
        raise ValueError('Потрібен тільки один режим підбору обкладинки')
    if cover is not None:
        _, _, _, room, items, first_set, feature, (chosen, assigned, ready, unplaced) = cover
        if interior_failures is not None:
            interior_failures.extend(unplaced)
        return list(items), first_set, chosen, room, assigned, feature, ready

    seen = set().union(*(recent(history, key, 2) for key in ('reel_sku', 'photo_sku', 'news_first')))
    previous_interiors = recent(history, 'news_interiors')
    previous_kits = recent(history, 'news_sets', NEWS_KIT_GAP-1)
    recent_news = {
        lib.identity(sku) for row in history[-(NEWS_KIT_GAP-1):] for sku in (
            [sku for slide in row['news_slide_artwork'] for sku in slide] if row.get('news_slide_artwork') else
            [*(row.get('news_first') or ()), *(p for kit in row.get('news_sets') or () for p in kit_artwork(lib, kit))]
        )
    }

    @lru_cache
    def matches(items, first=False):
        return tuple(interiors.options(lib, items, first, exclude_interiors, news_pair=first and len(items)==2))

    def score(items):
        colours = sum(colour_distance(anchor, lib.feat[sku]) for sku in items) / max(len(items), 1)
        return sum(other_version(sku, block) for sku in items), colours

    def identities(items):
        return frozenset(map(lib.identity, items))

    def free(items):
        unique = identities(items)
        return len(unique) == len(items) and not (unique & forbidden)

    left, unplaced = [], []
    for entry in lib.sets:
        items = tuple(entry['items'])
        if not items or not free(items) or entry['sku'] in previous_kits or identities(items) & recent_news:
            continue
        if matches(items):
            left.append(entry)
        elif len(items) == 3:
            unplaced.append({'set': entry['sku'], 'skus': list(items),
                             'reason': 'На етапі підбору жодна сцена не вмістила трійку за правилами',
                             'stage': 'planning'})

    @lru_cache
    def room_preferences(items):
        return sorted(matches(items), key=lambda name: (
            palette.row_score([*anchor, interiors.predicted(lib, items, name)]),
            name in previous_interiors, name))

    @lru_cache
    def body(first_room, first_items, first_sku):
        occupied = identities(first_items)
        entries = {entry['sku']: entry for entry in left if entry['sku'] != first_sku
                   and not identities(entry['items']) & occupied
                   and set(matches(tuple(entry['items']))) - {first_room}}
        works = {sku: identities(entry['items']) for sku, entry in entries.items()}
        rooms = {sku: [room for room in room_preferences(tuple(entry['items'])) if room != first_room]
                 for sku, entry in entries.items()}
        base_rank = {}
        for sku, entry in entries.items():
            alternate, colour = score(entry['items'])
            base_rank[sku] = (alternate, colour + .3*(last_used(history,'news_sets',sku) <= 2)
                              - .1*any(lib.paintings[item]['new'] for item in entry['items']), sku)

        def ranked(options, size):
            return sorted(options, key=lambda sku: (
                base_rank[sku][0], len(entries[sku]['items']) != size, *base_rank[sku][1:]))

        def assign(kits):
            # Reassign an earlier kit when its preferred room is needed for a later kit.
            occupied_rooms = {}

            def place(sku, visited):
                for room in rooms[sku]:
                    if room in visited:
                        continue
                    visited.add(room)
                    if room not in occupied_rooms or place(occupied_rooms[room], visited):
                        occupied_rooms[room] = sku
                        return True
                return False

            if all(place(sku, set()) for sku in kits):
                return {sku: room for room, sku in occupied_rooms.items()}
            return None

        kits, busy = [], set()
        next_size = 3 if len(first_items)==2 else 2
        while len(kits) < NEWS_SLIDES-1:
            available = (k for k in entries if k not in kits and not works[k] & busy)
            candidate = next((sku for sku in ranked(available,next_size) if assign([*kits,sku])), None)
            if candidate is None:
                break
            kits.append(candidate)
            busy.update(works[candidate])
            next_size = 5-next_size

        if len(kits) < MIN_NEWS_SLIDES-1:
            ordered = ranked(entries,3 if len(first_items)==2 else 2)

            def find(target, start=0, chosen=(), used=frozenset()):
                if len(chosen)==target:
                    return chosen
                for i in range(start, len(ordered)-target+len(chosen)+1):
                    sku = ordered[i]
                    next_kits = (*chosen, sku)
                    if not works[sku] & used and assign(next_kits):
                        match = find(target, i+1, next_kits, used | works[sku])
                        if match:
                            return match
                return None

            for target in range(MIN_NEWS_SLIDES-1,len(kits),-1):
                match = find(target)
                if match:
                    kits = list(match)
                    break
        selected_rooms = assign(kits)
        chosen = [dict(entries[sku], interior=selected_rooms[sku]) for sku in kits]
        return chosen, [first_room, *(entry['interior'] for entry in chosen)], len(entries)+bool(first_sku), unplaced

    body_ids = [identities(entry['items']) for entry in left]

    def check(option, chosen):
        estimate, used, name, items, kit = option
        try:
            feature = interiors.preview_feature(lib, name, items, news_pair=len(items)==2)
        except (OSError, ValueError):
            return None
        distance = palette.row_score([*anchor, feature])
        return distance, used, estimate, name, items, kit, feature, chosen

    def select_size(size):
        contenders, alternatives = [], []
        candidates = news_cover_candidates(lib,history,forbidden,size)
        def priority(candidate):
            items,_ = candidate
            alternate,colour = score(items)
            return alternate, bool(set(items) & seen), colour

        for index,(items,kit) in enumerate(sorted(candidates,key=priority)):
            ranked = sorted(
                (palette.row_score([*anchor, interiors.predicted(lib, items, name)]),
                 name in previous_interiors, name, items, kit)
                for name in matches(items, True)
            )
            if index < 8:
                contenders.extend(ranked[:4])
                alternatives.extend(ranked[4:])
            else:
                alternatives.extend(ranked)

        def evaluate(option):
            _,_,name,items,kit = option
            chosen = body(name,items,kit['sku'] if kit else None)
            return max(0,MIN_NEWS_SLIDES-1-len(chosen[0])), chosen

        candidates = []
        for option in contenders:
            shortfall,chosen = evaluate(option)
            candidates.append((shortfall,option,chosen))
        tested = []
        for shortfall, option, chosen in sorted(candidates,key=lambda item:(item[0], *item[1][:4])):
            if tested and (shortfall > tested[0][0] or len(tested)==7):
                break
            actual = check(option,chosen)
            if actual:
                tested.append((shortfall,actual))
        if not tested or tested[0][0]:
            # Try every matching kit and room before switching the cover type.
            for option in sorted(alternatives,key=lambda item:item[:4]):
                _,_,_,items,_ = option
                if tested and sum(not identities(items) & busy for busy in body_ids) <= len(tested[0][1][-1][0]):
                    continue
                shortfall,chosen = evaluate(option)
                if tested and shortfall >= tested[0][0]:
                    continue
                actual = check(option,chosen)
                if actual:
                    tested = [(shortfall,actual)]
                    if not shortfall:
                        break
        return min(tested,key=lambda entry:(entry[0], *entry[1][:5]))[1] if tested else None

    preferred = news_cover_size(history)
    cover = select_size(preferred)
    if cover is None and preferred == 2:
        cover = select_size(1)
    if cover_only:
        return cover
    if cover is None:
        return [], None, [], None, [], None, 0
    _, _, _, room, items, first_set, feature, (chosen, assigned, ready, _) = cover
    return list(items), first_set, chosen, room, assigned, feature, ready


def round_columns(history, lib):
    if len(history) < 2:
        return set()

    def round_positions(row):
        order = row.get('order', ())
        if len(order) != 3:
            return set()
        shapes = row.get('round_covers')
        if shapes is None:
            photos = iter(row.get('carousel_photos') or [row.get('photo')])
            skus = {}
            for kind in order:
                if kind == 'reel':
                    skus[kind] = row.get('reel_sku')
                elif kind in ('premium', 'selection', 'author'):
                    asset = next(photos, None)
                    if asset:
                        skus[kind] = sku_of(asset)
            shapes = {kind: painting_round(lib, sku) for kind, sku in skus.items()}
        return {index for index, kind in enumerate(order) if shapes.get(kind)}

    return round_positions(history[-2]) & round_positions(history[-1])


def painting_round(lib, sku):
    item = lib.audit.get(sku) or lib.audit.get(base_sku(sku)) if sku else None
    return bool(item and item['shape'] == 'round')


def plan(lib, history, state, order, *, forbidden=(), block=(), colours=(), layout=None, reel_features=None):
    issues, warnings, carousels, artwork = {}, [], {}, {}
    seen = recent_artwork(lib, history)
    layout = order if layout is None else layout
    limited_columns = round_columns(history, lib)
    classic = 'author' if state.get('classic_author_next', False) else 'classic'
    kinds, lists = [], []
    styles, reel_fresh = {}, True
    for kind in order:
        if kind == 'reel':
            assets, reel_fresh = reel_options(lib, history, set(forbidden) | set(seen))
            if reel_features is not None:
                assets = [asset for asset in assets if asset in reel_features]
            options = [(asset, lib.reel_sku(asset),
                        reel_features[asset] if reel_features is not None else lib.reel_feature(asset)) for asset in assets]
        elif kind == 'assortment_cards':
            options = []
            for item in assortment_options(lib, state, set(forbidden), colours, seen):
                try:
                    feature = interiors.preview_feature(lib, item['interior'], item['cover_skus'], output_side=1080)
                except (OSError, ValueError):
                    continue
                options.append((item, None, feature))
        elif kind in ('premium', 'selection'):
            style = classic if kind == 'selection' else kind
            photos = carousel_options(lib, history, style, set(forbidden), seen)
            if not photos and style != 'classic':
                warnings.append(f'{style}: бракує доступних картин або фото зі зйомки. Заміна на класичну карусель.')
                style = 'classic'
                photos = carousel_options(lib, history, style, set(forbidden), seen)
            styles[kind] = style
            options = [(photo, sku, lib.photo_feature(photo)) for photo, sku in photos]
        else:
            continue
        if not options:
            issues[kind] = 'бракує придатних обкладинок і картин без повторів'
            continue
        kinds.append(kind)
        lists.append(options)

    combinations = []
    for indexes in product(*(range(len(options)) for options in lists)):
        chosen = dict(zip(kinds, (options[index] for options, index in zip(lists, indexes))))
        lead_ids = [lib.identity(sku) for _, sku, _ in chosen.values() if sku]
        leads = set(lead_ids)
        if len(leads) < len(lead_ids):
            continue
        rounded = [kind for kind, (_, sku, _) in chosen.items() if painting_round(lib, sku)]
        streaks = [kind for kind in rounded if layout.index(kind) in limited_columns]
        anchor = [*colours, *(feature for _, _, feature in chosen.values())]
        lower_bound = palette.row_score(anchor)
        combinations.append((len(streaks), lower_bound, indexes, chosen, rounded, streaks, anchor))

    best = None
    tested = 0
    preferred_news_size = news_cover_size(history)
    for streak_count, lower_bound, indexes, chosen, rounded, streaks, anchor in sorted(combinations, key=lambda row: row[:3]):
        # Adding a cover can only increase the greatest pairwise distance.
        if best and best[0][:4] == (False, False, 0, 0) and best[0][4] == streak_count and best[0][5] < lower_bound:
            break
        if best and best[0][:4] == (False, False, 0, 0) and best[0][4] < streak_count:
            break
        busy = set(forbidden)
        row_carousels, row_artwork = {}, {}
        busy.update(lib.identity(sku) for _, sku, _ in chosen.values() if sku)
        for kind, (asset, sku, _) in chosen.items():
            if kind == 'reel':
                row_artwork[kind] = [sku]
                continue
            if kind == 'assortment_cards':
                carousel = dict(asset)
            else:
                pool = carousel_pool(lib, styles[kind], busy - {lib.identity(sku)})
                if len({lib.identity(value) for value in pool}) < (SELECTION_CARDS if styles[kind]=='author' else MIN_CARDS):
                    break
                carousel = assemble_carousel(lib, state, styles[kind], asset, sku, pool, block, seen)
            carousel['classic_turn'] = kind == 'selection'
            row_carousels[kind] = carousel
            row_artwork[kind] = carousel['skus']
            busy.update(map(lib.identity, carousel['skus']))
        else:
            excludes = {item['interior'] for item in row_carousels.values() if item.get('interior')}
            cover = choose_news(lib, history, busy, block, anchor, excludes, cover_only=True) if 'news' in order else None
            distance = cover[0] if cover else lower_bound
            repeat_count = sum(lib.identity(sku) in seen for skus in row_artwork.values() for sku in skus)
            shortfall = 0 if 'news' not in order else (
                max(0, MIN_NEWS_SLIDES-1-len(cover[-1][0])) if cover else MIN_NEWS_SLIDES)
            cover_fallback = bool(cover and len(cover[4])!=preferred_news_size)
            rank = ('news' in order and not cover, cover_fallback, shortfall, repeat_count, streak_count, distance, indexes)
            tested += 1
            if best is None or rank < best[0]:
                best = rank, chosen, rounded, streaks, row_carousels, row_artwork, busy, anchor, excludes, cover

    first, first_set, kits, first_interior, assigned, available = [], None, [], None, [], 0
    interior_failures = []
    reel = reel_sku = None
    rounded = streaks = []
    if best:
        rank, chosen, rounded, streaks, carousels, artwork, busy, anchor, excludes, cover = best
        if 'reel' in chosen:
            reel, reel_sku, _ = chosen['reel']
            if not reel_fresh:
                warnings.append('Для рілса немає доступного відео поза останніми 4 публікаціями.')
        if cover:
            first, first_set, kits, first_interior, assigned, _, available = choose_news(
                lib, history, busy, block, anchor, excludes, cover=cover, interior_failures=interior_failures)
    else:
        for kind in kinds:
            issues[kind] = 'немає сумісної комбінації обкладинок без збігу картин'
    if 'news' in order:
        if first:
            artwork['news'] = first + [sku for entry in kits for sku in entry['items']]
            if len(first)!=preferred_news_size:
                warnings.append('«Новинки», слайд 1: заміна пари на одну картину, бо жоден доступний набір '
                                'із двох не пройшов підбір і перевірку інтер’єру.')
        else:
            issues['news'] = ('немає придатної одиночної картини для першого слайда' if preferred_news_size == 1
                              else 'немає придатної пари або одиночної картини для першого слайда')
    for kind, carousel in carousels.items():
        if len(carousel['skus']) < SELECTION_CARDS:
            warnings.append(f'{carousel["style"]}: доступно {len(carousel["skus"])} карток із дев’яти.')
        if carousel.get('maker_note'):
            warnings.append(carousel['maker_note'])
    for kind in streaks:
        warnings.append(f'Стовпчик {3-layout.index(kind)}: третя кругла обкладинка поспіль, бракує прямокутної обкладинки без повторів.')
    return {'reel': reel, 'reel_sku': reel_sku, 'news_first': first, 'news_interiors': assigned,
            'news_sets': ([first_set['sku']] if first_set else []) + [s['sku'] for s in kits],
            'news_ready_kits': available,
            'carousel_artwork': carousels, 'artwork': artwork, 'selection': artwork.get('selection', []),
            'round_covers': {kind: kind in rounded for kind in kinds},
            'cover_pairings': len(combinations), 'cover_pairings_checked': tested,
            '_carousels': carousels, '_sets': kits, '_first_set': first_set,
            '_first_interior': first_interior, '_issues': issues, '_warn': warnings,
            '_interior_failures': interior_failures,
            '_row_score': best[0][5] if best else float('inf'),
            '_news_cover_fallback': bool(first and len(first)!=preferred_news_size),
            '_news_shortfall': best[0][2] if best else MIN_NEWS_SLIDES,
            '_repeats': best[0][3] if best else 0}
