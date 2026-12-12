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
import accessories
import assortment
from library import Library, P, painting_details
from planner import plan as make_plan
from render import render

from posting_state import (
    HISTORY, KYIV, PUBLICATION, TYPES, commit, day_is_due, latest_complete_day,
    load_publication, next_assortment_slot, published_on, read_json, row_complete, write_json,
)
from report import error_detail, report_error, run_url, send_report
from telegram_reels import ReaderUnavailable, ReelDocumentChanged, TelegramReels
from temporary_reel import temporary_url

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


def select_content(lib, reader, history, already_posted, workspace):
    plan = make_plan(lib, history)
    chosen = lib.channel_reels.get(plan['reel'])
    if not chosen or 'reel' in already_posted:
        return lib, plan, None, False
    try:
        video = reader.download(chosen, workspace)
    except ReaderUnavailable:
        lib = Library(list(lib.products.values()))
        return lib, make_plan(lib, history), None, True
    except (ReelDocumentChanged, OSError) as error:
        plan['_issues']['reel'] = f'не вдалося завантажити відео ({error_detail(error)})'
        return lib, plan, None, False
    return lib, plan, video, False


def kind_of(media):
    cap = (media or {}).get('caption') or ''
    if (media or {}).get('media_product_type') == 'REELS' or cap.startswith('Наш бестселер'):
        return 'reel'
    if cap.startswith('Оновлена'):
        return 'selection'
    return None


def order_after(newest_kind):
    """Порядок публикации в ряду: начинаем с того же типа, что сейчас самый свежий в ленте.
    Так «Новинки» всегда в средней колонке, а рилс и подборка чередуются шахматкой."""
    start = newest_kind if newest_kind in ('reel', 'selection') else 'selection'
    other = 'reel' if start == 'selection' else 'selection'
    return [start, 'news', other]

def latest_regular_kind(media, state):
    kind = kind_of(media)
    if kind or not media:
        return kind
    for day in sorted(state['posts'], reverse=True):
        assortment_post = state['posts'][day].get('assortment')
        if assortment_post and str(assortment_post['id']) == str(media.get('id')):
            return assortment_post.get('replaces')
    return None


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
    if kind == 'selection':
        products = [lib.available[sku] for sku in plan['selection']]
        return captions.selection([painting_details(p) for p in products]), products
    if kind == 'reel':
        product = lib.available[plan['reel_sku']]
        return captions.reel(painting_details(product)), [product]
    first = plan['news_first']
    kits = plan['_sets']
    products = [lib.available[sku] for sku in dict.fromkeys([*first, *(sku for kit in kits for sku in kit['items'])])]
    for product in products:
        painting_details(product)
    prices = [(1, plan['_first_set']['price'])] if plan['_first_set'] else []
    prices += [(index, kit['price']) for index, kit in enumerate(kits, start=1 + bool(first))]
    return captions.news(prices), products


def build_posts(lib, plan, order, out, seed, date, previous, posts, reel_video=None, private_cover_dir=None):
    files, texts, selected = {}, {}, {}
    issues = dict(plan['_issues'])
    used = {sku for entry in posts.values() for sku in entry.get('accessories', [])}
    for kind in order:
        if kind in posts or kind in issues:
            continue
        try:
            start, products = post_inputs(lib, plan, kind)
            extras, winter = accessories.blocks(lib.available, products, previous, used, date)
            text, skus = captions.with_products(kind, start, lib.available, extras, winter)
            destination = private_cover_dir if kind == 'reel' and reel_video and private_cover_dir else out
            files.update(render(lib, plan, destination, seed=seed, kind=kind, reel_video=reel_video))
        except Exception as error:
            issues[kind] = f'не вдалося підготувати пост ({error_detail(error)})'
            print(f'{TYPES[kind]}: {error}', file=sys.stderr)
            continue
        texts[kind], selected[kind] = text, skus
        used.update(skus)
    return files, texts, selected, {kind: reason for kind, reason in issues.items() if kind not in posts}


def row_record(plan):
    return {key: value for key, value in plan.items() if not key.startswith('_') and key != 'cards'}

def assortment_context(lib, plan, present, posts):
    excluded = set()
    references = []
    for kind in present:
        record = posts.get(kind, {}).get('content', plan)
        if kind == 'selection':
            excluded.update(record.get('selection', ()))
            references.append(record.get('photo_sku'))
            excluded.add(record.get('photo_sku'))
        elif kind == 'reel':
            references.append(record.get('reel_sku'))
            excluded.add(record.get('reel_sku'))
        elif kind == 'news':
            references.extend(record.get('news_first', ()))
            references.extend(sku for kit in plan.get('_sets', ()) if kit['sku'] in record.get('news_sets', ())
                              for sku in kit['items'])
    return excluded, [lib.feat[sku] for sku in dict.fromkeys(references) if sku in lib.feat]


def build_assortment(lib, plan, replaces, files, selected, posts, state, day, out):
    present = (files.keys() | posts.keys()) - {replaces}
    excluded, colours = assortment_context(lib, plan, present, posts)
    collages = assortment.build(lib, excluded, state.get('assortment_last_skus', ()), colours)
    products = [painting.product for collage in collages for painting in collage.paintings]
    used = {sku for entry in posts.values() for sku in entry.get('accessories', ())}
    used.update(sku for kind, skus in selected.items() if kind != replaces for sku in skus)
    extras, winter = accessories.blocks(lib.available, products, previous_accessories(state, day),
                                       used, datetime.date.fromisoformat(day))
    text, skus = captions.with_products('assortment', captions.assortment(collages),
                                        lib.available, extras, winter)
    return assortment.render(collages, out), text, skus, [p['articul'] for p in products]


def previous_accessories(state, day):
    past = max((date for date, posts in state['posts'].items() if date < day and posts), default=None)
    return {sku for post in state['posts'].get(past, {}).values() for sku in post.get('accessories', [])}


def preview(n=5):
    lib, reader, _, _, _ = load_lib()
    history = load_history()
    state = load_publication()
    day = datetime.datetime.now(KYIV).date()
    sim = planning_history(history, state, day.isoformat())
    newest = sim[-1].get('order', [None])[-1] if sim else None
    if os.environ.get('IG_TOKEN'):
        from publish import IG
        newest = kind_of(IG(os.environ['IG_TOKEN']).latest())
    output = Path(os.environ.get('PREVIEW_OUTPUT_DIR', P('preview')))
    output.mkdir(parents=True, exist_ok=True)
    previous = previous_accessories(state, day.isoformat())
    rows, lines, inventory = [], [], []
    print(f'Доступно: картин {len(lib.paintings)}, наборів {len(lib.sets)}, '
          f'фото {len(lib.photos)}, відео {len(lib.reels)}, '
          f'аксесуарів {sum(accessories.usable(lib.available, sku) for sku in accessories.ITEMS)}, '
          f'зимових товарів {sum(accessories.usable(lib.available, sku) for sku in accessories.WINTER)}')
    for i in range(n):
        out = output / f'p{i+1}'
        order = order_after(newest)
        with TemporaryDirectory(prefix='autopost-reel-') as workspace:
            lib, plan, video, _ = select_content(lib, reader, sim, {}, workspace)
            files, texts, selected, issues = build_posts(lib, plan, order, out, len(sim), day, previous, {}, video)
        for kind, caption in texts.items():
            (out / f'{kind}.txt').write_text(caption + '\n', encoding='utf-8')
        data = {'date': day.isoformat(), 'order': order, 'cards': plan['cards'], **row_record(plan),
                'accessories': selected, 'issues': issues, 'warnings': plan['_warn'],
                'slides': {kind: len(files.get(kind, [])) for kind in ('selection', 'news')}}
        inventory.append(data)
        if texts:
            images = {'selection': next(iter(files.get('selection', [])), None),
                      'news': next(iter(files.get('news', [])), None), 'reel': files.get('cover')}
            rows.append([images[kind] for kind in reversed(order)])
            newest = next(kind for kind in reversed(order) if kind in texts)
            previous = {sku for skus in selected.values() for sku in skus}
            sim.append(dict(row_record(plan), order=order))
        lines.append(f"Ряд {i+1}: " + ' → '.join(TYPES[kind] for kind in order if kind in texts)
                     + (f" | пропущено: {issues}" if issues else ''))
        day += datetime.timedelta(days=CFG['every_days'])
    if rows:
        grid(rows, output / 'preview.jpg')
    (output / 'plan.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    write_json(output / 'preview_details.json', inventory)
    print('\n'.join(lines))

def preview_assortment(directory):
    """Exercise the same builder using current stock and local reference media."""
    lib = Library(cat.fetch())
    state, history = load_publication(), load_history()
    today = datetime.datetime.now(KYIV).date()
    last = latest_complete_day(state, history, (today + datetime.timedelta(days=1)).isoformat())
    day = max(today, datetime.date.fromisoformat(last) + datetime.timedelta(days=CFG['every_days'])) if last else today
    sim = planning_history(history, state, day.isoformat())
    newest = sim[-1].get('order', [None])[-1] if sim else None
    if newest == 'assortment':
        newest = state['posts'].get(last, {}).get('assortment', {}).get('replaces')
    count = state.get('assortment_post_count', 0)
    for _ in range(6):
        order = order_after(newest)
        plan = make_plan(lib, sim)
        # Forecast normal three-post rows; the real publisher counts confirmed posts.
        slot = next_assortment_slot(count, order)
        if slot:
            present = {kind: None for kind in order if kind not in plan['_issues']}
            files, text, _, _ = build_assortment(lib, plan, slot, present, {}, {}, state,
                                                day.isoformat(), directory)
            (Path(directory) / 'Опис.txt').write_text(text + '\n', encoding='utf-8-sig')
            print(f'{day}: позиція {order.index(slot)+1}, замінює «{TYPES[slot]}», колажів {len(files)}')
            return
        sim.append(dict(row_record(plan), order=order, date=day.isoformat()))
        newest = order[-1]
        count += len(order)
        day += datetime.timedelta(days=CFG['every_days'])
    raise assortment.Unavailable('у найближчих шести рядах немає позиції для «Асортименту»')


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
    plan = make_plan(lib, history)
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


def used_content(state, day, posts):
    fields = {
        'selection': ('photo', 'photo_sku', 'selection'),
        'news': ('news_first', 'news_sets'),
        'reel': ('reel', 'reel_sku'),
        'assortment': ('assortment_skus',),
    }
    row = {}
    for kind, post in posts.items():
        plan = post.get('content')
        if plan is None:
            plan = state['prepared'][post.get('plan_date', day)]['record']
        row.update({key: plan[key] for key in fields[kind] if key in plan})
    return row


def planning_history(history, state, day):
    records = list(history)
    complete_days = {row['date'] for row in history}
    for past, posts in state['posts'].items():
        if past < day and past not in complete_days:
            records.append(dict(used_content(state, past, posts), date=past))
    return sorted(records, key=lambda row: row['date'])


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
    with publication_step('Увесь ряд', 'Не вдалося отримати останній пост з Instagram'):
        regular_order = (previous_plan.get('regular_order') or previous_plan.get('order')
                         or order_after(latest_regular_kind(ig.latest(), state)))
    assortment_post = posts.get('assortment', {})
    replaces = assortment_post.get('replaces')
    order = ['assortment' if kind == replaces else kind for kind in regular_order]
    # Older state may still refer to the original prepared row for a published post.
    for post in state['posts'].get(day, {}).values():
        if 'content' not in post:
            post['content'] = state['prepared'][post['plan_date']]['record']
    with publication_step('Увесь ряд', 'Не вдалося завантажити каталог сайту або підібрати контент'):
        lib, reader, _, skipped_messages, reader_down = load_lib()
        lib, plan, video, download_down = select_content(lib, reader, history, posts, workspace)
    out = P('posts', day)
    files, texts, selected, issues = build_posts(
        lib, plan, order, out, len(history), datetime.date.fromisoformat(day),
        previous_accessories(state, day), posts, video, workspace,
    )
    fallback = previous_plan.get('assortment_fallback')
    record = row_record(plan)
    count_posts = ('assortment_post_count' in state
                   or previous_plan.get('count_assortment_posts', not posts))
    slot = next_assortment_slot(state.get('assortment_post_count', 0),
                                (kind for kind in order if kind in texts and kind in files)) if count_posts else None
    if slot and not replaces:
        try:
            slides, text, skus, artworks = build_assortment(
                lib, plan, slot, files, selected, posts, state, day, out)
        except Exception as error:
            fallback = {'kind': slot, 'reason': error_detail(error)}
            print(f"Асортимент: {fallback['reason']}", file=sys.stderr)
        else:
            replaces = slot
            order[order.index(slot)] = 'assortment'
            files.pop(slot, None)
            texts.pop(slot)
            selected.pop(slot)
            if slot == 'reel':
                files.pop('cover', None)
                files.pop('reel_thumb_offset', None)
            files['assortment'] = slides
            texts['assortment'] = text
            selected['assortment'] = skus
            record['assortment_skus'] = artworks
            fallback = None
    with publication_step('Увесь ряд', 'Не вдалося зберегти матеріали або план публікації'):
        urls = {}
        carousel_kinds = ('selection', 'news', 'assortment')
        paths = [path for kind in carousel_kinds for path in files.get(kind, [])]
        if 'cover' in files and not video:
            paths.append(files['cover'])
        if paths:
            commit(f'post {day}: media', paths)
            revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=P(), text=True).strip()
            urls = {kind: [raw_url(path, revision) for path in files[kind]]
                    for kind in carousel_kinds if kind in files}
            if 'reel' in files and not video:
                urls.update({kind: raw_url(files[kind], revision) for kind in ('reel', 'cover')})
        bad_captions = [reader.link(entry.id) for entry in skipped_messages if entry.bad_caption]
        prepared = {'order': order, 'regular_order': regular_order, 'urls': urls,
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
    direct = (video, files['reel_thumb_offset']) if 'reel_thumb_offset' in files else None
    return prepared, plan['_warn'], direct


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
        'accessories': prepared.get('accessories', {}).get(kind, []),
    }
    if prepared.get('count_assortment_posts'):
        state['assortment_post_count'] = state.get('assortment_post_count', 0) + 1
    if kind == 'assortment':
        posts[kind]['replaces'] = prepared['assortment_replaces']
        state['assortment_last_skus'] = prepared['record']['assortment_skus']
    fallback = prepared.get('assortment_fallback')
    if fallback and fallback['kind'] == kind:
        posts[kind]['assortment_fallback_reason'] = fallback['reason']
    state.pop('inflight', None)
    paths = [PUBLICATION]
    if row_complete(posts):
        order = sorted(posts, key=lambda key: posts[key]['published_at'])
        record = dict(used_content(state, actual_day, posts), date=actual_day, order=order,
                      media={key: entry['id'] for key, entry in posts.items()})
        if 'assortment' in posts:
            record['assortment_replaces'] = posts['assortment']['replaces']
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
            same_kind = media.get('media_product_type') == 'REELS' if kind == 'reel' else (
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
    if kind == 'reel' and direct:
        video, offset = direct
        from publish import InstagramError
        try:
            container = ig.prepare_reel_upload(video, texts[kind], offset)
        except (InstagramError, OSError, http.client.HTTPException, ValueError, KeyError):
            url = cleanup.enter_context(temporary_url(video))
            wait_public(url, first_byte=True)
            container = ig.prepare_reel(url, None, texts[kind], thumb_offset=offset)
    else:
        for url in [urls['reel'], urls['cover']] if kind == 'reel' else urls[kind]:
            wait_public(url)
        if kind == 'reel':
            container = ig.prepare_reel(urls['reel'], urls['cover'], texts[kind])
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
                container = create_container(ig, state, day, kind, urls, texts, direct, cleanup)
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
        if kind == 'reel' and warnings:
            send_report('\n'.join([*warnings, run_url()]))
    report_row(ig, prepared['order'], posts, skipped, state, day)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'preview'
    if cmd == 'preview':
        preview(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    elif cmd == 'preview-reel':
        preview_reel(check_instagram=sys.argv[2:] == ['--check-instagram-upload'])
    elif cmd == 'preview-assortment':
        preview_assortment(sys.argv[2])
    elif cmd == 'run':
        run()
