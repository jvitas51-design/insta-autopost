"""Build the assortment carousel from the current site catalogue."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from pathlib import Path
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

import palette
from library import dimensions, painting_details, ProductDataError, shape_of, PAINTING_CATEGORY

THEMES = {
    'osinnii-nastrii', 'dukhovna-kolektsiia', 'chorna-kolektsiia', 'hroshova-kolektsiia',
    'kvitkova-kolektsiia', "inter'ierna-kolektsiia", 'smarahdova-kolektsiia',
    'dukhovnist-ta-harmoniia', 'hroshi-ta-dostatok', 'kvity', 'natiurmorty-ta-kukhonni-siuzhety',
    'pryroda-ta-peizazhi', 'tvaryny', 'domashni-uliublentsi', 'dyki-tvaryny-ta-ptakhy',
    'krainy-ta-mista', 'liudy-ta-personazhi', 'portrety,-fihury-ta-syluety', 'stosunky-ta-emotsii',
    'personazhi-ta-heroi', 'relihiini-siuzhety', 'reproduktsii-khudozhnykiv', 'kartyny-dlia-ditei',
    'mystetstvo,-khobi-ta-sport', 'zymova-kazka', 'chorno-bili-kartyny', 'abstraktsiia-i-kosmos',
    'patriotychni-siuzhety',
}
WIDTH, HEIGHT, GAP = 1080, 1350, 6
LIMIT = 10
MINIMUM = 3
LAYOUTS = (9, 8, 6, 5, 4)


class Unavailable(RuntimeError):
    @property
    def report_detail(self):
        return str(self)


class TooFewCollages(Unavailable):
    pass


@dataclass
class Painting:
    product: dict
    details: dict
    canvas: Image.Image
    colour: dict
    themes: tuple

    @property
    def sku(self):
        return self.product['articul']

    @property
    def pair(self):
        return self.details['size'], self.details['price']


@dataclass
class Collage:
    layout: int
    boxes: tuple
    paintings: tuple
    theme: str | None
    score: float

    @property
    def uniform(self):
        return len({p.pair for p in self.paintings}) == 1


def interior_bounds(art, expected):
    """Locate a front-facing canvas only when four strong straight edges agree."""
    h, w = art.shape[:2]
    dx = abs(np.diff(art, axis=1)).max(axis=2) > 26
    dy = abs(np.diff(art, axis=0)).max(axis=2) > 26

    def sides(strength):
        band = len(strength) // 3
        starts = sorted(range(2, band), key=lambda i: strength[i], reverse=True)[:7]
        ends = sorted(range(len(strength)-band, len(strength)-2),
                      key=lambda i: strength[i], reverse=True)[:7]
        return [(a+1,b+1) for a,b in combinations(starts+ends, 2)
                if a < band <= b and min(strength[a], strength[b]) >= .27]

    xs = sides(dx[h//3:2*h//3].mean(axis=0))
    ys = sides(dy[:,w//3:2*w//3].mean(axis=1))
    matches = []
    for l,r in xs:
        for t,b in ys:
            ratio = (r-l) / (b-t)
            if abs(min(ratio, 1/ratio)/expected - 1) > .04:
                continue
            edges = (dx[t:b,l-1].mean(), dx[t:b,r-1].mean(), dy[t-1,l:r].mean(), dy[b-1,l:r].mean())
            if min(edges) >= .78:
                matches.append((min(edges), (l+1,t+1,r-1,b-1)))
    if not matches:
        return None
    matches.sort(reverse=True)
    if len(matches) > 1 and matches[0][0] - matches[1][0] < .08:
        if max(abs(a-b) for a,b in zip(matches[0][1], matches[1][1])) > 4:
            return None
    return matches[0][1]


def canvas_photo(source, size):
    """Keep the canvas from full-bleed photos, studio photos or clear interior photos."""
    image = ImageOps.exif_transpose(source).convert('RGB')
    if min(image.size) < 100:
        return None
    sample = np.asarray(ImageOps.contain(image, (480, 480))).astype(np.int16)
    extreme = sample.max(axis=2) - sample.min(axis=2)
    neutral = (extreme < 11) & ((sample.min(axis=2) > 225) | (sample.max(axis=2) < 28))

    def bounds(axis):
        # A nearly uniform neutral bar must reach the edge across almost the full photo.
        flat = (neutral.mean(axis=axis) > .97) & (sample.mean(axis=2).std(axis=axis) < 9)
        content = np.flatnonzero(~flat)
        if not len(content):
            return None
        return int(content[0]), int(content[-1]) + 1

    horizontal, vertical = bounds(0), bounds(1)
    if not horizontal or not vertical:
        return None
    sw, sh = sample.shape[1], sample.shape[0]
    x0, x1 = horizontal
    y0, y1 = vertical
    # Remove a resampling fringe where a detected studio margin ended.
    x0, y0 = x0 + bool(x0), y0 + bool(y0)
    x1, y1 = x1 - (x1 < sw), y1 - (y1 < sh)
    expected = min(size) / max(size)
    if x1 <= x0 or y1 <= y0:
        return None
    art = sample[y0:y1, x0:x1]
    inner = interior_bounds(art, expected)
    if inner:
        l,t,r,b = inner
        x0,y0,x1,y1 = x0+l,y0+t,x0+r,y0+b
    else:
        # Skip a suspected frame when its complete boundary is ambiguous.
        for lines in (art, art.transpose(1, 0, 2)):
            edges = (abs(np.diff(lines, axis=0)).max(axis=2) > 25).mean(axis=1)
            band = max(3, len(lines) // 9)
            if edges[2:band].max(initial=0) > .82 and edges[-band:-2].max(initial=0) > .82:
                return None
    left, right = round(x0 * image.width / sw), round(x1 * image.width / sw)
    top, bottom = round(y0 * image.height / sh), round(y1 * image.height / sh)
    if right - left < 100 or bottom - top < 100:
        return None
    ratio = (right - left) / (bottom - top)
    if abs(min(ratio, 1 / ratio) / expected - 1) > .055 or abs(ratio - 1) < .015:
        return None
    return image.crop((left, top, right, bottom))


def candidates(lib, excluded):
    paintings = []
    for sku, product in sorted(lib.available.items()):
        categories = product.get('categories') or []
        size = dimensions(product.get('size'))[:2]
        if (sku in excluded or product['availableForSale'] < 2 or product.get('kind') != 'single'
                or re.fullmatch(r'ABN-.*[PMРМ]', sku, re.I) or shape_of(product) != 'rect'
                or any(c.endswith('/kruhla-kolektsiia') for c in categories)
                or len(size) != 2 or not min(size) or size[0] == size[1]
                or not any(c.split('/')[0] == PAINTING_CATEGORY for c in categories)):
            continue
        try:
            details = painting_details(product)
            canvas = canvas_photo(lib.art(sku), size)
        except (OSError, ValueError, ProductDataError) as error:
            print(f'Асортимент, фото {sku}: {type(error).__name__}')
            continue
        if canvas is not None:
            themes = tuple(dict.fromkeys(c.split('/')[-1] for c in categories if c.split('/')[-1] in THEMES))
            paintings.append(Painting(product, details, canvas, palette.features(canvas), themes))
    return paintings


def segments(length, count):
    usable = length - GAP * (count - 1)
    edges = [round(i * usable / count) for i in range(count + 1)]
    return [(edges[i] + i * GAP, edges[i + 1] + i * GAP) for i in range(count)]


def grid(width, height, columns, rows, x=0, y=0):
    return [(a+x, c+y, b+x, d+y)
            for c, d in segments(height, rows) for a, b in segments(width, columns)]


@lru_cache(maxsize=None)
def geometries(layout):
    if layout in (9, 6, 4):
        columns, rows = {9:(3, 3), 6:(2, 3), 4:(2, 2)}[layout]
        shapes = [grid(WIDTH, HEIGHT, columns, rows)]
    elif layout == 8:
        shapes = []
        for center in range(405, 471, 3):
            left = (WIDTH - 2*GAP - center) // 2
            x = left + GAP + center + GAP
            shapes.append(grid(left, HEIGHT, 1, 3) + grid(center, HEIGHT, 1, 2, left + GAP)
                          + grid(WIDTH - x, HEIGHT, 1, 3, x))
    else:
        shapes = []
        for width in range(680, 761, 10):
            for height in range(490, 621, 10):
                if width >= HEIGHT - height - GAP:
                    continue
                x = width + GAP
                shapes.append([(0, 0, width, height), (0, height + GAP, width, HEIGHT)]
                              + grid(WIDTH - x, HEIGHT, 1, 3, x))
    boxes = tuple(tuple(sorted(shape, key=lambda b: (b[1], b[0]))) for shape in shapes)
    return boxes


def ordered_assignment(cost):
    """Choose an increasing subsequence in brightness order at minimum cost."""
    rows, count = cost.shape
    best = cost[0].copy()
    parents = []
    for row in range(1, rows):
        prefix = np.minimum.accumulate(best)
        parent = np.maximum.accumulate(np.where(best == prefix, np.arange(count), -1))
        parents.append(parent)
        best = np.r_[np.inf, cost[row, 1:] + prefix[:-1]]
    end = int(best.argmin())
    if not np.isfinite(best[end]):
        return None
    chosen = [end]
    for parent in reversed(parents):
        end = int(parent[end-1])
        chosen.append(end)
    return chosen[::-1]


class Selection:
    def __init__(self, items):
        self.items = sorted(items, key=lambda p: (-p.colour['light'], p.sku))
        self.ratios = np.array([p.canvas.width / p.canvas.height for p in self.items])
        self.distances = np.zeros((len(items), len(items)))
        for i, j in combinations(range(len(items)), 2):
            self.distances[i,j] = self.distances[j,i] = palette.distance(
                self.items[i].colour, self.items[j].colour)
        self.fits = {}
        for layout in LAYOUTS:
            for boxes in geometries(layout):
                target = np.array([(r-x)/(b-y) for x,y,r,b in boxes])[:,None]
                ratios = self.ratios[None,:]
                crop = (1-np.minimum(target/ratios, ratios/target))/2
                self.fits[boxes] = np.where(((target>1)==(ratios>1)) & (crop<=.10), crop, np.inf)

    def best(self, indices, layout, theme, uniform_only=False):
        if len(indices) < layout:
            return None
        by_pair = defaultdict(list)
        for i in sorted(indices):
            by_pair[self.items[i].pair].append(i)
        tiers = [list(by_pair.values())]
        if not uniform_only:
            tiers.append([sorted(a+b) for a,b in combinations(by_pair.values(), 2)])
        for groups in tiers:
            best = None
            seen = {}
            for group in groups:
                if len(group) < layout:
                    continue
                d = self.distances[np.ix_(group, group)]
                for boxes in geometries(layout):
                    crops = self.fits[boxes][:,group]
                    fit = np.isfinite(crops)
                    if not fit.any(axis=1).all() or fit.any(axis=0).sum() < layout:
                        continue
                    # Several nearby geometries accept the same paintings.
                    key = (tuple(group), fit.tobytes())
                    lower = float(crops.min(axis=1).mean())
                    if key in seen and seen[key] <= lower:
                        continue
                    seen[key] = lower
                    for costs in d:
                        result = ordered_assignment(crops*.75 + costs)
                        if result is None:
                            break
                        palette_cost = d[np.ix_(result, result)].sum() / (layout*(layout-1))
                        score = float(palette_cost + crops[np.arange(layout),result].mean()*.60)
                        if best is None or score < best.score:
                            best = Collage(layout, boxes, tuple(self.items[group[j]] for j in result), theme, score)
            if best is not None:
                return best
        return None

    def build(self, excluded, cover_colours, cover=None):
        left = {i for i,p in enumerate(self.items) if p.sku not in excluded}
        counts = Counter(theme for i in left for theme in self.items[i].themes)
        pools = defaultdict(set)
        for i in sorted(left):
            themes = self.items[i].themes
            if themes:
                pools[max(themes, key=counts.get)].add(i)
        collages = [cover] if cover else []
        used_layout = Counter()
        if cover:
            covered = {p.sku for p in cover.paintings}
            left = {i for i in left if self.items[i].sku not in covered}
            used_layout[cover.layout] += 1
        for thematic in (True, False):
            while len(collages) < LIMIT:
                options = []
                for theme, pool in pools.items() if thematic else [(None,left)]:
                    for layout in LAYOUTS:
                        candidate = self.best(left & pool, layout, theme)
                        if candidate:
                            options.append(candidate)
                            break
                if not options:
                    break
                choice = min(options, key=lambda c: (used_layout[c.layout], -c.layout, c.score))
                collages.append(choice)
                used_layout[choice.layout] += 1
                taken = {p.sku for p in choice.paintings}
                left.difference_update(i for i in left.copy() if self.items[i].sku in taken)
        if len(collages) < MINIMUM:
            raise TooFewCollages(f'зібрано {len(collages)} колажів, потрібно щонайменше {MINIMUM}')
        def cover_score(collage):
            if not cover_colours:
                return collage.score
            return np.mean([palette.group_distance(cover_colours, p.colour) for p in collage.paintings])

        uniform = [c for c in collages if c.uniform]
        if not uniform:
            indices = {i for i,p in enumerate(self.items) if p.sku not in excluded}
            options = [self.best(indices, layout, None, uniform_only=True) for layout in LAYOUTS]
            choices = [c for c in options if c]
            if not choices:
                raise Unavailable('немає колажу з одним розміром і однією ціною для обкладинки')
            return self.build(excluded, cover_colours, cover=min(choices, key=cover_score))
        first = cover or min(uniform, key=cover_score)
        result = [first]
        for thematic in (True, False):
            remaining = [c for c in collages if c is not first and bool(c.theme) == thematic]
            while remaining:
                index = next((i for i,c in enumerate(remaining) if c.layout != result[-1].layout), 0)
                result.append(remaining.pop(index))
        return result


def build(lib, excluded, previous, cover_colours):
    selection = Selection(candidates(lib, excluded))
    try:
        return selection.build(set(previous), cover_colours)
    except TooFewCollages:
        if not previous:
            raise
        return selection.build(set(), cover_colours)


def render(collages, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    files = []
    for slide, collage in enumerate(collages, 1):
        image = Image.new('RGB', (WIDTH, HEIGHT), 'white')
        for box, painting in zip(collage.boxes, collage.paintings):
            x, y, r, b = box
            image.paste(ImageOps.fit(painting.canvas, (r-x, b-y), Image.Resampling.LANCZOS), (x, y))
        if slide > 1:
            draw = ImageDraw.Draw(image)
            diameter = 49 if collage.layout in (8, 9) else 65
            font = ImageFont.load_default(size=round(diameter*.60))
            for number, (_, y, r, _) in enumerate(collage.boxes, 1):
                x, y = r - 12 - diameter, y + 12
                draw.ellipse((x, y, x+diameter-1, y+diameter-1), fill='white')
                value = str(number)
                a, b, c, d = draw.textbbox((0,0), value, font=font, stroke_width=1)
                draw.text((x+(diameter-c+a)/2-a, y+(diameter-d+b)/2-b), value,
                          font=font, fill='black', stroke_width=1)
        path = directory / f'assortment_{slide:02d}.jpg'
        image.save(path, quality=95, subsampling=0)
        files.append(str(path))
    return files
