"""Точка входа.
  python app/main.py preview [N]   — план и картинка будущей сетки на N постингов вперёд
  python app/main.py run           — если пора, собрать и опубликовать очередной ряд
"""
import datetime, hashlib, http.client, json, os, subprocess, sys, time, urllib.request
from contextlib import ExitStack, contextmanager
from PIL import Image
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, os.path.dirname(__file__))
import catalog as cat
import captions
import palette
from itertools import combinations
import accessories
import assortment
import interiors
from library import Library, P, sku_of
from planner import (
    NEWS_SLIDES, assortment_options, carousel_pool, choose_news, older_news_usage,
    plan as make_plan, previous_row_themes, recent_artwork,
)
from render import NewsCoverError, render

from posting_state import (
    CAROUSELS, COLLAGE_POSITIONS, HISTORY, KYIV, PUBLICATION, TYPES, commit, day_is_due, latest_complete_day,
    load_publication, published_on, read_json, row_complete, write_json,
)
from report import error_detail, report_error, run_url, send_report
from telegram_reels import ReaderUnavailable, ReelDocumentChanged, TelegramReels
from temporary_reel import temporary_assets

CFG = json.load(open(P('config.json'), encoding='utf-8'))


def load_history():
    return read_json(HISTORY, [])


def load_lib(require_channel=False):
    catalog = cat.fetch()
    reader = TelegramReels(CFG['reels_channel_id'])
    try:
        posts, skipped = reader.index()
    except ReaderUnavailable:
        if require_channel:
            raise
        return Library(catalog), reader, [], [], True
    return Library(catalog, posts), reader, posts, skipped, False


def select_content(lib, reader, history, state, order, workspace, **constraints):
    videos, features = {}, None
    failed = False
    if 'reel' in order and lib.channel_reels:
        from planner import reel_options
        features = {}
        blocked = set(constraints['forbidden'])
        assets, _ = reel_options(lib, history, blocked)
        for asset in assets:
            try:
                video = reader.download(lib.channel_reels[asset], workspace)
                cover = Path(workspace) / f'colour-cover-{asset}.jpg'
                lib.make_reel_cover(video, cover, lib.reel_sku(asset))
                with Image.open(cover) as image:
                    features[asset] = palette.grid_features(image)
                videos[asset] = video
            except ReaderUnavailable:
                lib = Library(list(lib.products.values()))
                features, failed = None, True
                break
            except (ReelDocumentChanged, OSError, ValueError, subprocess.CalledProcessError):
                continue
    plan = make_plan(lib, history, state, order, reel_features=features, **constraints)
    return lib, plan, videos.get(plan['reel']), failed


def kind_of(media):
    cap = (media or {}).get('caption') or ''
    if (media or {}).get('media_product_type') == 'REELS' or cap.startswith('Наш бестселер'):
        return 'reel'
    if cap.startswith('Оновлена'):
        return 'selection'
    if cap.startswith('Авторські сюжети'):
        return 'author'
    if cap.startswith('Преміум подарункові набори'):
        return 'premium'
    if cap.startswith(('Більше сюжетів з нашого каталогу', 'Каталог картин за номерами')):
        return 'assortment_cards'
    if cap.startswith(captions.COLLAGE_HEAD):
        return 'assortment'
    if cap.startswith('Новинки'):
        return 'news'
    return None


def row_layout(count, history, newest=None):
    offset = next((i for i in range(1, 4) if (count + i) % 18 in COLLAGE_POSITIONS), None)
    previous_regular = next((row for row in reversed(history)
                             if 'reel' in row.get('order', ()) and 'assortment_cards' not in row['order']), {})
    last_edge = (previous_regular.get('order') or [None])[-1]
    if newest in ('reel', 'selection', 'author', 'premium') and (
            not history or 'assortment_cards' not in history[-1].get('order', ())):
        last_edge = newest
    if offset:
        if offset == 2:
            warning = ('Позиція колажу за чинним лічильником припала на середину неповного ряду. '
                       'Колаж лишився на цій позиції, «Новинки» перенесено на край.')
            return ['assortment_cards', 'assortment', 'news'], 'reel', warning
        order = ['assortment_cards', 'news', 'assortment']
        if offset == 1:
            order.reverse()
        return order, 'reel', None
    premium = (count + 4) % 18 in COLLAGE_POSITIONS or (count + 6) % 18 in COLLAGE_POSITIONS
    carousel = 'premium' if premium else 'selection'
    order = [carousel, 'news', 'reel']
    if last_edge == 'reel':
        order.reverse()
    return order, None, None


def published_artwork(kind, record):
    if kind in record.get('artwork', {}):
        return record['artwork'][kind]
    field = {'selection': 'selection', 'reel': 'reel_sku', 'news': 'news_first',
             'assortment': 'assortment_skus'}.get(kind)
    value = record.get(field)
    return [value] if isinstance(value, str) else value or []


def block_artwork(count, state):
    left = count % 9
    if not left:
        return set()
    posts = [post for day in sorted(state['posts']) for post in
             sorted(state['posts'][day].items(), key=lambda entry: entry[1].get('published_at', ''))]
    return {sku for kind, post in posts[-left:]
            for sku in published_artwork(kind, post.get('content', {}))}


def raw_url(path, revision):
    repo = os.environ.get('GITHUB_REPOSITORY', 'jvitas51-design/insta-autopost')
    rel = os.path.relpath(path, P()).replace(os.sep, '/')
    return f'https://raw.githubusercontent.com/{repo}/{revision}/' + urllib.request.quote(rel)


def wait_public(url, timeout=300, *, first_byte=False):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            request = (urllib.request.Request(url, headers={'Range': 'bytes=0-0'}) if first_byte
                       else urllib.request.Request(url, method='HEAD'))
            with urllib.request.urlopen(request, timeout=30) as r:
                if r.status in (200, 206):
                    return
        except Exception:
            pass
        time.sleep(10)
    raise TimeoutError('Файл не з’явився за публічним посиланням: ' + url)


def post_inputs(lib, plan, kind):
    if kind in CAROUSELS:
        carousel = plan['_carousels'][kind]
        products = [lib.available[sku] for sku in carousel['skus']]
        return captions.selection([lib.details(sku) for sku in carousel['skus']], products,
                                  carousel['style'], carousel['title']), products
    if kind == 'reel':
        product = lib.available[plan['reel_sku']]
        return captions.reel(lib.details(plan['reel_sku']), product), [product]
    first = plan['news_first']
    kits = plan['_sets']
    products = [lib.available[sku] for sku in dict.fromkeys([*first, *(sku for kit in kits for sku in kit['items'])])]
    prices = [(1, plan['_first_set']['price'])] if plan['_first_set'] else []
    prices += [(index, kit['price']) for index, kit in enumerate(kits, start=1 + bool(first))]
    return captions.news(prices, products), products


def prepare_news_slides(lib, plan, out, seed):
    excluded = set()
    force_single = False
    context = plan.get('_news_context')
    while True:
        try:
            files = render(lib,plan,out,seed=seed,kind='news')
        except NewsCoverError:
            if len(plan['news_first'])!=2 or not context:
                raise
            force_single = True
            plan['_warn'].append('«Новинки»: фінальна перевірка відхилила пару на обкладинці, перевірено одиночний резерв.')
        else:
            count = len(files.get('news',()))
            if count == NEWS_SLIDES:
                return files
            failed = {item['set'] for item in plan.get('_interior_failures',())
                      if item.get('stage') != 'planning'}
            if not context or not failed - excluded:
                if not count:
                    raise ValueError('немає придатної обкладинки «Новинок»')
                reason = ('частина наборів не пройшла фінальний рендер' if failed else
                          'не вистачило сумісних наборів та інтер’єрів без повторів попереднього ряду')
                plan['_warn'].append(f'«Новинки»: {count} із {NEWS_SLIDES} слайдів, {reason}.')
                return files
            excluded.update(failed)

        history,busy,block,anchor,rooms = context
        notes, failures = [], []
        first,first_set,kits,room,assigned,_,available = choose_news(
            lib,history,busy,block,anchor,rooms,opening_size=1 if force_single else None,
            relaxations=notes,interior_failures=failures,excluded_sets=excluded)
        if not first:
            if force_single or not files.get('news'):
                raise ValueError('після повторного добору немає придатної обкладинки «Новинок»')
            plan['_warn'].append(f'«Новинки»: {len(files["news"])} із {NEWS_SLIDES} слайдів, '
                                 'частина наборів не пройшла фінальний рендер.')
            return files
        plan.update(news_first=first,_first_set=first_set,_sets=kits,_first_interior=room,
                    news_interiors=assigned,news_ready_kits=available,_interior_failures=failures,
                    _interior_metrics=[],_interior_retries=[])
        plan['relaxations']['news'] = notes


def coordinate_final_covers(lib, plan):
    cards = plan['_carousels'].get('assortment_cards')
    if not cards or not plan['news_first']:
        return
    prefix = 'Асортимент у картках: для протилежної кількості полотен'
    plan['_warn'] = [message for message in plan['_warn'] if not message.startswith(prefix)]
    if len(cards['cover_skus']) != len(plan['news_first']):
        return
    occupied = {lib.identity(sku) for kind, skus in plan['artwork'].items()
                if kind != 'assortment_cards' for sku in skus}
    options = sorted(plan.get('_side_covers') or (), key=lambda option: (
        option.get('_opening_stage',0), option['theme'] != cards['theme'],
        len(set(cards['skus']) - set(option['skus']))))
    for proposed in options:
        if (len(proposed['cover_skus']) == len(plan['news_first']) or
                proposed['theme'] != cards['theme'] or len(set(cards['skus']) - set(proposed['skus'])) > 1 or
                proposed['interior'] in plan['news_interiors'] or
                any(lib.identity(sku) in occupied for sku in proposed['skus'])):
            continue
        try:
            appearance = interiors.preview_feature(lib, proposed['interior'], proposed['cover_skus'], output_side=1080)
        except (OSError, ValueError):
            continue
        replacement = dict(proposed, _colour=appearance)
        plan['_carousels']['assortment_cards'] = replacement
        plan['artwork']['assortment_cards'] = replacement['skus']
        plan['relaxations']['assortment_cards'] = replacement.get('relaxations', [])
        return
    plan['_warn'].append(prefix + ' не знайдено сумісної обкладинки після перевірки 9 карток, '
                         'кольору та заміни в темі.')


def build_posts(lib, plan, order, out, seed, date, previous, posts, reel_video=None, private_cover_dir=None):
    files, texts, selected = {}, {}, {}
    issues = dict(plan['_issues'])
    used = {sku for entry in posts.values() for sku in entry.get('accessories', [])}
    if 'news' in order and 'news' not in posts and 'news' not in issues:
        try:
            files.update(prepare_news_slides(lib, plan, out, seed))
            coordinate_final_covers(lib, plan)
        except (OSError, ValueError, RuntimeError) as error:
            issues['news'] = f'не вдалося підготувати пост ({error_detail(error)})'
            files.pop('news', None)
    for kind in order:
        if kind in posts or kind in issues:
            continue
        try:
            start, products = post_inputs(lib, plan, kind)
            premium = plan['_carousels'].get(kind, {}).get('style') == 'premium'
            extras, winter = accessories.blocks(lib.available, products, previous, used, date, premium=premium)
            text, skus = captions.with_products(kind, start, lib.available, extras, winter)
            destination = private_cover_dir if kind == 'reel' and reel_video and private_cover_dir else out
            if kind != 'news':
                files.update(render(lib, plan, destination, seed=seed, kind=kind, reel_video=reel_video))
        except Exception as error:
            issues[kind] = f'не вдалося підготувати пост ({error_detail(error)})'
            files.pop(kind,None)
            print(f'{TYPES[kind]}: {error}', file=sys.stderr)
            continue
        texts[kind], selected[kind] = text, skus
        used.update(skus)
    return files, texts, selected, {kind: reason for kind, reason in issues.items() if kind not in posts}


def row_record(plan):
    return {key: value for key, value in plan.items() if not key.startswith('_') and key != 'cards'}

def collage_history(state, history):
    if 'collage_history' in state:
        return state['collage_history']
    legacy = {}
    for row in history:
        if row.get('assortment_skus'):
            legacy[row['date']] = {'date': row['date'], 'skus': row['assortment_skus']}
    for date, posts in state['posts'].items():
        if 'assortment' in posts:
            skus = published_artwork('assortment', posts['assortment'].get('content', {}))
            if skus:
                legacy[date] = {'date': date, 'skus': skus}
    rows = [legacy[key] for key in sorted(legacy)]
    last = state.get('assortment_last_skus')
    if last and (not rows or rows[-1]['skus'] != last):
        rows.append({'date': '', 'skus': last})
    return rows[-3:]


def choose_collage(lib, history, state, forbidden, anchors=()):
    previous = {sku for post in collage_history(state,history)[-1:] for sku in post['skus']}
    return assortment.build(lib, set(forbidden) | set(recent_artwork(lib, history, 1)),
                            previous, anchors, exclude_themes=previous_row_themes(history))


def joint_collages(lib, history, state, forbidden, need_cards, anchors, block):
    forbidden = set(forbidden) | set(recent_artwork(lib, history, 1))
    failure = None
    try:
        first = choose_collage(lib,history,state,forbidden,anchors)
    except assortment.Unavailable as error:
        first, failure = [], error_detail(error)
    if not need_cards or not first:
        return first,None,failure

    def card_options(excluded):
        return assortment_options(lib,state,excluded,anchors,{},history=history,block=block)

    if first:
        used = {lib.identity(painting.sku) for slide in first for painting in slide.paintings}
        alongside = card_options(forbidden | used)
        if alongside:
            return first,alongside,None
    else:
        alongside = []
    best, cards = [], None
    previous = {sku for post in collage_history(state,history)[-1:] for sku in post['skus']}
    # Compare complete card proposals with compatible collages. Reuse the measured paintings and crop costs.
    unavailable = forbidden | {lib.identity(sku) for sku in previous}
    measured = assortment.Selection(assortment.candidates(lib,unavailable))
    collagable = {lib.identity(painting.sku):painting.sku for painting in measured.items}
    tried = set()
    for candidate in card_options(forbidden):
        occupied = frozenset(collagable[key] for sku in candidate['skus'] if (key:=lib.identity(sku)) in collagable)
        if occupied in tried:
            continue
        tried.add(occupied)
        try:
            compatible = measured.build([candidate['_colour'],*anchors],
                                        exclude=occupied, exclude_themes=previous_row_themes(history))
        except assortment.Unavailable as error:
            if failure is None:
                failure=error_detail(error)
            continue
        if len(compatible)>len(best):
            best,cards=compatible,candidate
        if len(best)==len(first) or len(best)==assortment.MAX_COLLAGES:
            break
    if best:
        occupied = {lib.identity(p.sku) for slide in best for p in slide.paintings}
        return best, card_options(forbidden | occupied) or [cards], None
    return [], None, failure or 'колажі та повні картки не вдалося зібрати без повторів'


def build_assortment(lib, collages, selected, posts, state, day, out):
    products = [painting.product for collage in collages for painting in collage.paintings]
    used = {sku for entry in posts.values() for sku in entry.get('accessories', ())}
    used.update(sku for skus in selected.values() for sku in skus)
    extras, winter = accessories.blocks(lib.available, products, previous_accessories(state, day),
                                       used, datetime.date.fromisoformat(day))
    text, skus = captions.with_products('assortment', captions.assortment(collages),
                                        lib.available, extras, winter)
    return assortment.render(collages, out), text, skus, [p['articul'] for p in products]


def previous_accessories(state, day):
    past = max((date for date, posts in state['posts'].items() if date < day and posts), default=None)
    return {sku for post in state['posts'].get(past, {}).values() for sku in post.get('accessories', [])}


def remember_carousel(state, kind, record, day):
    carousel = record.get('carousel_artwork', {}).get(kind)
    if not carousel:
        return
    style = carousel['style']
    key = 'classic' if style == 'author' else style
    state.setdefault('carousel_history', {}).setdefault(key, []).append(dict(carousel, date=day))
    if style == 'assortment_cards':
        state['assortment_title_next'] = 1 - carousel['title']
    if carousel.get('classic_turn'):
        state['classic_author_next'] = not state.get('classic_author_next', False)


def remember_post(state, history, kind, record, day, count):
    remember_carousel(state, kind, record, day)
    if count:
        state['assortment_post_count'] = state.get('assortment_post_count', 0) + 1
    if kind == 'assortment' and not record.get('slot_replacements',{}).get(kind):
        previous = [row for row in collage_history(state, history) if row['date'] != day]
        state['collage_history'] = [*previous[-2:], {'date': day, 'skus': record['assortment_skus'],
                                                    'cover': record.get('collage_cover', [])}]
        state['assortment_last_skus'] = record['assortment_skus']


def row_colours(files, order):
    colours = {}
    for kind in order:
        slides = files.get(kind)
        replacement = files.get('replacement_reels',{}).get(kind)
        path = replacement['cover'] if replacement else (
            slides[0] if isinstance(slides,list) else files.get('cover') if kind=='reel' else None)
        if path:
            with Image.open(path) as image:
                colours[kind] = palette.grid_features(image)
    pairs = [(left, right, palette.row_distance(colours[left], colours[right]))
             for left, right in combinations(colours, 2)]
    if not pairs:
        return colours, None
    distance = max(value for _, _, value in pairs)
    warning = None
    if distance > palette.ROW_LIMIT:
        outlier = min(colours, key=lambda kind: palette.row_score(
            [feature for other, feature in colours.items() if other != kind]))
        others = [TYPES[kind] for kind in colours if kind != outlier]
        warning = (f'Різниця кольору {distance:.2f} за межі {palette.ROW_LIMIT:.3f}. '
                   f'«{TYPES[outlier]}» найбільше відрізняється. Бракує обкладинки цього типу '
                   f'без повторів із гамою «{"», «".join(others)}».')
    return colours, warning


def fallback_post(lib, reader, history, state, slot, occupied, colours,
                  posts, selected, workspace, out, day, block):
    state_classic = dict(state,classic_author_next=False)
    used = dict(posts)
    used.update({kind:{'accessories':skus} for kind,skus in selected.items()})
    fallback_order = ('reel', 'selection') if slot == 'assortment' else ('selection', 'reel')
    for kind in fallback_order:
        candidate_lib,plan,video,_ = select_content(
            lib,reader,history,state_classic,[kind],workspace,
            forbidden=occupied,block=block,colours=colours,layout=[kind])
        destination = Path(out)/('резерв-'+slot)
        private_destination = Path(workspace)/('резерв-'+slot) if video else None
        if private_destination:
            private_destination.mkdir(parents=True,exist_ok=True)
        files,texts,extras,_ = build_posts(
            candidate_lib,plan,[kind],destination,len(history),datetime.date.fromisoformat(day),
            previous_accessories(state,day),used,video,private_destination)
        if kind in texts:
            return kind,files,texts[kind],extras[kind],plan
    return None


def row_plan(lib, reader, history, state, order, posts, workspace, *, plan_only=False):
    block = block_artwork(state.get('assortment_post_count', 0), state)
    used = [sku for kind, post in posts.items() for sku in published_artwork(kind, post.get('content', {}))]
    forbidden = {lib.identity(sku) for sku in used} | set(recent_artwork(lib, history, 1))
    colours = [colour for kind, post in posts.items()
               if (colour := post.get('content', {}).get('row_colours', {}).get(kind))]
    collages = []
    fixed_cards = None
    collage_issue = None
    if 'assortment' in order and 'assortment' not in posts:
        collages, fixed_cards, collage_issue = joint_collages(
            lib,history,state,forbidden,'assortment_cards' in order and 'assortment_cards' not in posts,colours,block)
        forbidden.update(lib.identity(p.sku) for collage in collages for p in collage.paintings)
    missing = [kind for kind in order if kind not in posts and kind != 'assortment']
    elapsed_news = posts.get('news', {}).get('content', {})
    elapsed_cards = posts.get('assortment_cards', {}).get('content', {})
    news_size = (len(elapsed_news.get('news_first', ())) if not elapsed_news.get(
        'slot_replacements', {}).get('news') else 0)
    prior_cards = elapsed_cards.get('carousel_artwork', {}).get('assortment_cards', {})
    cards_size = len(prior_cards.get('cover_skus', ()))
    slot_rooms = set(elapsed_news.get('news_interiors', ())) if news_size else set()
    if cards_size and prior_cards.get('interior'):
        slot_rooms.add(prior_cards['interior'])
    constraints = {'forbidden':forbidden, 'block':block, 'layout':order, 'fixed_cards':fixed_cards,
                   'published_news_size':news_size, 'published_cards_size':cards_size,
                   'occupied_interiors':slot_rooms}
    covers = [(None, None)] if not collages else [
        (index, (palette.mix([p.colour for p in slide.paintings]) if plan_only else
                 palette.grid_features(assortment.cover_image(slide))))
        for index, slide in enumerate(collages) if slide.uniform
    ]
    plans = []
    for index, feature in covers:
        references = [*colours, feature] if feature is not None else colours
        candidate = select_content(lib, reader, history, state, missing, workspace, colours=references,
                                   plan_only=plan_only, **constraints)
        result = candidate[1]
        card_cover = result['_carousels'].get('assortment_cards')
        live_news_size = len(result['news_first']) or news_size
        live_cards_size = len(card_cover['cover_skus']) if card_cover else cards_size
        same_size = bool(live_news_size and live_news_size == live_cards_size)
        news_notes = result['relaxations'].get('news', ())
        history_relaxations = sum(note.startswith(('повтор картин', 'повтор наборів')) for note in news_notes)
        if history_relaxations:
            groups = ([result['_first_set']] if result['_first_set'] else []) + result['_sets']
            older_reuse = older_news_usage(candidate[0], history, groups)
        else:
            older_reuse = (0, 0)
        plans.append(((len(result['_issues']), result['_news_cover_fallback'], same_size,
                       result['_news_shortfall'], history_relaxations,
                       card_cover.get('_opening_stage', 0) if card_cover else 0,
                       older_reuse, len(news_notes), result['_repeats'], result['_row_score']),
                      index, candidate))
    _, cover_index, (lib, plan, video, download_down) = min(plans, key=lambda item: item[0])
    plan['_side_covers'] = fixed_cards
    if cover_index:
        collages = [collages[cover_index], *collages[:cover_index], *collages[cover_index+1:]]
    return lib, plan, video, download_down, missing, collages, collage_issue, colours


def row_material(lib, reader, history, state, order, fallback_kind, posts, workspace, out, day):
    previous = previous_accessories(state, day)
    block = block_artwork(state.get('assortment_post_count', 0), state)
    warnings, fallback = [], None
    lib, plan, video, download_down, missing, collages, collage_issue, colours = row_plan(
        lib, reader, history, state, order, posts, workspace)
    files, texts, selected, issues = build_posts(
        lib, plan, missing, out, len(history), datetime.date.fromisoformat(day), previous, posts, video, workspace)
    warnings.extend(plan['_warn'])
    record = row_record(plan)
    for kind in posts:
        item = posts[kind].get('content', {})
        if kind in item.get('carousel_artwork', {}):
            record['carousel_artwork'][kind] = item['carousel_artwork'][kind]
        record['artwork'][kind] = published_artwork(kind, item)
    if collage_issue:
        issues['assortment'] = collage_issue
    if collages:
        try:
            slides,caption,skus,artworks = build_assortment(lib,collages,selected,posts,state,day,out)
        except (OSError,ValueError,RuntimeError) as error:
            issues['assortment'] = error_detail(error)
            collages = []
        else:
            files['assortment'],texts['assortment'],selected['assortment'] = slides,caption,skus
            record['artwork']['assortment'] = artworks
            record['assortment_skus'] = artworks
            record['collage_cover'] = [painting.sku for painting in collages[0].paintings]
    record['slot_replacements'] = {
        slot: replacement for slot,post in posts.items()
        if (replacement := post.get('content',{}).get('slot_replacements',{}).get(slot))
    }
    for slot in order:
        if slot not in issues:
            continue
        occupied = {lib.identity(sku) for published in (*posts,*texts)
                    for sku in record['artwork'].get(published,())}
        choice = fallback_post(lib,reader,history,state,slot,occupied,
                               colours,posts,selected,workspace,out,day,block)
        if not choice:
            issues[slot] += '; не вдалося підготувати класичну карусель або рілс для заміни'
            continue
        kind, media, caption, items, alternate = choice
        reason = issues.pop(slot)
        info = {'kind':kind,'reason':reason}
        if kind=='reel':
            info.update(reel=alternate['reel'],reel_sku=alternate['reel_sku'])
            files.setdefault('replacement_reels',{})[slot] = media
        else:
            files[slot] = media[kind]
            record['carousel_artwork'][slot] = dict(alternate['_carousels'][kind],classic_turn=slot=='selection')
        record['slot_replacements'][slot] = info
        record['artwork'][slot] = alternate['artwork'][kind]
        record['round_covers'][slot] = alternate['round_covers'].get(kind,False)
        record['relaxations'][slot] = alternate['relaxations'].get(kind,[])
        texts[slot],selected[slot] = caption,items
        label = 'класична карусель' if kind=='selection' else 'рілс'
        warnings.append(f'{TYPES[slot]}: {reason}. Заміна — {label}.')
    warnings.extend(f'{TYPES[slot]}: послаблення — {", ".join(notes)}.'
                    for slot,notes in record['relaxations'].items() if notes and slot in texts)
    record['round_covers'].update({
        kind: post.get('content', {}).get('round_covers', {}).get(kind, False)
        for kind, post in posts.items()
    })
    record['interior_retries'] = [
        *(dict(item, kind='news') for item in plan.get('_interior_retries', [])),
        *(dict(value['_interior_retry'], kind=kind, slide=1)
          for kind,value in plan['_carousels'].items() if value.get('_interior_retry'))
    ]
    record['interior_failures'] = plan.get('_interior_failures', [])
    warnings.extend(f'«Новинки», набір {failure["set"]}: {failure["reason"]}.'
                    for failure in record['interior_failures'] if len(failure['skus']) == 3)
    record['interior_metrics'] = [
        *(dict(item, kind='news') for item in plan.get('_interior_metrics', [])),
        *(dict(value['_interior_metrics'], kind=kind, slide=1)
          for kind,value in plan['_carousels'].items() if value.get('_interior_metrics'))
    ]
    if 'news' in texts and 'news' not in record['slot_replacements']:
        assert record['artwork']['news'] == [sku for slide in record['news_slide_artwork'] for sku in slide]
    if fallback:
        record['collage_skipped'] = fallback['reason']
    record['card_metrics'] = [
        dict(item, kind=kind) for kind, carousel in plan['_carousels'].items()
        for item in carousel.get('_card_metrics', [])
    ]
    warnings.extend(message for item in record['card_metrics'] for message in item['warnings'])
    if collages:
        record['collages'] = [{'theme': collage.theme, 'uniform': collage.uniform,
                               'skus': [painting.sku for painting in collage.paintings]} for collage in collages]
    rotation = recent_artwork(lib, history)
    record['forced_repeats'] = []
    for kind, skus in record['artwork'].items():
        if kind == 'assortment':
            continue
        if kind == 'news' and kind not in record['slot_replacements']:
            skus = record['news_first']
            # A kit cover has already passed the dedicated four-publication cover rotation.
            if len(skus)==2:
                continue
        for sku in skus:
            prior = rotation.get(lib.identity(sku))
            if prior and kind in texts:
                detail = {'sku': sku, 'kind': kind, 'previous': prior,
                          'name': lib.details(sku)['name']}
                record['forced_repeats'].append(detail)
                warnings.append(f"Вимушений повтор {sku} «{detail['name']}», {TYPES[kind]}; попередня поява {prior[0]}.")
    record['row_colours'], warning = row_colours(files, order)
    if warning:
        warnings.append(warning)
    return order, files, texts, selected, issues, warnings, record, fallback, video, download_down


def preview(n=5, *, local_only=False, library=None, retained=(), show_planned_slots=False):
    if library is not None:
        lib, reader = library, None
    elif local_only:
        lib, reader = Library(cat.fetch()), None
    else:
        lib, reader, _, _, _ = load_lib()
    history = load_history()
    state = load_publication()
    today = datetime.datetime.now(KYIV).date()
    last = latest_complete_day(state, history, (today + datetime.timedelta(days=1)).isoformat())
    day = max(today, datetime.date.fromisoformat(last) + datetime.timedelta(days=CFG['every_days'])) if last else today
    sim = planning_history(history, state, day.isoformat())
    newest = None
    if not local_only and os.environ.get('IG_TOKEN'):
        from publish import IG
        newest = kind_of(IG(os.environ['IG_TOKEN']).latest())
    output = Path(os.environ.get('PREVIEW_OUTPUT_DIR', P('preview')))
    output.mkdir(parents=True, exist_ok=True)
    rows, lines, inventory = [], [], []
    added_names = {'chorna-kolektsiia':'Чорна колекція','kvitkova-kolektsiia':'Квіткова колекція',
                   'dukhovna-kolektsiia':'Духовна колекція','hroshova-kolektsiia':'Грошова колекція',
                   'pryroda-ta-peizazhi':'Природа та пейзажі','krainy-ta-mista':'Країни та міста',
                   'portrety,-fihury-ta-syluety':'Портрети, фігури та силуети',
                   'personazhi-ta-heroi':'Персонажі та герої','natiurmorty-ta-kukhonni-siuzhety':'Натюрморти та кухонні сюжети',
                   'abstraktsiia-i-kosmos':'Абстракція і космос','zymova-kazka':'Зимова казка',
                   'kvity':'Квіти','chorno-bili-kartyny':'Чорно-білі картини','stosunky-ta-emotsii':'Стосунки та емоції'}
    for i in range(n):
        out = output / f'p{i + 1}'
        out.mkdir(parents=True, exist_ok=True)
        date = day.isoformat()
        count = state.get('assortment_post_count', 0)
        order, fallback_kind, layout_warning = row_layout(count, sim, newest)
        existing = retained[i] if i < len(retained) else None
        if existing:
            if (existing['date'], existing['order']) != (date, order):
                raise ValueError(f'Збережений ряд {i+1} не відповідає даті й порядку')
            labels, selected = existing['labels'], existing['accessories']
            texts = {kind: (out / f'{label}.txt').read_text(encoding='utf-8') for kind, label in labels.items()}
            files = {kind: [str(path) for path in sorted(out.glob(f'{label if kind in CAROUSELS else kind}_*.jpg'))]
                     for kind, label in labels.items() if kind != 'reel'}
            if 'reel' in labels:
                files['cover'] = str(out / 'reel_cover.jpg')
            issues, warnings = existing['issues'], list(existing['warnings'])
            record = {key: value for key, value in existing.items()
                      if key not in ('date', 'order', 'published', 'accessories', 'issues', 'warnings', 'labels', 'slides')}
        else:
            labels = {}
            with TemporaryDirectory(prefix='autopost-reel-') as workspace:
                order, files, texts, selected, issues, warnings, record, fallback, _, _ = row_material(
                    lib, reader, sim, state, order, fallback_kind, {}, workspace, out, date)
                if 'cover' in files:
                    cover = out / 'reel_cover.jpg'
                    source = Path(files['cover'])
                    if source != cover:
                        cover.write_bytes(source.read_bytes())
                    files['cover'] = str(cover)
            if layout_warning:
                warnings.append(layout_warning)
        stems = set()
        for kind, caption in (texts.items() if not existing else ()):
            style = record.get('carousel_artwork', {}).get(kind, {}).get('style')
            replacement_reel = files.get('replacement_reels',{}).get(kind)
            if style == 'classic':
                label = 'Класична звичайна'
            elif style == 'author':
                label = 'Класична авторська'
            elif style == 'assortment_cards':
                label = caption.splitlines()[0]
            else:
                label = TYPES[kind]
            labels[kind] = label
            stem = label
            if stem in stems:
                stem += f' - {TYPES[kind]}'
            stems.add(stem)
            labels[kind] = stem
            if replacement_reel or (kind=='reel' and isinstance(files.get(kind),str)):
                from shutil import copyfile
                media = replacement_reel or files
                ext = Path(media['reel']).suffix
                copyfile(media['reel'],out/f'{stem}{ext}')
                picture = out/f'{stem}_обкладинка.jpg'
                copyfile(media['cover'],picture)
                if replacement_reel:
                    files.setdefault('replacement_covers',{})[kind]=str(picture)
            if isinstance(files.get(kind),list) and kind in record.get('carousel_artwork',{}):
                updated = []
                for number, path in enumerate(files[kind], 1):
                    target = out / f'{stem}_{number:02}.jpg'
                    Path(path).rename(target)
                    updated.append(str(target))
                files[kind] = updated
            (out / f'{stem}.txt').write_text(caption + '\n', encoding='utf-8')
        images = {kind: slides[0] for kind, slides in files.items() if isinstance(slides,list)}
        if 'reel' not in images:
            images['reel'] = files.get('cover')
        images.update(files.get('replacement_covers',{}))
        rows.append([images.get(kind) for kind in reversed(order)])
        actual = [kind for kind in order if kind in texts]
        planned = [kind for kind in order if kind in texts]
        included = planned if show_planned_slots else actual
        if show_planned_slots and len(included) < len(order):
            warnings.append('Ряд має порожню позицію. Наступні ряди показано за розкладом за умови її заповнення.')
        inventory.append(dict(record, date=date, order=order, published=actual, accessories=selected,
                              issues=issues, warnings=warnings, labels=labels,
                              slides={kind: len(files[kind]) if isinstance(files.get(kind),list) else 1 for kind in planned}))
        state['posts'][date] = {kind: {'content': record, 'accessories': selected[kind],
                                      'published_at': str(index)}
                                for index, kind in enumerate(order) if kind in included}
        for kind in included:
            remember_post(state, sim, kind, record, date, True)
        if show_planned_slots:
            state['assortment_post_count'] = count + len(order)
        sim.append(dict(history_record(state, date, state['posts'][date]),
                        order=order if show_planned_slots else actual, date=date))
        newest = None
        shown = dict(labels)
        assortment_card = record.get('carousel_artwork', {}).get('assortment_cards')
        if assortment_card and assortment_card['style']=='assortment_cards':
            theme = assortment_card['theme'].rsplit('/',1)[-1]
            titles = {'zymova-kazka': 'Зимова казка', 'kvity': 'Квіти', 'tvaryny': 'Тварини',
                      'domashni-uliublentsi': 'Домашні улюбленці', 'dyki-tvaryny-ta-ptakhy': 'Дикі тварини та птахи',
                      'pryroda-ta-peizazhi': 'Природа та пейзажі', 'krainy-ta-mista': 'Країни та міста',
                      'reproduktsii-khudozhnykiv': 'Репродукції художників', 'kvitkova-kolektsiia': 'Квіткова колекція',
                      'portrety,-fihury-ta-syluety': 'Портрети, фігури та силуети',
                      'personazhi-ta-heroi': 'Персонажі та герої',
                      'osinnii-nastrii': 'Осінній настрій', 'kartyny-dlia-ditei': 'Картини для дітей',
                      'abstraktsiia-i-kosmos': 'Абстракція і космос', 'stosunky-ta-emotsii': 'Стосунки та емоції',
                      'natiurmorty-ta-kukhonni-siuzhety': 'Натюрморти та кухонні сюжети'}
            shown['assortment_cards'] += f' [{assortment_card["maker"]}, {titles.get(theme, added_names.get(theme, theme))}]'
        description = f'{date}, ряд {i + 1}: ' + ' → '.join(shown.get(kind, TYPES[kind]) for kind in order)
        lines.extend([description, *(f'Колаж {j} — ' +
                      added_names.get(item['theme'].rsplit('/',1)[-1], item['theme'])
                      for j,item in enumerate(record.get('collages', []),1)),
                      *(f'Ряд {i + 1}. {warning}' for warning in warnings), *(f'{TYPES[kind]}: {reason}' for kind, reason in issues.items())])
        print(description, flush=True)
        for message in warnings:
            if 'Колаж асортименту:' in message:
                print(message, flush=True)
        if issues:
            print(issues, flush=True)
        write_json(output / 'preview_details.json', inventory)
        day += datetime.timedelta(days=CFG['every_days'])
    if rows:
        grid(rows, output / 'preview.jpg')
    (output / 'plan.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    write_json(output / 'preview_details.json', inventory)


def preview_assortment(directory):
    # Keep the single-collage preview entry point while using the current middle row.
    import shutil
    with TemporaryDirectory(prefix='autopost-assortment-') as temporary:
        original = os.environ.get('PREVIEW_OUTPUT_DIR')
        os.environ['PREVIEW_OUTPUT_DIR'] = temporary
        try:
            preview(6, local_only=True)
        finally:
            if original is None:
                os.environ.pop('PREVIEW_OUTPUT_DIR')
            else:
                os.environ['PREVIEW_OUTPUT_DIR'] = original
        output = Path(directory)
        output.mkdir(parents=True, exist_ok=True)
        for folder in sorted(Path(temporary).glob('p[1-6]')):
            caption = folder / f"{TYPES['assortment']}.txt"
            if caption.exists():
                for image in folder.glob('assortment_*.jpg'):
                    shutil.copy2(image, output / image.name)
                shutil.copy2(caption, output / 'Опис.txt')
                return
    raise assortment.Unavailable('у найближчих шести рядах колаж не зібрався')


def preview_reel(check_instagram=False):
    lib, reader, indexed, skipped, _ = load_lib(require_channel=True)
    output = Path(os.environ.get('PREVIEW_OUTPUT_DIR', P('preview'))) / 'telegram'
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / 'report.json'
    report = {
        'indexed': len(indexed),
        'eligible': sum(entry.id in lib.channel_reels and entry.sku in lib.feat for entry in indexed),
        'skipped': [{'id': entry.id, 'link': reader.link(entry.id), 'reason': entry.reason} for entry in skipped],
    }
    report['skipped'] += [
        {'id': entry.id, 'link': reader.link(entry.id),
         'reason': ('артикул не в наявності на сайті' if entry.sku not in lib.available
                    else 'сайт не надав придатне фото для підбору кольору')}
        for entry in indexed if entry.id not in lib.channel_reels or entry.sku not in lib.feat
    ]
    write_json(report_path, report)
    day = datetime.datetime.now(KYIV).date().isoformat()
    state = load_publication()
    history = planning_history(load_history(), state, day)
    plan = make_plan(lib, history, state, ['reel'])
    post = lib.channel_reels.get(plan['reel'])
    if not post:
        raise RuntimeError('У каналі немає доступного відео для прев’ю')
    with TemporaryDirectory(prefix='autopost-reel-') as workspace:
        video = reader.download(post, workspace)
        files = render(lib, plan, output, kind='reel', reel_video=video)
        size = video.stat().st_size
        original = P('library', 'reels', Path(post.name).name)
        matched = None
        recorded = subprocess.run(
            ['git', 'rev-parse', '--verify', f'HEAD:library/reels/{Path(post.name).name}'],
            cwd=P(), capture_output=True, text=True,
        )
        if recorded.returncode == 0:
            actual = subprocess.check_output(['git', 'hash-object', str(video)], cwd=P(), text=True)
            matched = actual.strip() == recorded.stdout.strip()
        elif os.path.isfile(original):
            with open(original, 'rb') as src, video.open('rb') as dst:
                matched = hashlib.file_digest(src, 'sha256').digest() == hashlib.file_digest(dst, 'sha256').digest()
        report.update(cover=files['cover'], sku=post.sku, message_id=post.id, bytes=size,
                      telegram_bytes=post.size, matches_local_original=matched)
        write_json(report_path, report)
        if matched is False:
            raise RuntimeError('Байти завантаження відрізняються від оригіналу')
        if check_instagram:
            from publish import IG

            try:
                ig = IG(os.environ['IG_TOKEN'])
                date = datetime.date.fromisoformat(day)
                start, artworks = post_inputs(lib, plan, 'reel')
                extras, winter = accessories.blocks(lib.available, artworks, previous_accessories(state, day), set(), date)
                text, _ = captions.with_products('reel', start, lib.available, extras, winter)
                container = ig.prepare_reel_upload(video, text, files['reel_thumb_offset'])
                status = ig.container_status(container)
                report['instagram'] = {'container_id': container, 'status': status, 'upload_type': 'resumable'}
                if status != 'FINISHED':
                    raise RuntimeError(f'Неочікуваний статус контейнера: {status}')
            except Exception as error:
                report.setdefault('instagram', {'status': 'FAILED', 'upload_type': 'resumable'})
                report['instagram']['error'] = error_detail(error)
                raise
            finally:
                write_json(report_path, report)
    print(json.dumps(report, ensure_ascii=False))


def grid(rows, out, w=360, h=480, gap=4):
    def cell(path):
        if path is None:
            return Image.new('RGB', (w, h), '#eeeeee')
        im = Image.open(path).convert('RGB'); r = max(w / im.width, h / im.height)
        im = im.resize((int(im.width * r) + 1, int(im.height * r) + 1), Image.LANCZOS)
        x, y = (im.width - w) // 2, (im.height - h) // 2
        return im.crop((x, y, x + w, y + h))
    C = Image.new('RGB', (3 * w + 2 * gap, len(rows) * (h + gap)), 'white')
    for r, row in enumerate(reversed(rows)):          # сверху — самый поздний постинг, как в профиле
        for c, f in enumerate(row):
            C.paste(cell(f), (c * (w + gap), r * (h + gap)))
    C.save(out, quality=88)


def history_record(state, day, posts):
    fields = {
        'selection': ('photo', 'photo_sku', 'selection'),
        'news': ('news_first', 'news_sets', 'news_interiors', 'news_slide_artwork', 'news_set_items'),
        'reel': ('reel', 'reel_sku'),
        'assortment': ('assortment_skus', 'collage_cover'),
    }
    row, photos, photo_skus = {'artwork_by_post': {}, 'round_covers': {}, 'reel_history': []}, [], []
    for kind, post in posts.items():
        plan = post.get('content')
        if plan is None:
            plan = state['prepared'][post.get('plan_date', day)]['record']
        replacement = plan.get('slot_replacements',{}).get(kind)
        if replacement and replacement['kind']=='reel':
            row['reel_history'].append({'reel':replacement['reel'],'reel_sku':replacement['reel_sku']})
        elif not replacement:
            row.update({key: plan[key] for key in fields.get(kind, ()) if key in plan})
            if kind=='reel' and plan.get('reel'):
                row['reel_history'].append({'reel':plan['reel'],'reel_sku':plan['reel_sku']})
        row['artwork_by_post'][kind] = published_artwork(kind, plan)
        if not replacement and kind == 'assortment':
            row.setdefault('assortment_themes', []).extend(slide['theme'] for slide in plan.get('collages', ())
                                                           if slide.get('theme'))
        if not replacement and kind == 'assortment_cards':
            theme = plan.get('carousel_artwork', {}).get(kind, {}).get('theme')
            if theme:
                row.setdefault('assortment_themes', []).append(theme)
        if kind in plan.get('round_covers', {}):
            row['round_covers'][kind] = plan['round_covers'][kind]
        if kind in plan.get('carousel_artwork',{}):
            carousel = plan['carousel_artwork'][kind]
            if carousel and carousel.get('photo'):
                photos.append(carousel['photo'])
                photo_skus.append(sku_of(carousel['photo']))
    if photos:
        row.update(carousel_photos=photos, photo=photos[0], photo_sku=photo_skus[0])
    if not row['round_covers']:
        row.pop('round_covers')
    return row


def planning_history(history, state, day):
    records = {row['date']: dict(row) for row in history if row['date'] < day}
    for past, posts in state['posts'].items():
        if past < day and posts:
            order = sorted(posts, key=lambda kind: posts[kind].get('published_at', ''))
            records[past] = dict(records.get(past, {}), **history_record(state, past, posts))
            records[past].update(date=past,order=order)
    return [records[date] for date in sorted(records)]


@contextmanager
def publication_step(subject, phase):
    try:
        yield
    except Exception as error:
        if report_error(subject, phase, error) and os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
                print('error_reported=true', file=output)
        raise


def prepare_row(ig, history, state, day, posts, workspace):
    previous_plan = state['prepared'].get(day, {})
    warnings = []
    with publication_step('Увесь ряд', 'Не вдалося отримати останній пост з Instagram'):
        layout = previous_plan.get('layout')
        fallback_kind = previous_plan.get('fallback_kind')
        if layout is None:
            if previous_plan.get('order') and posts:
                layout = previous_plan['order']
                fallback_kind = previous_plan.get('assortment_replaces')
            else:
                layout, fallback_kind, warning = row_layout(
                    state.get('assortment_post_count', 0), history, kind_of(ig.latest()))
                if warning:
                    warnings.append(warning)
    for kind, post in posts.items():
        if 'content' not in post:
            post['content'] = state['prepared'][post.get('plan_date', day)]['record']
    fallback = previous_plan.get('assortment_fallback')
    order = layout
    if fallback and fallback['kind'] in posts:
        # A legacy substitution already published cannot be undone on resume.
        order = [fallback['kind'] if kind == 'assortment' else kind for kind in layout]
    with publication_step('Увесь ряд', 'Не вдалося завантажити каталог сайту або підібрати контент'):
        lib, reader, _, skipped_messages, reader_down = load_lib()
        order, files, texts, selected, issues, notes, record, new_fallback, video, download_down = row_material(
            lib, reader, history, state, order, fallback_kind, posts, workspace, P('posts', day), day)
    fallback = new_fallback or (fallback if fallback and fallback['kind'] in posts else None)
    warnings.extend(notes)
    replaces = fallback_kind if 'assortment' in order else None
    count_posts = ('assortment_post_count' in state
                   or previous_plan.get('count_assortment_posts', not posts))
    with publication_step('Увесь ряд', 'Не вдалося зберегти матеріали або план публікації'):
        urls = {}
        carousel_kinds = [kind for kind in order if isinstance(files.get(kind),list)]
        replacement_reels = files.get('replacement_reels',{})
        paths = [path for kind in carousel_kinds for path in files[kind]]
        paths.extend(media['cover'] for media in replacement_reels.values() if 'reel_thumb_offset' not in media)
        if 'cover' in files and not video:
            paths.append(files['cover'])
        if paths:
            commit(f'post {day}: media', paths)
            revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=P(), text=True).strip()
            urls = {kind: [raw_url(path, revision) for path in files[kind]]
                    for kind in carousel_kinds if kind in files}
            if isinstance(files.get('reel'),str) and not video:
                urls.update({kind: raw_url(files[kind],revision) for kind in ('reel','cover')})
            urls['replacement_reels'] = {
                slot:{kind:raw_url(media[kind],revision) for kind in ('reel','cover')}
                for slot,media in replacement_reels.items() if 'reel_thumb_offset' not in media}
        bad_captions = [reader.link(entry.id) for entry in skipped_messages if entry.bad_caption]
        prepared = {'order': order, 'layout': layout, 'fallback_kind': fallback_kind, 'urls': urls,
                    'texts': texts, 'record': record, 'assortment_replaces': replaces,
                    'assortment_fallback': fallback,
                    'count_assortment_posts': count_posts,
                    'accessories': selected, 'issue_notice': previous_plan.get('issue_notice'),
                    'reel_bad_captions': bad_captions}
        notices = state.setdefault('reel_channel_notices', {})
        announce_reader_down = (reader_down or download_down) and notices.get('last_unavailable_day') != day
        if announce_reader_down:
            notices['last_unavailable_day'] = day
        state['prepared'][day] = prepared
        write_json(PUBLICATION, state)
        commit(f'post {day}: prepare row', [PUBLICATION])
    if announce_reader_down:
        send_report(ReaderUnavailable.report_detail)
    if issues and issues != prepared['issue_notice']:
        descriptions = '\n'.join(f'{TYPES[kind]} — {reason}' for kind, reason in issues.items())
        if send_report(f'Автопостинг: пропущено пости.\n{descriptions}\n{run_url()}'):
            prepared['issue_notice'] = issues
            with publication_step('Увесь ряд', 'Не вдалося зберегти позначку звіту'):
                write_json(PUBLICATION, state)
                commit(f'post {day}: record issue notice', [PUBLICATION])
    direct = {slot:(media['reel'],media['reel_thumb_offset'],media['cover']) for slot,media in replacement_reels.items()
              if 'reel_thumb_offset' in media}
    if 'reel_thumb_offset' in files:
        direct['reel'] = (video,files['reel_thumb_offset'],files['cover'])
    return prepared,warnings,direct


def save_post(state, history, day, kind, media_id, published_at):
    actual_day = published_at.date().isoformat()
    posts = state['posts'].setdefault(actual_day, {})
    prepared = state['prepared'][day]
    if kind in posts:
        if posts[kind]['id'] != media_id:
            raise UnknownPublicationResult()
        return
    posts[kind] = {
        'date': actual_day,
        'id': media_id,
        'published_at': published_at.isoformat(),
        'plan_date': day,
        'content': prepared['record'],
        'row_order': prepared['order'],
        'accessories': prepared.get('accessories', {}).get(kind, []),
    }
    remember_post(state, history, kind, prepared['record'], actual_day, prepared.get('count_assortment_posts'))
    if kind == 'assortment' and not prepared['record'].get('slot_replacements',{}).get(kind):
        posts[kind]['replaces'] = prepared['assortment_replaces']
    fallback = prepared.get('assortment_fallback')
    if fallback and fallback['kind'] == kind:
        posts[kind]['assortment_fallback_reason'] = fallback['reason']
    state.pop('inflight', None)
    paths = [PUBLICATION]
    if row_complete(posts):
        order = sorted(posts, key=lambda key: posts[key]['published_at'])
        record = dict(history_record(state, actual_day, posts), date=actual_day, order=order,
                      media={key: entry['id'] for key, entry in posts.items()})
        if 'assortment' in posts:
            record['assortment_replaces'] = posts['assortment'].get('replaces')
        history.append(record)
        write_json(HISTORY, history)
        paths.append(HISTORY)
    write_json(PUBLICATION, state)
    commit(f'post {actual_day}: {kind} published', paths)


def recover_inflight(ig, state, history, day):
    pending = state.get('inflight')
    if not pending:
        return None
    phase = 'Не вдалося перевірити результат попередньої спроби в Instagram'
    with publication_step(TYPES[pending['kind']], phase):
        container_status = ig.container_status(pending['container'])
        if container_status in ('FINISHED', 'ERROR', 'EXPIRED'):
            del state['inflight']
            write_json(PUBLICATION, state)
            commit(f'post {day}: clear unpublished container', [PUBLICATION])
            return None
        if container_status != 'PUBLISHED':
            raise UnknownPublicationResult()

        # Instagram confirms it published the container, but a lost response has no media ID.
        kind = pending['kind']
        plan = state['prepared'][pending['plan_date']]
        after = datetime.datetime.fromisoformat(pending['requested_at']).replace(microsecond=0)
        matches = []
        for media in ig.recent_media(30):
            stamp = datetime.datetime.fromisoformat(media['timestamp'].replace('+0000', '+00:00'))
            actual_kind = plan['record'].get('slot_replacements',{}).get(kind,{}).get('kind',kind)
            same_kind = media.get('media_product_type') == 'REELS' if actual_kind == 'reel' else (
                media.get('media_type') in ('CAROUSEL_ALBUM', 'IMAGE'))
            if stamp >= after and same_kind and (media.get('caption') or '').strip() == plan['texts'][kind].strip():
                matches.append((media['id'], stamp.astimezone(KYIV)))
        if len(matches) != 1:
            raise UnknownPublicationResult()
        media_id, stamp = matches[0]
        save_post(state, history, pending['plan_date'], kind, media_id, stamp)
        report_assortment_fallback(state, stamp.date().isoformat(), kind)
        return kind if stamp.date().isoformat() == day else None


def create_container(ig, state, day, kind, urls, texts, direct, cleanup):
    pending = state.get('inflight')
    if pending:
        if pending['kind'] != kind or pending['plan_date'] != day:
            raise UnknownPublicationResult()
        return pending['container']
    record = state['prepared'][day]['record']
    actual_kind = record.get('slot_replacements',{}).get(kind,{}).get('kind',kind)
    reel_urls = urls.get('replacement_reels',{}).get(kind,urls)
    if actual_kind=='reel' and direct:
        video, offset, cover = direct
        from publish import InstagramError
        upload_asset = cleanup.enter_context(temporary_assets())
        cover_url = upload_asset(cover)
        wait_public(cover_url, first_byte=True)
        try:
            container = ig.prepare_reel_upload(video, texts[kind], offset, cover_url=cover_url)
        except (InstagramError, OSError, http.client.HTTPException, ValueError, KeyError):
            url = upload_asset(video)
            wait_public(url, first_byte=True)
            container = ig.prepare_reel(url, cover_url, texts[kind], thumb_offset=offset)
    else:
        for url in [reel_urls['reel'],reel_urls['cover']] if actual_kind=='reel' else urls[kind]:
            wait_public(url)
        if actual_kind=='reel':
            container = ig.prepare_reel(reel_urls['reel'],reel_urls['cover'],texts[kind])
        elif len(urls[kind]) == 1:
            container = ig.prepare_photo(urls[kind][0], texts[kind])
        else:
            container = ig.prepare_carousel(urls[kind], texts[kind])
    state['inflight'] = {
        'plan_date': day, 'kind': kind, 'container': container,
        'requested_at': datetime.datetime.now(KYIV).isoformat(),
    }
    write_json(PUBLICATION, state)
    commit(f'post {day}: {kind} ready to publish', [PUBLICATION])
    return container


class UnknownPublicationResult(RuntimeError):
    report_detail = 'не вдалося однозначно визначити результат, повторну публікацію зупинено'

def report_assortment_fallback(state, day, kind):
    post = state['posts'].get(day, {}).get(kind, {})
    reason = post.get('assortment_fallback_reason')
    if not reason or post.get('assortment_fallback_reported'):
        return
    text = f'Асортимент пропущено — {reason}. Замість нього вийшов пост «{TYPES[kind]}».'
    if send_report(f'{text}\n{run_url()}'):
        post['assortment_fallback_reported'] = True
        with publication_step('Асортимент', 'Не вдалося зберегти позначку звіту про заміну'):
            write_json(PUBLICATION, state)
            commit(f'post {day}: report assortment fallback', [PUBLICATION])


def report_row(ig, order, posts, skipped, state, day):
    order = [kind for kind in order if kind in posts]
    count = sum(kind not in skipped for kind in order)
    if not count:
        return
    title = f'Автопостинг: вийшло {count} ' + ('пост' if count == 1 else 'пости')
    lines = [title]
    if skipped:
        lines.append('Вже були опубліковані, пропущено: ' + ', '.join(TYPES[kind] for kind in skipped))
    for kind in order:
        label = TYPES[kind]
        try:
            link = ig.get(posts[kind]['id'], fields='permalink')['permalink']
        except Exception as error:
            report_error(label, 'Не вдалося отримати посилання з Instagram', error)
            link = 'посилання недоступне'
        lines.append(f'{label}: {link}')
    notices = state.setdefault('reel_channel_notices', {})
    reported = notices.setdefault('bad_caption_links', [])
    invalid = [link for link in state['prepared'].get(day, {}).get('reel_bad_captions', []) if link not in reported]
    included = []
    header = 'Некоректні підписи в каналі: '
    remaining = 4000 - len('\n'.join(lines)) - len(header)
    for link in invalid:
        if len(link) + 2 > remaining:
            break
        included.append(link)
        remaining -= len(link) + 2
    if included:
        reported.extend(included)
        with publication_step('Рілс', 'Не вдалося зберегти позначки перевірених дописів'):
            write_json(PUBLICATION, state)
            commit(f'post {day}: reserve channel notices', [PUBLICATION])
        lines.append(header + ', '.join(included))
    send_report('\n'.join(lines))


class PublicationDateChanged(RuntimeError):
    report_detail = 'змінилася дата за Києвом'


def run():
    from publish import IG

    now = datetime.datetime.now(KYIV)
    day = now.date().isoformat()
    force = os.environ.get('POST_MODE') == 'force'
    if not force and (not CFG['posting_enabled'] or now.hour < CFG['post_hour']):
        return

    with publication_step('Увесь ряд', 'Не вдалося прочитати стан публікацій'):
        history = load_history()
        state = load_publication()
        posts = published_on(state, history, day)
        if row_complete(posts):
            return
        last = latest_complete_day(state, history, day)
    if not force and not day_is_due(state, history, day, CFG['every_days']):
        return

    with publication_step('Увесь ряд', 'Не вдалося підключитися до Instagram API'):
        ig = IG(os.environ['IG_TOKEN'])
        if not force and not last and not posts and day not in state['prepared']:
            latest = ig.latest()
            if latest:
                timestamp = datetime.datetime.fromisoformat(latest['timestamp'].replace('+0000', '+00:00'))
                if (now.date() - timestamp.astimezone(KYIV).date()).days < CFG['every_days']:
                    return

    recovered = recover_inflight(ig, state, history, day)
    posts = published_on(state, history, day)
    if row_complete(posts):
        order = history[-1]['order']
        report_row(ig, order, posts, [kind for kind in order if kind != recovered], state, day)
        return
    if not force and not day_is_due(state, history, day, CFG['every_days']):
        return

    with TemporaryDirectory(prefix='autopost-reel-') as workspace:
        publish_row(ig, history, state, day, posts, recovered, workspace)


def publish_row(ig, history, state, day, posts, recovered, workspace):
    prepared, warnings, direct = prepare_row(ig, planning_history(history, state, day), state, day, posts, workspace)
    urls, texts = prepared['urls'], prepared['texts']
    skipped = []
    last_post = max((post['published_at'] for post in posts.values() if 'published_at' in post), default=None)
    last_post = datetime.datetime.fromisoformat(last_post) if last_post else None
    for kind in prepared['order']:
        if kind in posts:
            if kind != recovered:
                skipped.append(kind)
            continue
        if kind not in texts:
            continue
        if last_post:
            elapsed = (datetime.datetime.now(KYIV) - last_post).total_seconds()
            time.sleep(max(0, CFG['gap_minutes'] * 60 - elapsed))
        with ExitStack() as cleanup:
            with publication_step(TYPES[kind], 'Не вдалося підготувати пост для Instagram'):
                if datetime.datetime.now(KYIV).date().isoformat() != day:
                    raise PublicationDateChanged()
                container = create_container(ig,state,day,kind,urls,texts,direct.get(kind),cleanup)
            with publication_step(TYPES[kind], 'Не вдалося підтвердити публікацію в Instagram'):
                if datetime.datetime.now(KYIV).date().isoformat() != day:
                    raise PublicationDateChanged()
                media_id = ig.publish(container)
            last_post = datetime.datetime.now(KYIV)
            with publication_step(TYPES[kind], 'Instagram прийняв пост, але не вдалося зберегти його стан'):
                save_post(state, history, day, kind, media_id, last_post)
        with publication_step(TYPES[kind], 'Публікація перейшла на наступну добу'):
            if last_post.date().isoformat() != day:
                raise PublicationDateChanged()
        report_assortment_fallback(state, day, kind)
        posts[kind] = {'id': media_id}
        print('опубліковано', TYPES[kind], media_id)
    if warnings:
        send_report('\n'.join([*warnings, run_url()]))
    report_row(ig, prepared['order'], posts, skipped, state, day)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'preview'
    if cmd == 'preview':
        args = [arg for arg in sys.argv[2:] if arg != '--local-only']
        preview(int(args[0]) if args else 5, local_only='--local-only' in sys.argv[2:])
    elif cmd == 'preview-reel':
        preview_reel(check_instagram=sys.argv[2:] == ['--check-instagram-upload'])
    elif cmd == 'preview-assortment':
        preview_assortment(sys.argv[2])
    elif cmd == 'run':
        run()
