"""Choose row content using the site palette, recent history and the grid layout."""
from collections import defaultdict
from itertools import combinations, product
from functools import lru_cache
import subprocess

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

import custom_sets
import interiors

import palette
from library import art_style, base_sku, sku_of

MIN_GAP = 4
NEWS_SLIDES = 10
MIN_NEWS_SLIDES = NEWS_SLIDES
SELECTION_CARDS = 9
MIN_CARDS = SELECTION_CARDS
GRID_CROP = 0.125


def recent(history, key, n=MIN_GAP):
    out = set()
    for record in history[-n:]:
        value = record.get(key)
        out.update(value if isinstance(value, list) else [value])
    return out


def kit_artwork(lib, sku):
    if items := custom_sets.custom_items(sku):
        return items
    product = lib.products.get(sku, {})
    items = [part['product']['articul'] for part in product.get('kitProducts') or ()
             if (part.get('product') or {}).get('articul')]
    return items or lib.legacy_kit_artwork.get(sku, {}).get('artwork', ())


def recent_artwork(lib, history, window=3):
    used = {}
    for row in (history[-window:] if window else ()):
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
    return {path for path in categories if path in lib.leaf_categories}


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
            match = not entry['premium']
        else:
            match = entry['owned'] and not entry['premium'] and (style != 'author' or entry['author'])
        if match:
            result[sku] = entry
    lib.load_features(result)
    return {sku: entry for sku, entry in result.items() if sku in lib.feat}


def photo_options(lib, history, pool, style, forbidden, window=MIN_GAP):
    blocked = recent(history, 'photo', window) | recent(history, 'carousel_photos', window) if window else set()
    skus = {base_sku(sku) for sku in recent(history, 'photo_sku', window) if sku} if window else set()
    skus.update(sku_of(asset) for asset in blocked if asset)
    return [(asset, sku_of(asset) + 'P' if style == 'premium' else sku_of(asset)) for asset in lib.photos
            if asset not in blocked and sku_of(asset) not in skus
            and lib.identity(sku_of(asset)) not in forbidden
            and (sku_of(asset) + 'P' if style == 'premium' else sku_of(asset)) in pool]


def reel_options(lib, history, forbidden):
    seen = recent_artwork(lib, history)
    forbidden = set(forbidden) | set(recent_artwork(lib, history, 1))
    recent_assets = recent(history, 'reel')
    recent_skus = recent(history, 'reel_sku')
    recent_assets.update(entry['reel'] for row in history[-MIN_GAP:] for entry in row.get('reel_history',()))
    recent_skus.update(entry['reel_sku'] for row in history[-MIN_GAP:] for entry in row.get('reel_history',()))
    valid = [asset for asset in lib.reels if lib.reel_sku(asset) in lib.paintings
             and lib.identity(lib.reel_sku(asset)) not in forbidden]

    def rank(asset):
        sku = lib.reel_sku(asset)
        identity = lib.identity(sku)
        fresh = asset not in recent_assets and sku not in recent_skus and identity not in seen
        age = next((i for i, row in enumerate(reversed(history), 1)
                    if row.get('reel') == asset or (row.get('reel_sku') and
                    lib.identity(row['reel_sku']) == identity) or
                    any(entry['reel']==asset or lib.identity(entry['reel_sku'])==identity
                        for entry in row.get('reel_history',()))),len(history)+1)
        return not fresh, -age, str(asset)

    ordered = sorted(valid, key=rank)
    return ordered, bool(ordered and not rank(ordered[0])[0])


CARD_LEVELS = (
    (), ('близькість кольору',), ('чергування форм',),
    ('штраф за попередні добірки, зйомку й рілси',), ('протилежна версія в блоці',),
    ('повтори сюжетів: вікно 2 ряди',), ('повтори сюжетів: вікно 1 ряд',),
)
CARD_WINDOWS = (3, 3, 3, 3, 3, 2, 1)


def relaxation_notes(level):
    return [note for stage in CARD_LEVELS[1:level+1] for note in stage]


def card_selection(lib, pool, lead, colours, history, past, block, level, *, topic=None):
    window = recent_artwork(lib, history, CARD_WINDOWS[level])
    reserved = {lib.identity(sku_of(asset)) for asset in lib.photos}
    reserved.update(lib.identity(lib.reel_sku(asset)) for asset in lib.reels)
    selection = list(lead)
    used = set(map(lib.identity, lead))
    candidates = []
    for sku, info in pool.items():
        key = lib.identity(sku)
        if key in used or key in window:
            continue
        if level < 4 and other_version(sku, block):
            continue
        if level < 3 and (key in past or key in reserved):
            continue
        distance = colour_distance(colours,lib.feat[sku]) if level==0 else 0
        if level == 0 and distance > palette.ROW_LIMIT:
            continue
        candidates.append((topic(sku) if topic else 0, distance if level==0 else 0, sku))
    for _ in range(len(lead), SELECTION_CARDS):
        wanted = 'rect' if selection and pool[selection[-1]]['shape']=='round' else 'round'
        picked = next((sku for _,_,sku in sorted(candidates) if lib.identity(sku) not in used and
                       (not selection or level >= 2 or pool[sku]['shape']==wanted)), None)
        if picked is None:
            return []
        selection.append(picked)
        used.add(lib.identity(picked))
    return selection


def previous_row_themes(history):
    if not history:
        return set()
    return {tag.rsplit('/', 1)[-1] for tag in history[-1].get('assortment_themes', ()) if tag}


def assortment_options(lib, state, forbidden, anchor, seen, *, history=(), block=()):
    previous = state.get('carousel_history', {}).get('assortment_cards', [])[-4:]
    past = {lib.identity(sku) for post in previous[-2:] for sku in post['skus']}
    forbidden = set(forbidden) | set(recent_artwork(lib, history, 1))
    pool = carousel_pool(lib, 'assortment_cards', forbidden)
    paths = {sku: theme_paths(lib, entry['product']) for sku, entry in pool.items()}
    themes = defaultdict(list)
    for sku, tags in paths.items():
        for tag in tags:
            themes[tag].append(sku)
    colours = {tag: palette.mix([lib.feat[sku] for sku in group]) for tag, group in themes.items()}
    theme_order = sorted(themes, key=lambda tag: (-len({lib.identity(sku) for sku in themes[tag]}),
                                                  palette.row_score([*anchor, colours[tag]]), tag))
    stages = [*((level, 4, 0) for level in range(len(CARD_LEVELS))),
              (6, 2, 0), (6, 1, 0), (6, 1, 1), (6, 1, 2)]
    previous_rooms = {post.get('interior') for post in previous}
    results = {}
    for level, theme_window, expansion in stages:
        used_themes = previous_row_themes(history) | {
            post.get('theme', '').rsplit('/', 1)[-1] for post in previous[-theme_window:]}
        proposals = []
        for tag in theme_order:
            if tag.rsplit('/', 1)[-1] in used_themes:
                continue
            themed = set(themes[tag])
            styles = {art_style(pool[sku]['product']) for sku in themed} - {None}
            parent = tag.rsplit('/', 1)[0]

            def sibling(sku):
                return any(path.rsplit('/', 1)[0] == parent for path in paths[sku])

            candidates = {sku: entry for sku, entry in pool.items() if sku in themed or expansion == 2 or
                          (expansion == 1 and sibling(sku))}
            if len({lib.identity(sku) for sku in candidates}) < SELECTION_CARDS:
                continue

            def topic(sku):
                if sku in themed:
                    return (0, False, 0)
                return (1 if sibling(sku) else 2, art_style(pool[sku]['product']) not in styles,
                        palette.distance(colours[tag], lib.feat[sku]))

            selected = card_selection(lib, candidates, (), [colours[tag]], history, past, block, level, topic=topic)
            if not selected:
                continue
            notes = relaxation_notes(level)
            if theme_window < 4:
                notes.extend(f'повтори тем: вікно {window} публікацій' for window in (2, 1)
                             if window >= theme_window)
            if expansion:
                notes.append('добір із сусідніх тем того самого розділу')
            if expansion == 2:
                notes.append('добір із найближчих за стилем і кольором тем')

            def proposal(group, cards, stage, extra=()):
                rooms = interiors.options(lib, group, True, empty_only=True)
                ranked = sorted(rooms, key=lambda room: (
                    palette.row_score([*anchor, interiors.predicted(lib, group, room)]),
                    room in previous_rooms, room))
                makers = sorted({pool[sku]['maker'] for sku in cards})
                for room in ranked[:3]:
                    feature = interiors.predicted(lib, group, room)
                    lead = [*group, *(sku for sku in cards if sku not in group)]
                    rank = (stage, sum(sku not in themed for sku in cards),
                            palette.row_score([*anchor, feature]), tag, room, group)
                    yield rank, {'photo': None, 'skus': lead, 'style': 'assortment_cards',
                        'maker': makers[0] if len(makers) == 1 else 'Різні виробники', 'theme': tag,
                        'theme_count': sum(sku in themed for sku in cards), 'interior': room,
                        'cover_skus': list(group), '_colour': feature, 'relaxations': [*notes, *extra],
                        '_opening_stage': stage, 'title': state.get('assortment_title_next', 0)}

            def pair_distance(group):
                left, right = group
                if art_style(pool[left]['product']) != art_style(pool[right]['product']):
                    return float('inf')
                return palette.row_distance(lib.feat[left], lib.feat[right])

            opening_options = []
            for sku in selected:
                opening_options.extend(proposal((sku,), selected, 0))
            pair_options = []
            pairs = sorted(combinations(selected, 2), key=pair_distance)
            for limit, stage, extra in ((palette.ROW_LIMIT, 0, ()),
                                        (.30, 1, ('колір пари на обкладинці до 0,30',))):
                for group in pairs:
                    distance = pair_distance(group)
                    if distance > limit:
                        break
                    if stage and distance <= palette.ROW_LIMIT:
                        continue
                    pair_options.extend(proposal(group, selected, stage, extra))
                if pair_options:
                    break
            if not pair_options:
                # A replacement must pass this stage's filters and be in the same theme.
                for replacement in sorted(themed - set(selected), key=lambda sku: (
                        palette.distance(colours[tag], lib.feat[sku]), sku)):
                    if lib.identity(replacement) in {lib.identity(sku) for sku in selected}:
                        continue
                    for lead in selected:
                        group = lead, replacement
                        distance = pair_distance(group)
                        if distance > .30:
                            continue
                        for removed in reversed(selected):
                            if removed == lead:
                                continue
                            restricted = {sku: candidates[sku] for sku in (*selected, replacement) if sku != removed}
                            verified = card_selection(lib, restricted, (), [colours[tag]], history, past, block,
                                                      level, topic=topic)
                            if verified:
                                extra = ('заміна 1 картки картиною тієї ж теми для обкладинки',)
                                if distance > palette.ROW_LIMIT:
                                    extra = ('колір пари на обкладинці до 0,30', *extra)
                                pair_options.extend(proposal(group, verified, 2, extra))
                        if pair_options:
                            break
                    if pair_options:
                        break
            # Retain both sizes so the row can follow the actual News cover.
            proposals.extend(sorted(opening_options, key=lambda item: item[0])[:3])
            proposals.extend(sorted(pair_options, key=lambda item: item[0])[:3])
        for _, item in sorted(proposals, key=lambda pair: pair[0]):
            amount = len(item['cover_skus'])
            if amount not in results:
                results[amount] = ((level, theme_window, expansion), [])
            stage, group = results[amount]
            if stage == (level, theme_window, expansion):
                group.append(item)
        if len(results) == 2:
            break
    return [item for amount in (1,2) if amount in results for item in results[amount][1]]


def carousel_options(lib, history, style, forbidden, seen):
    pool = carousel_pool(lib, style, forbidden)
    if len({lib.identity(sku) for sku in pool}) < SELECTION_CARDS:
        return ()
    photos = {}
    for window in (4,3,2,1):
        blocked = set(forbidden) | set(recent_artwork(lib,history,min(window,3)))
        for option in photo_options(lib,history,pool,style,blocked,window):
            if option not in photos:
                photos[option]=window
    return sorted(photos, key=lambda pair: (-photos[pair],-last_used(history,'photo',pair[0]),pair))


def assemble_carousel(lib, state, style, photo, lead, pool, block, seen, *, history=()):
    history_type = 'classic' if style=='author' else style
    previous = state.get('carousel_history',{}).get(history_type,[])[-2:]
    past = {lib.identity(sku) for row in previous for sku in row['skus']}
    for level in range(len(CARD_LEVELS)):
        window = CARD_WINDOWS[level]
        photo_window = MIN_GAP if window==3 else window
        if (photo,lead) not in photo_options(lib,history,pool,style,set(recent_artwork(lib,history,window)),photo_window):
            continue
        selected = card_selection(lib,pool,(lead,),[lib.feat[lead]],history,past,block,level)
        if selected:
            return {'photo':photo,'skus':selected,'style':style,'_colour':lib.photo_feature(photo),
                    'relaxations':relaxation_notes(level),'title':state.get('assortment_title_next',0)}
    return None


def news_cover_size(history):
    last = next((row['news_first'] for row in reversed(history) if row.get('news_first')), ())
    return 1 if len(last)==2 else 2


def news_cover_candidates(lib, history, forbidden, count):
    blocked = set(forbidden) | set(recent_artwork(lib, history, 1))
    previous_covers = [row for row in history if row.get('news_first')]
    blocked.update(lib.identity(sku) for sku in recent(previous_covers, 'news_first') if sku)
    if count == 1:
        blocked.update(recent_artwork(lib, history))

    def eligible(items):
        identities = set(map(lib.identity, items))
        return len(identities) == len(items) and not identities & blocked

    if count == 1:
        return [((sku,), None) for sku in lib.paintings if eligible((sku,))]

    return [(tuple(entry['items']), entry) for entry in custom_sets.news_bundles(lib)
            if len(entry['items']) == 2 and eligible(entry['items'])
            and len({lib.paintings[sku]['shape'] for sku in entry['items']}) == 1]


def news_rotation(lib, history):
    rows = []
    for row in history:
        recorded = row.get('news_sets') or ()
        if not row.get('news_first') and not recorded:
            continue
        known = row.get('news_set_items')
        if known is None:
            slides = row.get('news_slide_artwork') or ()
            if slides:
                known = [items for items in slides if len(items) > 1]
            else:
                known = [kit_artwork(lib, sku) for sku in recorded]
        known = [items for items in known if items]
        rows.append((set(recorded), {custom_sets.identity(items) for items in known},
                     {lib.identity(sku) for items in known for sku in items}))
    return rows


def older_news_usage(lib, history, kits):
    rotation = news_rotation(lib, history)
    historical_kits = set().union(*(row[1] for row in rotation))
    historical_art = set().union(*(row[2] for row in rotation))
    return (sum(len({lib.identity(sku) for sku in kit['items']} & historical_art) for kit in kits),
            sum(custom_sets.identity(kit['items']) in historical_kits for kit in kits))


def choose_news(lib, history, forbidden, block, anchor, exclude_interiors=(), *, cover_only=False, cover=None,
                interior_failures=None, opening_size=None, relaxations=None, excluded_sets=(), plan_only=False):
    if cover_only and cover is not None:
        raise ValueError('Потрібен тільки один режим підбору обкладинки')
    if cover is not None:
        _, _, _, room, items, first_set, feature, (chosen, assigned, ready, unplaced, notes) = cover
        if interior_failures is not None:
            interior_failures.extend(unplaced)
        if relaxations is not None:
            relaxations.extend(notes)
        return list(items), first_set, chosen, room, assigned, feature, ready

    forbidden = set(forbidden) | set(recent_artwork(lib, history, 1))
    rotation = news_rotation(lib, history)
    age_weight = {sku: index for index, row in enumerate(rotation, 1) for sku in row[2]}
    older_kits = set().union(*(row[1] for row in rotation))
    previous_interiors = recent(history, 'news_interiors')

    @lru_cache(maxsize=None)
    def identities(items):
        return frozenset(map(lib.identity, items))

    @lru_cache(maxsize=None)
    def score(items):
        return sum(other_version(sku, block) for sku in items), (
            sum(colour_distance(anchor, lib.feat[sku]) for sku in items) / len(items))

    @lru_cache(maxsize=None)
    def rooms(items, first=False):
        options = interiors.options(lib, items, first, exclude_interiors, news_pair=first and len(items) == 2)
        return tuple(sorted(options, key=lambda name: (
            palette.row_score([*anchor, interiors.predicted(lib, items, name)]),
            name in previous_interiors, name)))

    candidates = []
    for entry in custom_sets.news_bundles(lib):
        items = tuple(entry['items'])
        subjects = identities(items)
        if (entry['sku'] in excluded_sets or len(subjects) != len(items) or subjects & forbidden or
                (len(items) == 2 and len({lib.paintings[sku]['shape'] for sku in items}) != 1)):
            continue
        candidates.append((custom_sets.identity(items), items, subjects, entry))
    ordered = sorted(candidates, key=lambda c: (
        -sum(bool(lib.paintings[sku]['new']) for sku in c[1]), score(c[1])[1], c[0]))

    policies = [*((level, 4, None) for level in range(5)),
                (4, 4, 4), (4, 4, 3), (4, 4, 2), (4, 4, 1),
                (4, 3, 1), (4, 2, 1), (4, 1, 1)]

    @lru_cache(maxsize=None)
    def pool(policy):
        level, kit_window, art_window = policy
        kit_rows = rotation[-kit_window:]
        art_rows = rotation if art_window is None else rotation[-art_window:]
        used_skus = set().union(*(row[0] for row in kit_rows))
        used_kits = set().union(*(row[1] for row in kit_rows))
        used_art = set().union(*(row[2] for row in art_rows))
        fresh = [c for c in ordered if c[0] not in used_kits and c[3]['sku'] not in used_skus
                 and not c[2] & used_art and (level >= 4 or not score(c[1])[0])
                 and (level >= 1 or score(c[1])[1] <= palette.ROW_LIMIT)]
        return fresh, used_skus, used_kits, used_art

    def notes(policy):
        level, kits, art = policy
        out = relaxation_notes(level)
        if level >= 3:
            out[2] = 'штраф за нещодавні набори'
        if art is not None:
            out.extend(f'повтор картин у наборах: останні {window} пости «Новинок»'
                       for window in (4, 3, 2, 1) if window >= art)
        if kits < 4:
            out.extend(f'повтор наборів: останні {window} пости «Новинок»'
                       for window in (3, 2, 1) if window >= kits)
        return out

    def enough(available, target, wanted=None):
        if len(available) < target:
            return False
        if wanted:
            pairs = sum(len(c[1]) == 2 for c in available)
            need_pairs = (target + (wanted == 2)) // 2
            if pairs < need_pairs or len(available) - pairs < target - need_pairs:
                return False
        paintings_needed = 2 * target + (target - need_pairs if wanted else 0)
        return len(set().union(*(c[2] for c in available))) >= paintings_needed

    def select_body(available, opening_room, opening_items, target, level):
        if not target:
            return []
        occupied = identities(opening_items)
        viable = [c for c in available if not c[2] & occupied]
        wanted = 3 if len(opening_items) == 2 else 2
        strict_size = level < 2
        if not enough(viable, target, wanted if strict_size else None):
            return None
        by_key = {c[0]: c[1] for c in viable}

        @lru_cache(maxsize=None)
        def edges(key):
            return tuple(name for name in rooms(by_key[key]) if name != opening_room)

        def place(key, assigned, visited):
            for name in edges(key):
                if name in visited:
                    continue
                visited.add(name)
                if name not in assigned or place(assigned[name], assigned, visited):
                    assigned[name] = key
                    return True
            return False

        chosen, assigned, used = [], {}, set()
        next_size = wanted
        for _ in range(target):
            for entry in viable:
                if entry[2] & used or (strict_size and len(entry[1]) != next_size):
                    continue
                if place(entry[0], assigned, set()):
                    chosen.append(entry)
                    used.update(entry[2])
                    next_size = 5 - next_size
                    break
            else:
                break

        usage = [(len(c[2] & age_weight.keys()), c[0] in older_kits,
                  sum(age_weight.get(sku, 0) for sku in c[2])) for c in viable]
        ranks = {c[0]: i for i, c in enumerate(viable)}
        used_old_art = any(usage[ranks[c[0]]][0] for c in chosen)
        if len(chosen) != target or used_old_art:
            # Exact set packing for cases where the first scene assignments block a full carousel.
            # Room matching is checked on each selected group, with a cut for any infeasible group.
            subject_rows = {name: i for i, name in enumerate(sorted(set().union(*(c[2] for c in viable))))}
            row_indices, columns = [], []
            for column, entry in enumerate(viable):
                for subject in entry[2]:
                    row_indices.append(subject_rows[subject])
                    columns.append(column)
            low = [-np.inf] * len(subject_rows)
            high = [1] * len(subject_rows)

            def constraint(indices, lower, upper):
                indices = list(indices)
                row_indices.extend([len(high)] * len(indices))
                columns.extend(indices)
                low.append(lower)
                high.append(upper)

            if strict_size:
                pair_count = (target + (wanted == 2)) // 2
                constraint((i for i,c in enumerate(viable) if len(c[1]) == 2), pair_count, pair_count)
                constraint((i for i,c in enumerate(viable) if len(c[1]) == 3),
                           target-pair_count, target-pair_count)
            else:
                constraint(range(len(viable)),target,target)

            upper = np.ones(len(viable))
            priority = target * max(len(viable), 3 * len(rotation), 1) + 1
            cost = np.array([((art_count * priority + kit_count) * priority + age) * priority + index
                             for index, (art_count, kit_count, age) in enumerate(usage)], dtype=float)
            while True:
                matrix = coo_matrix((np.ones(len(columns)),(row_indices,columns)),
                                    shape=(len(high),len(viable))).tocsc()
                result = milp(cost, integrality=np.ones(len(viable)),
                              bounds=Bounds(0,upper),constraints=LinearConstraint(matrix,low,high))
                if result.status == 2:
                    return None
                if not result.success or result.x is None:
                    raise RuntimeError(f'Не вдалося перевірити сумісність наборів: {result.message}')
                selected = np.flatnonzero(result.x > .5).tolist()
                unavailable = [i for i in selected if not edges(viable[i][0])]
                if unavailable:
                    upper[unavailable] = 0
                    continue
                chosen, assigned = [viable[i] for i in selected], {}
                if all(place(c[0],assigned,set()) for c in chosen):
                    break
                constraint(selected,0,target-1)

        assigned = {key:room for room,key in assigned.items()}
        rest, chosen = chosen, []
        while rest:
            i = next((i for i,c in enumerate(rest) if len(c[1]) == wanted),0)
            chosen.append(rest.pop(i))
            wanted = 5 - wanted
        return [dict(c[3], interior=assigned[c[0]]) for c in chosen]

    @lru_cache(maxsize=None)
    def feature(items, room):
        try:
            return (interiors.predicted(lib, items, room) if plan_only else
                    interiors.preview_feature(lib, room, items, news_pair=len(items) == 2))
        except (OSError, ValueError):
            return None

    def select_size(size):
        attempted = {}
        covers = sorted(news_cover_candidates(lib, history, forbidden, size),
                        key=lambda c: (*score(c[0]), -sum(bool(lib.paintings[x]['new']) for x in c[0]), c[0]))
        covers = [(items, kit) for items, kit in covers if not kit or kit['sku'] not in excluded_sets]
        for target in range(NEWS_SLIDES - 1, -1, -1):
            for policy in policies:
                level = policy[0]
                available, used_skus, used_kits, used_art = pool(policy)
                if target and not enough(available, target, (3 if size == 2 else 2) if level < 2 else None):
                    continue
                for items, kit in covers:
                    if kit and (kit['sku'] in used_skus or custom_sets.identity(items) in used_kits
                                or identities(items) & used_art):
                        continue
                    rest = [c for c in available if not c[2] & identities(items)]
                    if target and not enough(rest, target, (3 if size == 2 else 2) if level < 2 else None):
                        continue
                    for room in rooms(items, True):
                        key = (tuple(c[0] for c in rest), room, items, target, level < 2)
                        if key not in attempted:
                            attempted[key] = select_body(rest, room, items, target, level)
                        chosen = attempted[key]
                        if chosen is None:
                            continue
                        appearance = feature(items, room)
                        if appearance is None:
                            continue
                        distance = palette.row_score([*anchor, appearance])
                        assigned = [room, *(entry['interior'] for entry in chosen)]
                        return distance, room in previous_interiors, distance, room, items, kit, appearance, (
                            chosen, assigned, len(rest)+bool(kit), [], notes(policy))
        return None

    preferred = opening_size or news_cover_size(history)
    cover = select_size(preferred)
    if cover is None and preferred == 2:
        cover = select_size(1)
    if cover_only:
        return cover
    if cover is None:
        return [], None, [], None, [], None, 0
    return choose_news(lib, history, forbidden, block, anchor, cover=cover,
                       interior_failures=interior_failures, relaxations=relaxations)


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


def plan(lib, history, state, order, *, forbidden=(), block=(), colours=(), layout=None, reel_features=None, fixed_cards=None, plan_only=False,
         published_news_size=0, published_cards_size=0, occupied_interiors=()):
    forbidden = set(forbidden) | set(recent_artwork(lib, history, 1))
    issues, warnings, carousels, artwork = {}, [], {}, {}
    seen = recent_artwork(lib, history)
    layout = order if layout is None else layout
    limited_columns = round_columns(history, lib)
    classic = 'author' if state.get('classic_author_next', False) else 'classic'
    kinds, lists = [], []
    styles, reel_ranks = {}, {}
    for kind in order:
        if kind == 'reel':
            assets, _ = reel_options(lib,history,set(forbidden))
            options = []
            for asset in assets:
                try:
                    if reel_features is not None:
                        if asset not in reel_features:
                            continue
                        feature = reel_features[asset]
                    else:
                        lib.local_reel_cover(asset)
                        feature = lib.reel_feature(asset)
                except (OSError,ValueError,RuntimeError,subprocess.CalledProcessError):
                    continue
                reel_ranks[asset] = len(options)
                options.append((asset,lib.reel_sku(asset),feature))
        elif kind == 'assortment_cards':
            options = []
            for item in (fixed_cards if fixed_cards else assortment_options(lib,state,set(forbidden),colours,seen,history=history,block=block)):
                try:
                    feature = (item['_colour'] if plan_only else
                               interiors.preview_feature(lib, item['interior'], item['cover_skus'], output_side=1080))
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
        reel_rank = reel_ranks.get(chosen.get('reel',(None,))[0],0)
        combinations.append((reel_rank,len(streaks),lower_bound,indexes,chosen,rounded,streaks,anchor))

    best = None
    tested = 0
    preferred_news_size = news_cover_size(history)
    for reel_rank,streak_count,lower_bound,indexes,chosen,rounded,streaks,anchor in sorted(combinations,key=lambda row:row[:4]):
        if best and not any(best_rank[:6]) and reel_rank > best_rank[6]:
            break
        if best and not any(best_rank[:3]) and 'news' in order and 'assortment_cards' in chosen:
            item = chosen['assortment_cards'][0]
            if len(item['cover_skus']) == preferred_news_size:
                continue
        busy = set(forbidden)
        row_carousels, row_artwork = {}, {}
        busy.update(lib.identity(sku) for _, sku, _ in chosen.values() if sku)
        for kind, (asset, sku, _) in chosen.items():
            if kind == 'reel':
                row_artwork[kind] = [sku]
                continue
            if kind == 'assortment_cards':
                carousel = dict(asset)
                if set(map(lib.identity,carousel['skus'])) & busy:
                    break
            else:
                pool = carousel_pool(lib, styles[kind], busy - {lib.identity(sku)})
                if len({lib.identity(value) for value in pool}) < (SELECTION_CARDS if styles[kind]=='author' else MIN_CARDS):
                    break
                carousel = assemble_carousel(lib,state,styles[kind],asset,sku,pool,block,seen,history=history)
                if not carousel:
                    break
            carousel['classic_turn'] = kind == 'selection'
            row_carousels[kind] = carousel
            row_artwork[kind] = carousel['skus']
            busy.update(map(lib.identity, carousel['skus']))
        else:
            excludes = set(occupied_interiors) | {item['interior'] for item in row_carousels.values()
                                                 if item.get('interior')}
            relaxation_count = sum(len(item.get('relaxations',())) for item in row_carousels.values())
            cover = choose_news(lib, history, busy, block, anchor, excludes, cover_only=True, plan_only=plan_only) if 'news' in order else None
            distance = cover[0] if cover else lower_bound
            repeat_count = sum(lib.identity(sku) in seen for skus in row_artwork.values() for sku in skus)
            shortfall = 0 if 'news' not in order else (
                max(0, MIN_NEWS_SLIDES-1-len(cover[-1][0])) if cover else MIN_NEWS_SLIDES)
            cover_fallback = bool(cover and len(cover[4])!=preferred_news_size)
            rank = ('news' in order and not cover,cover_fallback,shortfall,repeat_count,streak_count,distance,
                    reel_rank,relaxation_count,indexes)
            card_cover = row_carousels.get('assortment_cards')
            news_size = len(cover[4]) if cover else published_news_size
            cards_size = len(card_cover['cover_skus']) if card_cover else published_cards_size
            same_size = bool(news_size and news_size == cards_size)
            opening_stage = card_cover.get('_opening_stage', 0) if card_cover else 0
            news_notes = cover[-1][4] if cover else ()
            history_relaxations = sum(note.startswith(('повтор картин', 'повтор наборів')) for note in news_notes)
            if history_relaxations:
                groups = ([cover[5]] if cover[5] else []) + cover[-1][0]
                older_reuse = older_news_usage(lib, history, groups)
            else:
                older_reuse = (0, 0)
            compare = (rank[0], rank[1], same_size, rank[2], history_relaxations, opening_stage, reel_rank,
                       older_reuse, len(news_notes), relaxation_count, *rank[3:6], indexes)
            tested += 1
            if best is None or compare < best_rank:
                best_rank = compare
                best = rank, chosen, rounded, streaks, row_carousels, row_artwork, busy, anchor, excludes, cover

    first, first_set, kits, first_interior, assigned, available = [], None, [], None, [], 0
    relaxations = {}
    interior_failures = []
    reel = reel_sku = None
    rounded = streaks = []
    if best:
        rank, chosen, rounded, streaks, carousels, artwork, busy, anchor, excludes, cover = best
        if 'reel' in chosen:
            reel, reel_sku, _ = chosen['reel']
            if reel in recent(history,'reel') or reel_sku in recent(history,'reel_sku') or lib.identity(reel_sku) in seen:
                relaxations['reel'] = ['повтор ролика: за давністю останньої появи']
        if cover:
            first, first_set, kits, first_interior, assigned, _, available = choose_news(
                lib,history,busy,block,anchor,excludes,cover=cover,interior_failures=interior_failures,
                relaxations=relaxations.setdefault('news',[]))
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
    card_cover = carousels.get('assortment_cards')
    news_size = len(first) or published_news_size
    cards_size = len(card_cover['cover_skus']) if card_cover else published_cards_size
    if news_size and news_size == cards_size:
        warnings.append('Асортимент у картках: для протилежної кількості полотен не знайдено сумісної '
                        'обкладинки після перевірки 9 карток, кольору та заміни в темі.')
    for kind, carousel in carousels.items():
        if len(carousel['skus']) < SELECTION_CARDS:
            warnings.append(f'{carousel["style"]}: доступно {len(carousel["skus"])} карток із дев’яти.')
        if carousel.get('relaxations'):
            relaxations[kind] = carousel['relaxations']
    for kind in streaks:
        warnings.append(f'Стовпчик {3-layout.index(kind)}: третя кругла обкладинка поспіль, бракує прямокутної обкладинки без повторів.')
    return {'reel': reel, 'reel_sku': reel_sku, 'news_first': first, 'news_interiors': assigned,
            'news_sets': ([first_set['sku']] if first_set else []) + [s['sku'] for s in kits],
            'news_set_items': ([list(first_set['items'])] if first_set else []) + [list(s['items']) for s in kits],
            'news_ready_kits': available, '_news_context':(history,busy,block,anchor,excludes) if best else None,
            'carousel_artwork': carousels, 'artwork': artwork, 'selection': artwork.get('selection', []),
            'round_covers': {kind: kind in rounded for kind in kinds},
            'cover_pairings': len(combinations), 'cover_pairings_checked': tested,
            '_carousels': carousels, '_sets': kits, '_first_set': first_set,
            '_first_interior': first_interior, '_issues': issues, '_warn': warnings,
            '_interior_failures': interior_failures, 'relaxations':relaxations,
            '_row_score': best[0][5] if best else float('inf'),
            '_news_cover_fallback': bool(first and len(first)!=preferred_news_size),
            '_news_shortfall': best[0][2] if best else MIN_NEWS_SLIDES,
            '_repeats': best[0][3] if best else 0}
