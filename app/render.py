"""Сборка картинок для постинга по плану."""
import os
from PIL import Image, ImageOps
import cards
import interiors


def render(lib, plan, outdir, seed=0, kind=None, reel_video=None):
    os.makedirs(outdir, exist_ok=True)
    files = {}
    if kind in plan['_carousels']:
        files[kind] = render_selection(lib, plan['_carousels'][kind], outdir, kind)
    if kind in (None, 'news') and (plan['news_first'] or plan['_sets']):
        files['news'] = render_news(lib, plan, outdir, seed)
    if kind in (None, 'reel') and plan['reel']:
        files['reel'] = str(reel_video) if reel_video else lib.reels[plan['reel']]
        files['cover'] = os.path.join(outdir, 'reel_cover.jpg')
        if reel_video:
            cover = lib.make_reel_cover(files['reel'], files['cover'], plan['reel_sku'])
        else:
            from shutil import copyfile
            copyfile(lib.local_reel_cover(plan['reel']), files['cover'])
        if reel_video:
            files['reel_thumb_offset'] = round(cover['cover_time'] * 1000)
    return files


def render_selection(lib, carousel, outdir, kind):
    if carousel.get('interior'):
        photo, rejected, metrics = interiors.render(lib, carousel['interior'], carousel['cover_skus'], first=True, audit=True, output_side=1080)
        carousel['_interior_metrics'] = metrics
        if rejected:
            carousel['_interior_retry'] = {'template': carousel['interior'], 'skus': carousel['cover_skus'], 'reasons': rejected}
        photo = photo.resize((1080, 1080), Image.Resampling.LANCZOS)
    else:
        with Image.open(lib.photos[carousel['photo']]) as source:
            photo = ImageOps.fit(ImageOps.exif_transpose(source).convert('RGB'), (1080, 1080), Image.LANCZOS)
    path = os.path.join(outdir, f'{kind}_01.jpg')
    photo.save(path, quality=92)
    files = [path]
    for slide, sku in enumerate(carousel['skus'], 2):
        path = os.path.join(outdir, f'{kind}_{slide:02d}.jpg')
        card, metrics = cards.render(lib, sku, carousel['style'] == 'premium', audit=True)
        card.save(path, quality=92)
        carousel.setdefault('_card_metrics', []).append(dict(metrics, slide=slide))
        files.append(path)
    return files


class NewsCoverError(ValueError):
    pass


def render_news(lib, plan, outdir, seed):
    files, placed, retained, used = [], [], [], set()
    first_items = plan['news_first']
    first = (plan['_first_interior'], first_items, None)
    slides = [first] if first_items else []
    slides.extend((entry['interior'], entry['items'], entry) for entry in plan['_sets'])
    assigned = {name for name,_,_ in slides}
    cover_templates = {item['interior'] for item in plan['_carousels'].values() if item.get('interior')}
    for original, skus, entry in slides:
        is_first = entry is None
        news_pair = is_first and len(skus)==2
        i = len(files)+1
        exclude = used | cover_templates | (assigned-{original})
        alternatives = interiors.options(lib, skus, is_first, exclude, news_pair=news_pair)
        names = dict.fromkeys((original, *alternatives))
        image = None
        attempts = 0
        for name in names:
            if name in used:
                continue
            attempts += 1
            try:
                image, rejected, metrics = interiors.render(lib, name, skus, first=is_first, audit=True, news_pair=news_pair)
            except (ValueError, OSError) as exc:
                plan.setdefault('_interior_retries', []).append(
                    {'slide': i, 'template': name, 'skus': skus, 'reasons': [str(exc)]})
                continue
            if rejected:
                plan.setdefault('_interior_retries', []).append(
                    {'slide': i, 'template': name, 'skus': skus, 'reasons': rejected})
            break
        if image is None:
            if is_first:
                raise NewsCoverError('У «Новинках» немає обкладинки, що пройшла перевірку')
            plan.setdefault('_interior_failures', []).append({
                'set': entry['sku'], 'skus': skus, 'reason': 'Жоден варіант інтер’єру не пройшов перевірку'})
            continue
        metrics.update(slide=i, first_attempt=metrics['first_attempt'] and attempts==1)
        plan.setdefault('_interior_metrics', []).append(metrics)
        used.add(name)
        placed.append((name, list(skus)))
        if entry is not None:
            retained.append(dict(entry, interior=name))
        path = os.path.join(outdir, f'news_{i:02d}.jpg')
        image.resize((1440, 1440), Image.Resampling.LANCZOS).save(path, quality=92)
        files.append(path)
    plan['_sets'] = retained
    plan['news_interiors'] = [name for name,_ in placed]
    plan['news_slide_artwork'] = [skus for _,skus in placed]
    plan['news_sets'] = ([plan['_first_set']['sku']] if plan['_first_set'] else []) + [entry['sku'] for entry in retained]
    plan['news_set_items'] = ([list(placed[0][1])] if plan['_first_set'] else []) + [list(entry['items']) for entry in retained]
    plan['artwork']['news'] = [sku for _,skus in placed for sku in skus]
    return files
