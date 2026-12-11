"""Точка входа.
  python app/main.py preview [N]   — план и картинка будущей сетки на N постингов вперёд
  python app/main.py run           — если пора, собрать и опубликовать очередной ряд
"""
import copy, datetime, json, os, subprocess, sys, time, urllib.request
from contextlib import contextmanager
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(__file__))
import catalog as cat
import captions
from library import Library, P
from planner import plan as make_plan
from render import render

from posting_state import (
    HISTORY, KYIV, PUBLICATION, TYPES, commit, day_is_due, latest_complete_day,
    load_publication, published_on, read_json, write_json,
)
from report import report_error, send_report

CFG = json.load(open(P('config.json'), encoding='utf-8'))


def load_history():
    return read_json(HISTORY, [])


def load_lib(on_error=None):
    os.makedirs(P('cache'), exist_ok=True)
    c, s = P('cache', 'catalog.json'), P('cache', 'sets.json')
    if os.environ.get('OFFLINE') != '1':
        json.dump(cat.fetch(), open(c, 'w'), ensure_ascii=False)
        json.dump(cat.fetch('nabory-kartyn'), open(s, 'w'), ensure_ascii=False)
    return Library(json.load(open(c)), json.load(open(s)), offline=os.environ.get('OFFLINE') == '1', on_error=on_error)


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


def raw_url(path, revision):
    repo = os.environ.get('GITHUB_REPOSITORY', 'jvitas51-design/insta-autopost')
    rel = os.path.relpath(path, P()).replace(os.sep, '/')
    return f'https://raw.githubusercontent.com/{repo}/{revision}/' + urllib.request.quote(rel)


def wait_public(url, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method='HEAD'), timeout=30) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(10)
    raise TimeoutError('Файл не з’явився за публічним посиланням: ' + url)


def describe(lib, p, n):
    nm = lambda s: captions.title(lib.products[s]['name']['ua']) if s in lib.products else captions.title(lib.reel_info.get(s, {}).get('name', s))
    sets = ', '.join(f'«{s["name"]}»' for s in p['_sets'])
    w = (' ВНИМАНИЕ: ' + '; '.join(p['_warn'])) if p.get('_warn') else ''
    return (f'Постинг {n}: рилс «{nm(p["reel"])}» ({p["reel"]}); фото со съёмки - {p["photo"]}; '
            f'первый слайд «Новинок» - ' + ' + '.join(f'«{nm(s)}»' for s in p['news_first']) + f'; наборы: {sets}; '
            f'в подборке {len(p["selection"])} картин' + w)


def preview(n=5):
    lib = load_lib()
    hist = load_history()
    sim = copy.deepcopy(hist)
    newest = None
    if os.environ.get('IG_TOKEN'):
        from publish import IG
        newest = kind_of(IG(os.environ['IG_TOKEN']).latest())
    rows, lines = [], []
    for i in range(n):
        p = make_plan(lib, sim)
        files = render(lib, p, P('preview', f'p{i+1}'), seed=len(sim))
        order = order_after(newest)
        rows.append([files['selection'][0] if k == 'selection' else files['news'][0] if k == 'news' else files['cover']
                     for k in reversed(order)])          # в ленте новейший пост слева
        lines.append(describe(lib, p, i + 1) + '; порядок публикации: ' + ' → '.join(TYPES[k] for k in order))
        newest = order[-1]
        sim.append({k: v for k, v in p.items() if not k.startswith('_') and k != 'cards'})
    grid(rows, P('preview', 'preview.jpg'))
    open(P('preview', 'plan.txt'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))


def grid(rows, out, w=360, h=480, gap=4):
    def cell(path):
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
    }
    row = {}
    for kind, post in posts.items():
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


def prepare_row(ig, history, state, day):
    with publication_step('Увесь ряд', 'Не вдалося отримати останній пост з Instagram'):
        order = order_after(kind_of(ig.latest()))
    with publication_step('Увесь ряд', 'Не вдалося завантажити каталог сайту або підібрати контент'):
        lib = load_lib(report_error)
        plan = make_plan(lib, history)
    with publication_step('Увесь ряд', 'Не вдалося зібрати зображення або відео'):
        out = P('posts', day)
        files = render(lib, plan, out, seed=len(history))
        texts = {'selection': captions.selection(),
                 'news': captions.news(([(1, plan['_first_set']['price'])] if plan.get('_first_set') else []) +
                                       [(i, s['price']) for i, s in enumerate(plan['_sets'], 2)]),
                 'reel': captions.reel(lib.reel_info[plan['reel']])}
    with publication_step('Увесь ряд', 'Не вдалося зберегти матеріали або план публікації'):
        commit(f'post {day}: media', [out])
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=P(), text=True).strip()
        urls = {kind: [raw_url(path, revision) for path in files[kind]] for kind in ('selection', 'news')}
        urls['reel'] = raw_url(files['reel'], revision)
        urls['cover'] = raw_url(files['cover'], revision)
        record = {key: value for key, value in plan.items() if not key.startswith('_') and key != 'cards'}
        prepared = {'order': order, 'urls': urls, 'texts': texts, 'record': record}
        state['prepared'][day] = prepared
        write_json(PUBLICATION, state)
        commit(f'post {day}: prepare row', [PUBLICATION])
    return prepared


def save_post(state, history, day, kind, media_id, published_at):
    actual_day = published_at.date().isoformat()
    posts = state['posts'].setdefault(actual_day, {})
    posts[kind] = {
        'date': actual_day,
        'id': media_id,
        'published_at': published_at.isoformat(),
        'plan_date': day,
    }
    state.pop('inflight', None)
    paths = [PUBLICATION]
    if TYPES.keys() <= posts.keys():
        order = sorted(posts, key=lambda key: posts[key]['published_at'])
        record = dict(used_content(state, actual_day, posts), date=actual_day, order=order,
                      media={key: entry['id'] for key, entry in posts.items()})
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
        if container_status == 'FINISHED' and pending['plan_date'] == day:
            return None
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
                media.get('media_type') == 'CAROUSEL_ALBUM')
            if stamp >= after and same_kind and (media.get('caption') or '').strip() == plan['texts'][kind].strip():
                matches.append((media['id'], stamp.astimezone(KYIV)))
        if len(matches) != 1:
            raise UnknownPublicationResult()
        media_id, stamp = matches[0]
        save_post(state, history, pending['plan_date'], kind, media_id, stamp)
        return kind if stamp.date().isoformat() == day else None


def create_container(ig, state, day, kind, urls, texts):
    pending = state.get('inflight')
    if pending:
        if pending['kind'] != kind or pending['plan_date'] != day:
            raise UnknownPublicationResult()
        return pending['container']
    for url in [urls['reel'], urls['cover']] if kind == 'reel' else urls[kind]:
        wait_public(url)
    container = (ig.prepare_reel(urls['reel'], urls['cover'], texts[kind]) if kind == 'reel'
                 else ig.prepare_carousel(urls[kind], texts[kind]))
    state['inflight'] = {
        'plan_date': day, 'kind': kind, 'container': container,
        'requested_at': datetime.datetime.now(KYIV).isoformat(),
    }
    write_json(PUBLICATION, state)
    commit(f'post {day}: {kind} ready to publish', [PUBLICATION])
    return container


class UnknownPublicationResult(RuntimeError):
    report_detail = 'не вдалося однозначно визначити результат, повторну публікацію зупинено'


def report_row(ig, order, posts, skipped):
    count = len(order) - len(skipped)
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
        if TYPES.keys() <= posts.keys():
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
    if TYPES.keys() <= posts.keys():
        order = history[-1]['order']
        report_row(ig, order, posts, [kind for kind in order if kind != recovered])
        return
    if not force and not day_is_due(state, history, day, CFG['every_days']):
        return

    prepared = state['prepared'].get(day)
    if prepared is None:
        prepared = prepare_row(ig, planning_history(history, state, day), state, day)
    urls, texts = prepared['urls'], prepared['texts']
    skipped = []
    last_post = max((post['published_at'] for post in posts.values() if 'published_at' in post), default=None)
    last_post = datetime.datetime.fromisoformat(last_post) if last_post else None
    for kind in prepared['order']:
        if kind in posts:
            if kind != recovered:
                skipped.append(kind)
            continue
        if last_post:
            elapsed = (datetime.datetime.now(KYIV) - last_post).total_seconds()
            time.sleep(max(0, CFG['gap_minutes'] * 60 - elapsed))
        with publication_step(TYPES[kind], 'Не вдалося підготувати пост для Instagram'):
            if datetime.datetime.now(KYIV).date().isoformat() != day:
                raise PublicationDateChanged()
            container = create_container(ig, state, day, kind, urls, texts)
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
        posts[kind] = {'id': media_id}
        print('опубліковано', TYPES[kind], media_id)
    report_row(ig, prepared['order'], posts, skipped)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'preview'
    if cmd == 'preview':
        preview(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    elif cmd == 'run':
        run()
