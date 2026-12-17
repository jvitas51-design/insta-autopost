"""Position site canvases on the library's marked wall areas."""
from functools import lru_cache
from itertools import permutations
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

import palette
from compose import place_canvas
from library import ROOT, P, dimensions

SIDE = 1200
GRID_EDGE = .185  # 12.5% lost to the 3:4 crop, plus 8% of the surviving width.
NEWS_PAIR_MARGIN = .05
NEWS_PAIR_GRID_EDGE = (1-.75)/2 + .75*NEWS_PAIR_MARGIN


def template_path(template):
    file = template.get('clean_file', template['file'])
    if 'wall_map' in template:
        return ROOT / 'library/templates' / file
    return Path(P('library', 'templates', file))


def scene_crop(image):
    return ImageOps.fit(ImageOps.exif_transpose(image).convert('RGB'), (SIDE, SIDE), Image.Resampling.LANCZOS)


@lru_cache(maxsize=128)
def scene_colour(path):
    with Image.open(path) as image:
        return palette.features(ImageOps.fit(ImageOps.exif_transpose(image), (96, 96)))


def physical_size(info):
    values = dimensions(info['product']['size'])
    if info['shape'] == 'round':
        return values[0], values[0]
    shorter, longer = sorted(values[:2])
    return (longer, shorter) if info['orientation'] == 'horizontal' else (shorter, longer)


WIDTH_LIMIT = {1: (30, 40), 2: (24, 27), 3: (23, 25)}
CONTRAST_MIN = 18
MIN_OBSTACLE_CLEARANCE = 2
MIN_WALL_BELOW = 8
WALL_RATIO = (1.5, 2.0)
PREFERRED_WALL_RATIO = 1.75
GAP_PREFERENCES = (4, 3, 5)
TRIPLE_HEIGHT_STEPS = (5, 8)


def edge_crop(image):
    """Detect flat full-width bands with an abrupt boundary towards the scene."""
    width, height = image.size
    sample = np.asarray(image.resize((256, 256), Image.Resampling.BOX), dtype=np.int16)
    bands = []
    for lines in (sample.transpose(1, 0, 2), sample, sample.transpose(1, 0, 2)[::-1], sample[::-1]):
        middle = lines[:, 32:-32]
        colour = np.median(middle[0], axis=0)
        uniform = (np.abs(middle[:46] - colour).max(axis=2) <= 9).mean(axis=1)
        breaks = np.flatnonzero(uniform < .96)
        end = int(breaks[0]) if len(breaks) else 46
        if not 3 <= end < 40:
            bands.append(0)
            continue
        transition = np.abs(lines[end:end+4] - colour).max(axis=2) >= 14
        # A real border ends across the frame, including outside the mounted canvases.
        sections = np.array_split(transition, 8, axis=1)
        bands.append(end if sum(part.mean() >= .60 for part in sections) >= 6 else 0)
    l, t, r, b = bands
    return (round(l*width/256), round(t*height/256),
            width-round(r*width/256), height-round(b*height/256))


def square_bounds(box):
    l, t, r, b = box
    side = min(r-l, b-t)
    x, y = (l+r-side)//2, (t+b-side)//2
    return x, y, x+side, y+side


@lru_cache(maxsize=128)
def free_wall(boundary, obstacles):
    image = Image.new('1', (101, 101))
    draw = ImageDraw.Draw(image)
    draw.polygon(boundary, fill=1)
    gap = MIN_OBSTACLE_CLEARANCE
    for left, top, right, bottom in obstacles:
        draw.rectangle((left-gap, top-gap, right+gap, bottom+gap), fill=0)
    return np.pad((1 - np.array(image, dtype=np.int32)).cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)))


def wall_spec(template):
    wall = template['wall_map']
    objects = wall.get('objects', ())
    panels = wall.get('panels', ())
    obstacles = (*wall['obstacles'], *objects, *panels)
    supports = (
        *((left, top, right, 'меблі або предмети') for left, top, right in wall['furniture']),
        *((left, top, right, 'меблі або предмети') for left, top, right, _ in objects),
        *((left, top, right, 'молдинг або стінова панель') for left, top, right, _ in panels),
    )
    return tuple(map(tuple, wall['boundary'])), tuple(map(tuple, obstacles)), supports


def clearance_to_obstacles(boxes, obstacles):
    # Measure against the exact visible bounds, before rounding to the wall grid.
    return min((
        max(left-right, x-r, top-bottom, y-b, 0)
        for x, y, right, bottom in (tuple(v*100/SIDE for v in box) for box in boxes)
        for left, top, r, b in obstacles
    ), default=None)


def obstacle_clearance(template, boxes):
    return clearance_to_obstacles(boxes, wall_spec(template)[1])


def wall_limits(template):
    wall = template['wall_map']
    return max(0, wall.get('ceiling', 0)), wall.get('floor')


def wall_baseline(supports, floor, left, right):
    candidates = ((top, source) for x, top, r, source in supports if left < r and right > x)
    return min(candidates, key=lambda point: point[0], default=(floor, 'підлога'))


def wall_clearances(template, bounds):
    left, top, right, bottom = (value*100/SIDE for value in bounds)
    ceiling, floor = wall_limits(template)
    _, _, supports = wall_spec(template)
    below_line, source = wall_baseline(supports, floor, left, right)
    return top-ceiling, below_line-bottom if below_line is not None else None, source


def composition(boxes, orientations):
    l, t = min(b[0] for b in boxes), min(b[1] for b in boxes)
    r, b = max(box[2] for box in boxes), max(box[3] for box in boxes)
    order = sorted(range(len(boxes)), key=lambda i: boxes[i][0])
    gaps = [boxes[j][0] - boxes[i][2] for i, j in zip(order, order[1:])]
    same = len(set(orientations)) == 1
    heights = [boxes[i][1] if same else (boxes[i][1]+boxes[i][3])/2 for i in order]
    return (l,t,r,b), gaps, heights


def triple_height_errors(heights, side):
    if max(heights)-min(heights) <= 1:
        return []
    steps = [b-a for a,b in zip(heights, heights[1:])]
    if abs(steps[0]-steps[1]) <= 1 and any(
            all(abs(abs(step)-side*percent/100) <= 1 for step in steps)
            for percent in TRIPLE_HEIGHT_STEPS):
        return []
    return ['Трійка має бути вирівняна або стояти рівними сходинками з кроком 5% чи 8%']


def saved_triple_errors(boxes, orientations, output_side):
    scale = output_side/SIDE
    projected = [tuple(round(value*scale) for value in box) for box in boxes]
    _, gaps, heights = composition(projected, orientations)
    errors = [] if gaps[0]==gaps[1] else ['Проміжки трійки різняться у вихідному розмірі']
    return errors + triple_height_errors(heights, output_side)


def crop_margins(boxes, width, height, *, output_side=SIDE):
    frame_width = round(output_side * width / height)
    left_edge = (output_side - frame_width) // 2
    scale = output_side / SIDE
    left = round(min(box[0] for box in boxes) * scale) - left_edge
    right = left_edge + frame_width - round(max(box[2] for box in boxes) * scale)
    return left / frame_width, right / frame_width


def geometry_errors(template, boxes, first=False, orientations=None, *, news_pair=False):
    if len(boxes) not in WIDTH_LIMIT:
        return ['Немає картин']
    orientations = orientations or tuple('horizontal' if r-l > b-t else 'vertical' for l,t,r,b in boxes)
    boundary, obstacles, _ = wall_spec(template)
    low, high = WIDTH_LIMIT[len(boxes)]
    bounds, gaps, heights = composition(boxes, orientations)
    l,t,r,b = (value*100/SIDE for value in bounds)
    eps = 200/SIDE
    errors = []
    if any(not low <= (x2-x1)*100/SIDE <= high for x1,_,x2,_ in boxes):
        errors.append('Ширина полотна поза межами')
    if r-l > 85+eps or (first and not news_pair and (l < GRID_EDGE*100-eps or r > 100-GRID_EDGE*100+eps)):
        errors.append('Ширина групи або поля обрізки 3:4 поза межами')
    if news_pair and any(min(crop_margins(boxes,w,h))<NEWS_PAIR_MARGIN for w,h in ((3,4),(4,5))):
        errors.append('На обкладинці «Новинок» бракує 5% поля після обрізки 3:4 або 4:5')
    if any(o == 'round' and abs((r-l)-(b-t)) > 1 for (l,t,r,b), o in zip(boxes, orientations)):
        errors.append('Кругле полотно має мати однакові діаметри')
    if any(not 3 <= gap*100/SIDE <= 5 for gap in gaps):
        errors.append('Проміжок між краями полотен поза 3–5%')
    if len(boxes) == 3:
        if gaps[0] != gaps[1] or gaps[0] not in {round(SIDE*gap/100) for gap in GAP_PREFERENCES}:
            errors.append('Проміжки трійки мають бути однаковими й дорівнювати 3%, 4% або 5%')
        errors.extend(triple_height_errors(heights, SIDE))
    else:
        physical = [h*100/SIDE for h in heights]
        if max(physical)-min(physical) > eps and any(
                abs(x-y) < 5-eps for i,x in enumerate(physical) for y in physical[i+1:]):
            errors.append('Висоти не вирівняні й різняться менш ніж на 5%')
    above, below, _ = wall_clearances(template, bounds)
    if below is None:
        errors.append('Під групою немає розміченої лінії підлоги')
    elif below < MIN_WALL_BELOW:
        errors.append('Вільна стіна під групою менша за 8% кадру')
    elif not WALL_RATIO[0]-.02 <= above/below <= WALL_RATIO[1]+.02:
        errors.append('Співвідношення вільної стіни над і під групою поза 1,5–2')
    clearance = clearance_to_obstacles(boxes, obstacles)
    if clearance is not None and clearance < MIN_OBSTACLE_CLEARANCE - 1e-6:
        errors.append('Менше 2% до предмета, молдинга або панелі')
    integral = free_wall(boundary, obstacles)
    for box in boxes:
        x,y,right,bottom = (round(v*100/SIDE) for v in box)
        if (min(x,y) < 0 or max(right,bottom) > 100 or
                integral[bottom+1,right+1] - integral[y,right+1] - integral[bottom+1,x] + integral[y,x]):
            errors.append('Вихід за межі вільної стіни із запасом 2%')
            break
    return errors


def offsets_for(heights, same):
    count = len(heights)
    base = np.zeros(count) if same else -(heights-heights[0])/2
    yield base
    if count > 1:
        for distance in (5, 8):
            for step in permutations(np.arange(count)*distance):
                yield base + step


def triple_offsets(heights, same):
    base = np.zeros(3) if same else (heights[0]-heights)/2
    yield base
    for step in TRIPLE_HEIGHT_STEPS:
        for pattern in ((0,step,2*step), (2*step,step,0)):
            yield base + pattern


@lru_cache(maxsize=4096)
def search_wall(boundary, obstacles, supports, ceiling, floor, sizes, first, minimum=False,
                *, actual_sizes=None, exhaustive=False, news_pair=False):
    count = len(sizes)
    low, high = WIDTH_LIMIT[count]
    low_scale = max(low / w for w, _, _ in sizes)
    high_scale = min(high / w for w, _, _ in sizes)
    if low_scale > high_scale:
        return ()
    triple = actual_sizes is not None
    orders = {}
    for order in ((tuple(range(count)),) if triple else permutations(range(count))):
        orders.setdefault(tuple(sizes[i] for i in order), order)
    integral = free_wall(boundary, obstacles)
    results = {}
    scales = (low_scale,) if minimum else np.linspace(high_scale, low_scale, 6)
    for scale in scales:
        for ordered, order in orders.items():
            widths = np.array([w*scale for w,_,_ in ordered])
            heights = np.array([w*scale/ratio for w,ratio,_ in ordered])
            same = len({orientation for _,_,orientation in ordered}) == 1
            if triple:
                widths_px = np.rint(widths*SIDE/100).astype(int)
                aspect_heights = widths_px * np.array([h/w for w,h in actual_sizes])
                visible_heights = np.rint(aspect_heights).astype(int)
                # One extra row in the slot, when needed, keeps contain() fitted by width.
                height_padding = np.ceil(aspect_heights).astype(int) - visible_heights
                widths = widths_px*100/SIDE
                heights = visible_heights*100/SIDE
            variations = tuple(triple_offsets(heights, same) if triple else offsets_for(heights, same))
            for gap in ((0,) if count == 1 else (3,) if minimum else GAP_PREFERENCES):
                span = sum(widths)+gap*(count-1)
                if span > (100-200*NEWS_PAIR_GRID_EDGE if news_pair else 63 if first else 85):
                    continue
                margin = (NEWS_PAIR_GRID_EDGE if news_pair else GRID_EDGE)*100 if first else 2
                center = (100-span)/2
                starts = np.r_[center, np.arange(np.ceil(margin), 100-margin-span+.01, 1.)]
                if not len(starts):
                    continue
                if triple:
                    starts_px = np.rint(starts*SIDE/100).astype(int)
                    offsets_px = np.r_[0, np.cumsum(widths_px[:-1]+round(SIDE*gap/100))]
                    xs_px = offsets_px[:,None] + starts_px
                    xs = xs_px*100/SIDE
                    starts = starts_px*100/SIDE
                else:
                    xs = np.r_[0, np.cumsum(widths[:-1]+gap)].reshape(-1,1) + starts
                baselines = [wall_baseline(supports, floor, x, x+span)[0] for x in starts]
                ys = np.array([point if point is not None else -100 for point in baselines])
                for variation_index, variation in enumerate(variations):
                    tail = (variation+heights).max()
                    spare = ys-ceiling-(tail-variation.min())
                    for ratio in (PREFERRED_WALL_RATIO, 1.6, 1.9, 1.5, 2.0):
                        clearance = np.maximum(MIN_WALL_BELOW, spare/(1+ratio))
                        bottoms = ys-clearance
                        tops = bottoms+variation[:,None]-tail
                        xi, ri = np.round(xs).astype(int), np.round(xs+widths[:,None]).astype(int)+1
                        ti, bi = np.round(tops).astype(int), np.round(tops+heights[:,None]).astype(int)+1
                        valid = (ti.min(axis=0) >= 0) & (bi.max(axis=0) <= 101)
                        valid &= (spare-clearance >= WALL_RATIO[0]*clearance-.01)
                        for x, top, right, bottom in zip(xi,ti,ri,bi):
                            top, bottom = top.clip(0,101), bottom.clip(0,101)
                            valid &= (integral[bottom,right] - integral[top,right] -
                                      integral[bottom,x] + integral[top,x]) == 0
                        for j in np.where(valid)[0]:
                            boxes = [None]*count
                            for i, original in enumerate(order):
                                if triple:
                                    x, y = int(xs_px[i,j]), round(tops[i,j]*SIDE/100)
                                    boxes[original] = (x,y,x+int(widths_px[i]),y+int(visible_heights[i]))
                                else:
                                    x, y = xs[i,j], tops[i,j]
                                    boxes[original] = tuple(round(v*SIDE/100) for v in (x,y,x+widths[i],y+heights[i]))
                            obstacle_gap = clearance_to_obstacles(boxes, obstacles)
                            if obstacle_gap is not None and obstacle_gap < MIN_OBSTACLE_CLEARANCE - 1e-6:
                                continue
                            rank = abs(starts[j]+span/2-50)*.12 + np.ptp(variation)*.05 + abs(gap-4)*.1 + abs(ratio-PREFERRED_WALL_RATIO)*.12
                            if minimum:
                                return (tuple(boxes),)
                            if triple:
                                boxes = [(l,t,r,b+int(pad)) for (l,t,r,b),pad in zip(boxes,height_padding)]
                                stepped = variation_index != 0
                                rank = (stepped, -int(widths_px.sum()) if stepped else 0, rank)
                            results[tuple(boxes)] = rank
                if not exhaustive and len(results) > 100:
                    break
        if not exhaustive and len(results) >= 12:
            break
    ranked = sorted(results, key=results.get)
    return tuple(ranked if exhaustive else ranked[:24])


def effective_bounds(box, entry, *, fit_width=False):
    left,top,right,bottom = box
    width,height = right-left,bottom-top
    if entry['shape'] == 'round':
        return square_bounds(box)
    pixels_x,pixels_y = entry['actual']
    if fit_width:
        # Match Pillow's width-constrained contain() for the integer triple slots.
        shown_w,shown_h = width,round(pixels_y/pixels_x*width)
    else:
        ratio = min(width/pixels_x,height/pixels_y)
        shown_w,shown_h = round(pixels_x*ratio),round(pixels_y*ratio)
    x,y = left+(right-left-shown_w)//2,top+(bottom-top-shown_h)//2
    return x,y,x+shown_w,y+shown_h


@lru_cache(maxsize=128)
def scene_luma(path):
    with Image.open(path) as source:
        return np.array(scene_crop(source).convert('L').resize((128,128), Image.Resampling.BOX), dtype=float)


def wall_luma(scene, box, circular):
    l,t,r,b = (v*128/SIDE for v in box)
    y,x = np.ogrid[:128,:128]
    if circular:
        distance = ((x-(l+r)/2)/((r-l)/2))**2 + ((y-(t+b)/2)/((b-t)/2))**2
        ring = (distance > 1.14) & (distance < 1.38)
    else:
        dx = np.maximum(l-x, x-r)
        dy = np.maximum(t-y, y-b)
        distance = np.maximum(dx,dy)
        ring = (distance >= 1) & (distance <= 4)
    return float(np.median(scene[ring]))


def art_luma(lib, sku):
    key = 'edge_luma', sku
    if key not in lib.media_colours:
        canvas = lib.canvas(sku).convert('L').resize((64,64), Image.Resampling.BOX)
        y,x = np.ogrid[:64,:64]
        if lib.card_paintings[sku]['shape'] == 'round':
            distance = ((x-31.5)**2+(y-31.5)**2)**.5
            edge = (distance >= 27) & (distance <= 30.5)
        else:
            distance = np.minimum(np.minimum(x,63-x),np.minimum(y,63-y))
            edge = (distance >= 1) & (distance <= 4)
        lib.media_colours[key] = float(np.median(np.asarray(canvas)[edge]))
    return lib.media_colours[key]


def edge_contrasts(lib, template, boxes, skus, scene=None):
    if scene is None:
        scene = scene_luma(template_path(template))
    return [abs(art_luma(lib,sku)-wall_luma(scene,box,lib.card_paintings[sku]['shape']=='round'))
            for box,sku in zip(boxes,skus)]


def arrangements(template, entries, first=False, *, exhaustive=False, news_pair=False):
    if 'wall_map' not in template or len(entries) not in WIDTH_LIMIT or (first and len(entries)>2):
        return ()
    sizes = tuple((physical_size(entry)[0], (1 if entry['shape']=='round' else round(entry['actual'][0]/entry['actual'][1], 2)),
                   entry['orientation']) for entry in entries)
    actual_sizes = None
    if len(entries) == 3:
        actual_sizes = tuple((1,1) if entry['shape']=='round' else entry['actual'] for entry in entries)
    return search_wall(*wall_spec(template), *wall_limits(template), sizes, first,
                       actual_sizes=actual_sizes, exhaustive=exhaustive, news_pair=news_pair)


def layout(lib, template, skus, first=False, scene=None, *, output_side=1440, news_pair=False):
    entries = [lib.card_paintings[sku] for sku in skus]
    orientations = [entry['orientation'] for entry in entries]
    rejected = None
    tried = set()
    for exhaustive in ((False, True) if news_pair or len(entries) == 3 else (False,)):
        candidates = arrangements(template,entries,first,exhaustive=exhaustive,news_pair=news_pair)
        if not candidates:
            break
        # Check the remaining layouts in this scene before trying another interior.
        for boxes in candidates:
            if boxes in tried:
                continue
            tried.add(boxes)
            effective = tuple(effective_bounds(box,entry,fit_width=len(entries)==3)
                              for box,entry in zip(boxes,entries))
            errors = geometry_errors(template,effective,first,orientations,news_pair=news_pair)
            if len(entries) == 3 and not errors:
                errors.extend(saved_triple_errors(effective, orientations, output_side))
            if not errors and min(edge_contrasts(lib,template,effective,skus,scene)) < CONTRAST_MIN:
                errors.append(f'Контраст краю полотна зі стіною менший ніж {CONTRAST_MIN}/255')
            if not errors:
                return boxes, rejected or []
            if rejected is None:
                rejected = errors
    return None, rejected or []


def screen_templates(templates):
    pair = ((40,.8,'vertical'),)*2
    for template in templates.values():
        if template.get('disabled'):
            continue
        if 'wall_map' not in template:
            template.update(disabled=True, reason='Вбудовані картини, немає карти предметів із запасом 2%')
        elif 'furniture' not in template['wall_map']:
            template.update(disabled=True, reason='Немає розмітки найвищих точок меблів')
        else:
            wall = (*wall_spec(template), *wall_limits(template))
            # A panel can leave room for three 23% canvases when two 24% canvases are too tall.
            groups = (pair, pair + pair[:1]) if template['wall_map'].get('panels') else (pair,)
            if not any(search_wall(*wall, sizes, False, True) for sizes in groups):
                template.update(disabled=True, reason='Вільна стіна не вміщує полотна із заданими відступами над і під групою')


def options(lib, skus, first=False, exclude=(), *, empty_only=False, news_pair=False):
    key = tuple(skus), first, empty_only, news_pair
    if key not in lib.interior_options:
        lib.interior_options[key] = tuple(find_options(lib, skus, first, empty_only, news_pair))
    yield from (name for name in lib.interior_options[key] if name not in exclude)


def find_options(lib, skus, first, empty_only, news_pair=False):
    warmth = palette.temperature([lib.feat[sku] for sku in skus])
    for name, template in lib.templates['interiors'].items():
        if template.get('disabled') or (empty_only and 'wall_map' not in template):
            continue
        temperature = palette.temperature([scene_colour(template_path(template))])
        allowed = ('neutral', warmth) if warmth in ('warm', 'cold') else ('neutral',)
        if temperature in allowed and layout(lib,template,skus,first,news_pair=news_pair)[0]:
            yield name


def predicted(lib, skus, name):
    scene = scene_colour(template_path(lib.templates['interiors'][name]))
    work = [lib.feat[sku] for sku in skus]
    return palette.mix([scene, *work], [max(2, len(work)*3), *([1] * len(work))])


def pick(lib, skus, options, anchor, recent):
    return min(options, key=lambda name: (
        palette.row_score([*anchor, predicted(lib, skus, name)]), name in recent, name))


def recrop_template(template, square):
    l,t,r,b = square
    new_scale = 100/(r-l)
    x = lambda u: (u*SIDE/100-l)*new_scale
    y = lambda v: (v*SIDE/100-t)*new_scale
    wall = template['wall_map']
    boundary, obstacles, furniture = (wall[key] for key in ('boundary', 'obstacles', 'furniture'))
    limits = {key: y(wall[key]) for key in ('floor', 'ceiling') if key in wall}
    limits.setdefault('ceiling',y(0))
    return dict(template, wall_map={
        **limits,
        'boundary': [(round(x(a)),round(y(b))) for a,b in boundary],
        'obstacles': [(x(a),y(b),x(c),y(d)) for a,b,c,d in obstacles],
        'furniture': [(x(a),y(b),x(c)) for a,b,c in furniture],
        'objects': [(x(a),y(b),x(c),y(d)) for a,b,c,d in wall.get('objects', ())],
        'panels': [(x(a),y(b),x(c),y(d)) for a,b,c,d in wall.get('panels', ())],
    })


def saved_crop(image, output_side):
    data = BytesIO()
    image.resize((output_side, output_side), Image.Resampling.LANCZOS).save(data, 'JPEG', quality=92)
    data.seek(0)
    with Image.open(data) as saved:
        edges = edge_crop(saved)
    return tuple(round(v*SIDE/output_side) for v in edges)


def render(lib, name, skus, *, first=False, audit=False, output_side=1440, news_pair=False):
    template = lib.templates['interiors'][name]
    with Image.open(template_path(template)) as file:
        backdrop = scene_crop(file)
    rejected = []
    for _ in range(3):
        scene = np.array(backdrop.convert('L').resize((128,128), Image.Resampling.BOX), dtype=float)
        boxes, layout_rejections = layout(lib,template,skus,first,scene,output_side=output_side,news_pair=news_pair)
        rejected.extend(layout_rejections)
        if not boxes:
            why = ', '.join(rejected) or 'вільна стіна, розмір і розстановка несумісні'
            raise ValueError(f'{name}: {why}')
        image = backdrop.copy()
        entries = [lib.card_paintings[sku] for sku in skus]
        rendered = [place_canvas(image, lib.canvas(sku), box, entry['shape'], shadow=7)
                    for sku, entry, box in zip(skus, entries, boxes)]
        orientations = [entry['orientation'] for entry in entries]
        errors = geometry_errors(template, rendered, first, orientations, news_pair=news_pair)
        if news_pair and any(min(crop_margins(rendered, w, h, output_side=output_side)) < NEWS_PAIR_MARGIN
                             for w, h in ((3, 4), (4, 5))):
            errors.append('Поля пари у вихідному розмірі менші за 5% після обрізки')
        if len(rendered) == 3 and not errors:
            errors.extend(saved_triple_errors(rendered, orientations, output_side))
        contrasts = edge_contrasts(lib,template,rendered,skus,scene)
        if min(contrasts) < CONTRAST_MIN:
            errors.append('Низький контраст готового полотна')
        if errors:
            raise ValueError(f'{name}: {", ".join(errors)}')
        crop = saved_crop(image, output_side)
        if crop == (0,0,SIDE,SIDE):
            break
        rejected.append('Виявлено однотонну смугу, інтер’єр обрізано й перезібрано')
        square = square_bounds(crop)
        template = recrop_template(template, square)
        backdrop = backdrop.crop(square).resize((SIDE,SIDE), Image.Resampling.LANCZOS)
    else:
        raise ValueError(f'{name}: після двох перебудов лишилася крайова смуга')
    if audit:
        (l,t,r,b), gaps, heights = composition(rendered, orientations)
        above, below, source = wall_clearances(template, (l,t,r,b))
        clearance = obstacle_clearance(template, rendered)
        percent = lambda value: round(value*100/SIDE,2)
        metrics = {'file': template.get('source_file',template['file']), 'skus': skus, 'boxes': rendered,
                   'widths': [percent(r-l) for l,t,r,b in rendered], 'gaps': [percent(g) for g in gaps],
                   'shapes': orientations, 'group_width': percent(r-l),
                   'height_positions': [percent(value) for value in heights],
                   'wall_above': round(above,2), 'wall_below': round(below,2),
                   'wall_ratio': round(above/below,3), 'wall_baseline': source,
                   'obstacle_clearance': round(clearance,3) if clearance is not None else None,
                   'heights': 'однакові' if max(heights)-min(heights)<=2 else 'різні',
                   'contrasts': contrasts, 'first_attempt': not rejected}
        return image, rejected, metrics
    return image


def preview_feature(lib, name, skus, *, output_side=1440, news_pair=False):
    key = 'interior', name, tuple(skus), output_side, news_pair
    if key not in lib.media_colours:
        lib.media_colours[key] = palette.grid_features(
            render(lib, name, skus, first=True, output_side=output_side, news_pair=news_pair))
    return lib.media_colours[key]
