"""Read-only comparison of Telegram reels with the original Git blobs."""
import asyncio
import hashlib
import os
import subprocess
import urllib.error
import urllib.request
import json
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

import catalog
from library import available, first_image, media_id, painting_details, ProductDataError, sku_of
from posting_state import ROOT, read_json, write_json
from telegram_reels import ReelPost, TelegramReels, VIDEO_EXTENSIONS, identify


def originals():
    blobs = defaultdict(list)
    tree = subprocess.check_output(['git', 'ls-tree', '-rz', 'HEAD', 'library/reels/'], cwd=ROOT)
    for raw in tree.decode().split('\0'):
        if raw:
            metadata, path = raw.split('\t', 1)
            name = Path(path).name
            if Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                blobs[metadata.split()[-1]].append(name)
    return blobs


def get_json(url, *, github=False):
    headers = {'User-Agent': 'autopost-reel-audit', 'Accept': 'application/json'}
    if github and os.environ.get('GH_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GH_TOKEN']
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
        return json.load(response)


def confirmed_zero_stock(skus):
    if not skus:
        return set()
    repo = os.environ['GITHUB_REPOSITORY']
    revisions = get_json(f'https://api.github.com/repos/{repo}/commits?sha=main&path=cache/catalog.json&per_page=30',
                         github=True)
    # These two exact product pages remain accessible outside the public listing.
    ids = {sku: product_id for sku, product_id in {
        'ABN-1010': '049ca04b-498e-40db-8c3b-c954137655d8',
        'ABN-1011': '74c2677b-b5d9-46f3-9010-128a38c6bee0',
    }.items() if sku in skus}
    for rev in revisions:
        try:
            products = get_json(f'https://raw.githubusercontent.com/{repo}/{rev["sha"]}/cache/catalog.json')
        except urllib.error.HTTPError:
            continue
        ids.update({p['articul']: p['id'] for p in products if p.get('articul') in skus and p.get('id')})
        if skus <= ids.keys():
            break
    zero = set()
    for sku, product_id in ids.items():
        try:
            product = get_json(f'https://api.artbynumbers.com.ua/api/server/products/{product_id}')
        except urllib.error.HTTPError:
            continue
        stock = product.get('availableForSale')
        if product.get('articul') == sku and type(stock) in (int, float) and stock <= 0:
            zero.add(sku)
    return zero


async def scan(reader, blobs):
    async with reader._channel() as (client, peer):
        rows = [(message, identify(message)) async for message in client.iter_messages(peer)]
        groups = Counter(m.grouped_id for m, _ in rows if m.grouped_id is not None)
        videos, other, services = [], [], []
        for m, info in rows:
            if isinstance(info, ReelPost) or info.bad_caption:
                videos.append((m, info))
            elif m.action:
                services.append(m.id)
            else:
                other.append({'id': m.id, 'link': reader.link(m.id), 'reason': info.reason,
                              'category': 'other'})
        limit = asyncio.Semaphore(5)
        with TemporaryDirectory(prefix='audit-reels-') as scratch:

            async def read_video(m, info):
                async with limit:
                    path = Path(scratch) / f'{m.id}.video'
                    try:
                        written = await client.download_media(m, file=str(path))
                        if not written or path.stat().st_size != m.document.size:
                            raise RuntimeError(f'Розмір допису {m.id} не збігся')
                        git_blob = hashlib.sha1(f'blob {path.stat().st_size}\0'.encode())
                        checksum = hashlib.sha256()
                        with path.open('rb') as data:
                            for chunk in iter(lambda: data.read(1024 * 1024), b''):
                                git_blob.update(chunk)
                                checksum.update(chunk)
                        return {'id': m.id, 'link': reader.link(m.id), 'name': m.file.name,
                                'sku': info.sku if isinstance(info, ReelPost) else None,
                                'reason': ('альбом замість одного відеофайлу' if groups[m.grouped_id] > 1
                                           else None if isinstance(info, ReelPost) else info.reason),
                                'originals': blobs.get(git_blob.hexdigest(), []),
                                'sha256': checksum.hexdigest()}
                    finally:
                        path.unlink(missing_ok=True)

            entries = await asyncio.gather(*(read_video(m, info) for m, info in videos))
    return sorted(entries, key=lambda entry: entry['id']), other, services


def main():
    reader = TelegramReels(read_json(ROOT / 'config.json', {})['reels_channel_id'])
    blobs = originals()
    videos, skipped, services = asyncio.run(scan(reader, blobs))
    products = {p['articul']: p for p in catalog.fetch() if p.get('articul')}
    zero = confirmed_zero_stock({v['sku'] for v in videos if v['sku'] and v['sku'] not in products})
    matched, hashes, problems = set(), defaultdict(list), []
    eligible = 0
    for v in videos:
        matched.update(v['originals'])
        hashes[v['sha256']].append(v['id'])
        sku = v['sku']
        label = {key: v[key] for key in ('id', 'link', 'name', 'sku')}
        if not v['originals']:
            problems.append(label | {'reason': 'файл не збігається з жодним оригіналом'})
        elif sku and sku not in {sku_of(media_id(Path(n).stem)) for n in v['originals']}:
            problems.append(label | {'reason': 'артикул не відповідає оригіналу відео'})
        reason, category = v['reason'], 'other'
        if not reason:
            p = products.get(sku)
            stock = p.get('availableForSale') if p else None
            if sku in zero or (type(stock) in (int, float) and stock <= 0):
                reason, category = 'картини немає в продажу', 'stock'
            elif not p:
                reason = 'артикул не підтверджено на сайті'
            elif not available(p):
                reason = 'сайт не повернув коректну наявність'
            else:
                try:
                    painting_details(p)
                    if not first_image(p):
                        reason = 'на сайті немає фото картини'
                except ProductDataError as error:
                    reason = error.report_detail
        if reason:
            skipped.append(label | {'reason': reason, 'category': category})
        else:
            eligible += 1
    all_originals = {n for names in blobs.values() for n in names}
    missing = sorted(all_originals - matched)
    duplicates = [ids for ids in hashes.values() if len(ids) > 1]
    report = {
        'video_posts': len(videos), 'eligible': eligible,
        'expected_originals': len(all_originals), 'matched_originals': len(matched),
        'skipped': sorted(skipped, key=lambda entry: entry['id']),
        'service_messages': services, 'duplicates': duplicates, 'missing': missing, 'problems': problems,
        'merge_ok': len(all_originals) == 34 and not duplicates and not missing and not problems
                    and all(entry['category'] == 'stock' for entry in skipped),
    }
    write_json(Path(os.environ['PREVIEW_OUTPUT_DIR']) / 'telegram' / 'report.json', report)


if __name__ == '__main__':
    main()
