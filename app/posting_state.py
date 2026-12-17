"""Kyiv publication dates and state shared by the publisher and the monitor."""
import json
import subprocess
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent.parent
KYIV = ZoneInfo('Europe/Kyiv')
HISTORY = ROOT / 'state' / 'history.json'
PUBLICATION = ROOT / 'state' / 'publication.json'
ALERTS = ROOT / 'state' / 'publication_alerts.json'
TYPES = {'selection': 'Оновлена підбірка', 'news': 'Новинки', 'reel': 'Рилс',
         'premium': 'Преміум-карусель', 'assortment_cards': 'Асортимент у картках',
         'assortment': 'Колаж асортименту'}
STANDARD_TYPES = {'selection', 'news', 'reel'}
CAROUSELS = ('selection', 'premium', 'assortment_cards')
COLLAGE_POSITIONS = (4, 15)


def row_complete(posts):
    expected = next((post.get('row_order') for post in posts.values() if post.get('row_order')), None)
    if expected:
        return set(expected) <= posts.keys()
    if 'news' in posts and (('premium' in posts and 'reel' in posts)
                            or ('assortment_cards' in posts and len(posts) == 3)):
        return True
    kinds = set(posts)
    replacement = posts.get('assortment', {}).get('replaces')
    if replacement in STANDARD_TYPES:
        kinds.add(replacement)
    return STANDARD_TYPES <= kinds


def next_assortment_slot(count, ready):
    return next((kind for offset, kind in enumerate(ready, 1)
                 if (count + offset) % 18 in COLLAGE_POSITIONS), None)


def read_json(path, default):
    if not path.exists():
        return default
    with path.open(encoding='utf-8') as stream:
        return json.load(stream)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    temporary.replace(path)


def load_publication():
    return read_json(PUBLICATION, {'posts': {}, 'prepared': {}})


def published_on(state, history, day):
    posts = {}
    for row in history:
        if row['date'] == day:
            posts.update({kind: {'id': media_id, 'date': day}
                          for kind, media_id in row.get('media', {}).items() if media_id})
            if 'assortment' in posts:
                posts['assortment']['replaces'] = row.get('assortment_replaces')
    posts.update(state['posts'].get(day, {}))
    return posts


def latest_complete_day(state, history, before):
    dates = {row['date'] for row in history if row['date'] < before}
    dates.update(day for day, posts in state['posts'].items()
                 if day < before and row_complete(posts))
    return max(dates, default=None)


def day_is_due(state, history, day, every_days):
    last = latest_complete_day(state, history, day)
    return last is None or (date.fromisoformat(day) - date.fromisoformat(last)).days >= every_days


def git(*args):
    return subprocess.run(['git', *args], check=True, cwd=ROOT)


def commit(msg, paths):
    git('config', 'user.name', 'autopost-bot')
    git('config', 'user.email', 'autopost-bot@users.noreply.github.com')
    git('add', '--', *paths)
    status = subprocess.run(['git', 'diff', '--cached', '--quiet'], cwd=ROOT).returncode
    if status == 0:
        return
    if status != 1:
        raise RuntimeError('Не вдалося перевірити підготовлені зміни Git')
    git('commit', '-m', msg)
    for attempt in range(3):
        if subprocess.run(['git', 'push'], cwd=ROOT).returncode == 0:
            return
        if attempt < 2:
            git('pull', '--rebase', '--autostash')
    raise RuntimeError('Не вдалося зберегти зміни у GitHub')
