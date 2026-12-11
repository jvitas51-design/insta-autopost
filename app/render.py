"""Сборка картинок для постинга по плану."""
import os
from PIL import Image, ImageOps
from compose import render_template
from cover import cover_frame
from planner import interior_kinds, fits_grid
from library import P, display_size
import headers


def _tpl(lib, group, name):
    t = lib.templates[group][name]
    return Image.open(P('library', 'templates', t['file'])).convert('RGB'), t['slots']


def center_crop(img, slots, width_share=None, cy_share=0.42):
    """Квадрат вокруг картин: по центру по горизонтали, чуть выше середины по вертикали,
    как на первых слайдах «Новинок» в ленте. Нужен, чтобы в сетке картина стояла ровно по центру."""
    x0 = min(s[1][0] for s in slots); x1 = max(s[1][2] for s in slots)
    y0 = min(s[1][1] for s in slots); y1 = max(s[1][3] for s in slots)
    gw, gh = x1 - x0, y1 - y0
    share = width_share or (0.5 if len(slots) == 1 else 0.68)
    S = int(max(gw / share, gh / 0.62))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    # квадрат должен помещаться в фото так, чтобы картины остались строго по центру по горизонтали
    S = int(min(S, img.width, img.height, 2 * cx, 2 * (img.width - cx), cy / cy_share, (img.height - cy) / (1 - cy_share)))
    S = max(S, int(max(gw, gh) / 0.8))
    left = int(round(cx - S / 2)); top = int(round(cy - cy_share * S))
    left = max(0, min(left, img.width - S)); top = max(0, min(top, img.height - S))
    return img.crop((left, top, left + S, top + S))


def render(lib, plan, outdir, seed=0, kind=None, reel_video=None):
    os.makedirs(outdir, exist_ok=True)
    files = {}
    if kind in (None, 'selection') and plan['photo'] and plan['cards']:
        files['selection'] = render_selection(lib, plan, outdir, seed)
    if kind in (None, 'news') and (plan['news_first'] or plan['_sets']):
        files['news'] = render_news(lib, plan, outdir, seed)
    if kind in (None, 'reel') and plan['reel']:
        files['reel'] = str(reel_video) if reel_video else lib.reels[plan['reel']]
        files['cover'] = os.path.join(outdir, 'reel_cover.jpg')
        cover = cover_frame(files['reel'], files['cover'])
        if reel_video:
            files['reel_thumb_offset'] = round(cover['cover_time'] * 1000)
    return files


def render_selection(lib, plan, outdir, seed):
    with Image.open(lib.photos[plan['photo']]) as source:
        photo = source.convert('RGB').resize((1080, 1080), Image.LANCZOS)
    path = os.path.join(outdir, 'sel_00.jpg')
    photo.save(path, quality=92)
    files = [path]
    cards = lib.templates['cards']
    used = {}
    for i, pair in enumerate(plan['cards'], 1):
        shape = lib.paintings[pair[0]]['shape']
        names = [name for name, template in cards.items() if template['slots'][0][0] == shape]
        name = names[(seed + used.get(shape, 0)) % len(names)]
        used[shape] = used.get(shape, 0) + 1
        image, slots = _tpl(lib, 'cards', name)
        card = render_template(image, slots, [lib.art(sku) for sku in pair])
        headers.apply(card, shape, [(lib.paintings[sku]['metallic'], display_size(lib.available[sku]), number)
                                    for number, sku in enumerate(pair, start=2 * i - 1)])
        path = os.path.join(outdir, f'sel_{i:02d}.jpg')
        card.save(path, quality=92)
        files.append(path)
    return files


def render_news(lib, plan, outdir, seed):
    kinds = interior_kinds(lib)
    files = []
    first = plan['news_first']
    if first:
        shape = lib.paintings[first[0]]['shape']
        fits = [name for name in kinds[(len(first), shape)]
                if fits_grid(lib.templates['interiors'][name])]
        name = fits[seed % len(fits)]
        image, slots = _tpl(lib, 'interiors', name)
        image = center_crop(render_template(image, slots, [lib.art(sku) for sku in first]), slots)
        path = os.path.join(outdir, 'news_01.jpg')
        image.resize((1440, 1440), Image.LANCZOS).save(path, quality=92)
        files.append(path)
    count = {}
    for i, entry in enumerate(plan['_sets'], start=len(files) + 1):
        items = entry['items']
        if items:
            key = (len(items), entry['shape'])
            names = kinds[key]
            name = names[(seed + count.get(key, 0)) % len(names)]
            count[key] = count.get(key, 0) + 1
            image, slots = _tpl(lib, 'interiors', name)
            image = render_template(image, slots, [lib.art(sku) for sku in items])
        else:
            image = ImageOps.fit(lib.art(entry['sku']), (1440, 1440), Image.LANCZOS)
        path = os.path.join(outdir, f'news_{i:02d}.jpg')
        image.resize((1440, 1440), Image.LANCZOS).save(path, quality=92)
        files.append(path)
    return files
