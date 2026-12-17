"""Build six future rows from the fresh catalog and private reel channel."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import accessories
import library
import main
import posting_state
from full_preview_audit import audit
from publish import IG
from report import error_detail

LABEL = "ПРЕВ'Ю, НЕ ОПУБЛІКОВАНО"


def state_hashes(directory):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(directory.glob('*.json'))}


class RunReels:
    """Reuse the same current channel document only within this run."""
    def __init__(self, reader, directory):
        self.reader = reader
        self.directory = directory
        self.downloads = {}

    def download(self, post, workspace):
        if post not in self.downloads:
            self.downloads[post] = self.reader.download(post, self.directory)
        return self.downloads[post]


def build(root, source):
    destination = root / 'deliver'
    simulated = root / 'simulated-state'
    shutil.copytree(source, simulated)
    posting_state.PUBLICATION = simulated / 'publication.json'
    posting_state.HISTORY = main.HISTORY = simulated / 'history.json'
    state = posting_state.load_publication()
    history = main.load_history()
    now = dt.datetime.now(posting_state.KYIV)
    step = dt.timedelta(days=main.CFG['every_days'])
    today = now.date()
    if state.get('inflight'):
        raise RuntimeError('У стані є незавершена спроба публікації')
    if not main.CFG['posting_enabled']:
        raise RuntimeError('Плановий автопостинг вимкнено')
    day = today + dt.timedelta(days=now.hour >= main.CFG['post_hour'])
    last = posting_state.latest_complete_day(state, history, (today + dt.timedelta(days=1)).isoformat())
    if last:
        day = max(day, dt.date.fromisoformat(last) + step)
    if state['posts'].get(today.isoformat()) and not posting_state.row_complete(state['posts'][today.isoformat()]):
        raise RuntimeError('Є частково опублікований ряд, для якого потрібне окреме прев’ю залишку')
    try:
        newest = main.kind_of(IG(os.environ['IG_TOKEN']).latest())
    except Exception as error:
        raise RuntimeError(f'Не вдалося прочитати останній допис Instagram ({error_detail(error)})') from None

    lib, reader, posters, skipped, _ = main.load_lib(require_channel=True)
    reader = RunReels(reader, root / 'current-reels')
    stocks = {
        'catalog_paintings': sum(p.get('kind') == 'single'
                                and library.in_category(p, library.PAINTING_CATEGORY)
                                and not library.in_category(p, library.MOSAIC_CATEGORY)
                                for p in lib.available.values()),
        'eligible_paintings': len(lib.card_paintings),
        'catalog_kits': sum(p.get('kind') == 'kit' and library.in_category(p, library.SET_CATEGORY)
                            for p in lib.available.values()),
        'eligible_kits': len(lib.sets),
        'channel_videos': len(posters),
        'reels_with_stock': len(lib.channel_reels),
        'eligible_reels': sum(p.sku in lib.card_paintings for p in lib.channel_reels.values()),
        'accessories': sum(accessories.usable(lib.available, sku) for sku in accessories.ITEMS),
        'festive': sum(accessories.usable(lib.available, sku) for sku in accessories.WINTER),
        'skipped_channel_posts': len(skipped),
        'photos_from_shoot': len(lib.photos),
    }
    print('Поточні дані завантажено.', flush=True)
    rows, thumbnails, plan_lines = [], [], [LABEL]
    for index in range(1,7):
        date = day.isoformat()
        count = state.get('assortment_post_count',0)
        sim = main.planning_history(history,state,date)
        order, fallback, warning = main.row_layout(count,sim,newest)
        folder = destination / f'p{index}'
        folder.mkdir()
        previous_accessories = main.previous_accessories(state, date)
        with TemporaryDirectory(dir=root) as workspace:
            order, files, texts, selected, issues, warnings, record, replacement, video, unavailable = main.row_material(
                lib,reader,sim,state,order,fallback,{},workspace,folder,date)
            if 'cover' in files:
                target = folder / 'reel_cover.jpg'
                if Path(files['cover']).resolve() != target.resolve():
                    shutil.copyfile(files['cover'],target)
                files['cover'] = str(target)
        if unavailable or ('reel' in texts and not video):
            raise RuntimeError('Канал рілсів недоступний для підготовленого відео')
        if warning:
            warnings.append(warning)
        labels = {kind: main.TYPES[kind] for kind in texts}
        for kind,caption in texts.items():
            (folder / f'{labels[kind]}.txt').write_text(caption+'\n',encoding='utf-8')
        published = []
        for kind in order:
            if kind not in texts:
                break
            published.append(kind)
        covers = {kind: paths[0] for kind,paths in files.items() if isinstance(paths,list) and paths and kind in published}
        if 'reel' in published:
            covers['reel'] = files['cover']
        top = [covers.get(kind) for kind in reversed(order)]
        thumbnails.append(top)
        main.grid([top],folder/'Ряд.jpg')
        info = dict(record,date=date,order=order,labels=labels,published=published,accessories=selected,
                    previous_accessories=sorted(previous_accessories),issues=issues,warnings=warnings,start_count=count,
                    files={kind:[Path(path).name for path in paths] for kind,paths in files.items() if isinstance(paths,list)},
                    channel_reel=bool(video),replacement=replacement)
        rows.append(info)
        posts = {}
        for offset,kind in enumerate(published):
            posts[kind] = {'content':record,'accessories':selected[kind],'published_at':str(offset),
                           'row_order':order}
            main.remember_post(state,sim,kind,record,date,True)
        if posts:
            state['posts'][date] = posts
        newest = next((kind for kind in reversed(published)),None)
        if newest == 'selection':
            newest = record.get('carousel_artwork',{}).get('selection',{}).get('style',newest)
        plan_lines.append(f'{date} · ряд {index} · ' + ' → '.join(main.TYPES[kind] for kind in order))
        plan_lines.extend(f'  {kind} — {reason}' for kind,reason in issues.items())
        plan_lines.extend(f'  {note}' for note in warnings)
        posting_state.write_json(posting_state.PUBLICATION,state)
        posting_state.write_json(destination/'preview_details.json',rows)
        print(f'Ряд {index} від {date}. Підготовлено {len(published)} з {len(order)}.',flush=True)
        day += step

    main.grid(thumbnails,destination/'Сітка Instagram.jpg')
    (destination/'План рядів.txt').write_text('\n'.join(plan_lines)+'\n',encoding='utf-8')
    findings, stats = audit(lib,rows,destination)
    posting_state.write_json(destination/'verification.json',dict(availability=stocks,findings=findings,counts=stats))
    return stocks, findings, stats


def run(source):
    root = Path(os.environ['PREVIEW_ROOT'])
    destination = root/'deliver'
    original = state_hashes(source)
    checkout = state_hashes(library.ROOT/'state')
    source_revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=source.parent,text=True).strip()
    try:
        stocks, findings, stats = build(root,source)
    finally:
        unchanged = original == state_hashes(source) and checkout == state_hashes(library.ROOT/'state')
        posting_state.write_json(destination/'state_verification.json',
                                 dict(unchanged=unchanged, production_revision=source_revision, production_hashes=original))
        if not unchanged:
            raise RuntimeError('Файли стану змінилися під час симуляції')
    lines = [LABEL, f"Підготовлено {stats['posts']} із 18 постів. Карусельних слайдів {stats['slides']}.",
             'Стан публікацій звірено побайтово до і після. Імітація записувалася в окрему копію.',
             '', 'Доступність на момент прогону',
             f"Картини в наявності {stocks['catalog_paintings']}, придатні для підбору {stocks['eligible_paintings']}.",
             f"Набори в наявності {stocks['catalog_kits']}, придатні для підбору {stocks['eligible_kits']}.",
             f"Відео в каналі {stocks['channel_videos']}, із товаром у наявності {stocks['reels_with_stock']}, придатні для підбору {stocks['eligible_reels']}.",
             f"Аксесуари {stocks['accessories']} основних і {stocks['festive']} святкових. Фото зі зйомки {stocks['photos_from_shoot']}.",
             f"Пропущені записи каналу {stocks['skipped_channel_posts']}.",
             '', f"Відхилень і пропусків {len(findings)}."]
    lines.extend(f"Ряд {x['row']} · {x['post']} · слайд {x['slide']} · {x['rule']}" for x in findings)
    if not findings:
        lines.append('Усі автоматичні перевірки пройшли.')
    (destination/'Звіт перевірки.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8')


if __name__=='__main__':
    try:
        run(Path(sys.argv[1]).resolve())
    except Exception as error:
        root = Path(os.environ['PREVIEW_ROOT'])/'deliver'
        safe = error.args[0] if type(error) is RuntimeError and error.args and str(error.args[0]).startswith((
            'У стані','Плановий','Є частково','Не вдалося прочитати','Канал рілсів','Файли стану')) else error_detail(error)
        (root/'Помилка прогону.txt').write_text(f'{LABEL}\n{safe}\n',encoding='utf-8')
        print('Прогон зупинено:',safe,file=sys.stderr)
        raise SystemExit(1) from None
