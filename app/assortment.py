"""Build the assortment carousel from the current site catalogue."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from itertools import combinations
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

import palette
from library import OWN, ROOT, ProductDataError, maker, painting_image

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
LAYOUTS = (9, 8, 6, 5, 4)
MIN_COLLAGES, MAX_COLLAGES = 3, 10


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
    style: tuple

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
    theme: str
    score: float
    stock_floor: int = 2

    @property
    def uniform(self):
        return len({p.pair for p in self.paintings}) == 1


@lru_cache
def style_profiles():
    path = ROOT / 'library' / 'templates' / 'collage_styles.json'
    return json.loads(path.read_text(encoding='utf8'))


def collage_style(product):
    review = style_profiles().get(product.get('articul'))
    photo = painting_image(product)
    if not review or not photo or hashlib.sha256(photo.encode()).hexdigest() != review['photo']:
        return None
    # Lettering and pictorial style must both match within a collage.
    return review['style'], review['lettering']


def candidates(lib, excluded, stock_floor=2):
    paintings, picked = [], set()
    for sku, entry in lib.card_paintings.items():
        product = entry['product']
        if (lib.identity(sku) in excluded | picked or product['availableForSale'] < stock_floor or entry['premium']
                or entry['orientation'] not in ('vertical', 'horizontal')):
            continue
        style = collage_style(product)
        if style is None:
            continue
        try:
            details = lib.details(sku)
            canvas = lib.canvas(sku)
        except (OSError, ValueError, ProductDataError):
            continue
        themes = tuple(c for c in product.get('categories') or ()
                       if c in lib.leaf_categories)
        if themes:
            paintings.append(Painting(product, details, canvas, lib.feat[sku], themes, style))
            picked.add(lib.identity(sku))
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
        self.owned = np.array([maker(p.sku)==OWN for p in self.items], dtype=bool)
        self.ratios = np.array([p.canvas.width / p.canvas.height for p in self.items])
        self.gamma = np.zeros((len(items), len(items)))
        for i, j in combinations(range(len(items)), 2):
            a,b = self.items[i].colour, self.items[j].colour
            self.gamma[i,j] = self.gamma[j,i] = palette.row_distance(a,b)
        self.fits = {}
        for layout in LAYOUTS:
            for boxes in geometries(layout):
                target = np.array([(r-x)/(b-y) for x,y,r,b in boxes])[:,None]
                ratios = self.ratios[None,:]
                crop = (1-np.minimum(target/ratios, ratios/target))/2
                self.fits[boxes] = np.where(((target>1)==(ratios>1)) & (crop<=.10), crop, np.inf)

    def best(self, indices, layout, theme, uniform_only=False):
        if len(indices) < layout or len({self.owned[i] for i in indices}) < 2:
            return None
        by_pair = defaultdict(list)
        for i in sorted(indices):
            by_pair[self.items[i].pair].append(i)
        groups = by_pair.values() if uniform_only else [sorted(indices)]
        best, best_rank = None, None
        for group in groups:
            if len(group) < layout:
                continue
            ownership = self.owned[group]
            if ownership.all() or not ownership.any():
                continue
            gamma = self.gamma[np.ix_(group, group)]
            seen = {}
            for boxes in geometries(layout):
                crops = self.fits[boxes][:,group]
                fit = np.isfinite(crops)
                if not fit.any(axis=1).all() or fit.any(axis=0).sum() < layout:
                    continue
                key = fit.tobytes()
                lower = float(crops.min(axis=1).mean())
                if key in seen and seen[key] <= lower:
                    continue
                seen[key] = lower
                for colours in gamma:
                    adjusted = crops*.2 + colours
                    result = ordered_assignment(adjusted)
                    if result is None:
                        continue
                    if len(set(ownership[result])) < 2:
                        alternative = []
                        possible = np.flatnonzero((ownership != ownership[result[0]]) & fit.any(axis=0))
                        for peg in possible:
                            trial = adjusted.copy()
                            # Force this design into any fitting slot, without clipping colours.
                            trial[:,peg] -= layout*(1+float(adjusted[fit].max()))
                            chosen = ordered_assignment(trial)
                            if chosen is not None and peg in chosen and len(set(ownership[chosen])) == 2:
                                alternative.append(chosen)
                        if not alternative:
                            continue
                        result = min(alternative, key=lambda values: adjusted[np.arange(layout),values].sum())
                    pairwise = gamma[np.ix_(result,result)]
                    score = float(pairwise.max() + pairwise.sum()/(layout*(layout-1)))
                    rank = (score, crops[np.arange(layout),result].mean(), sum(ownership[result]))
                    if best is None or rank < best_rank:
                        paintings = tuple(self.items[group[j]] for j in result)
                        best, best_rank = Collage(layout, boxes, paintings, theme, score), rank
        return best

    def build(self, cover_colours):
        pools = defaultdict(lambda: defaultdict(set))
        for i, painting in enumerate(self.items):
            for theme in painting.themes:
                pools[theme][painting.style].add(i)

        @lru_cache(maxsize=2048)
        def best_slide(theme, excluded, uniform=False):
            options = []
            for pool in pools[theme].values():
                for layout in reversed(LAYOUTS):
                    candidate = self.best(pool - excluded, layout, theme, uniform)
                    if candidate:
                        options.append(candidate)
                        break
            return min(options, key=lambda slide: slide.score, default=None)

        def cover_score(collage):
            if not cover_colours:
                return collage.score
            mixed = palette.mix([p.colour for p in collage.paintings])
            return min(palette.distance(anchor, mixed) for anchor in cover_colours)

        positions = {p.sku: i for i, p in enumerate(self.items)}
        empty = frozenset()
        themes = [theme for theme in pools if best_slide(theme, empty)]
        covers = [slide for theme in themes if (slide := best_slide(theme, empty, True))]
        if not covers:
            raise Unavailable('немає обкладинки однієї кінцевої підкатегорії й стилю з однаковим розміром та ціною')

        best = []
        for cover in sorted(covers, key=cover_score):
            pending = [{}]
            seen = set()
            while pending:
                excluded = pending.pop()
                key = frozenset(excluded.items())
                if key in seen:
                    continue
                seen.add(key)
                first = best_slide(cover.theme, excluded.get(cover.theme, empty), True)
                if first is None:
                    continue
                body = [slide for theme in themes if theme != cover.theme and
                        (slide := best_slide(theme, excluded.get(theme, empty)))]
                if min(1 + len(body), MAX_COLLAGES) <= len(best):
                    continue
                slides = [first, *sorted(body, key=lambda slide: (slide.score, slide.theme))]

                owners, draft, conflict = {}, [], None
                for slide in slides:
                    subjects = [positions[p.sku] for p in slide.paintings]
                    overlap = next((i for i in subjects if i in owners), None)
                    if overlap is None:
                        draft.append(slide)
                        owners.update((i, slide.theme) for i in subjects)
                        if len(draft) == MAX_COLLAGES:
                            return draft
                    elif conflict is None:
                        conflict = (overlap, owners[overlap], slide.theme)
                if len(draft) > len(best):
                    best = draft
                if conflict and min(1 + len(body), MAX_COLLAGES) > len(best):
                    sku, left, right = conflict
                    # Any valid solution must omit the shared painting from one of these themes.
                    for theme in (left, right):
                        pending.append({**excluded, theme: excluded.get(theme, empty) | {sku}})

        if len(best) < MIN_COLLAGES:
            raise TooFewCollages(f'зібрано {len(best)} із {MIN_COLLAGES} потрібних колажів із різних кінцевих підкатегорій без повторів')
        return best


def build(lib, excluded, previous, cover_colours, *, floors=(2, 1)):
    unavailable = excluded | {lib.identity(sku) for sku in previous}
    best = []
    for stock_floor in floors:
        selection = Selection(candidates(lib, unavailable, stock_floor))
        try:
            collages = selection.build(cover_colours)
        except Unavailable:
            if stock_floor == floors[-1] and not best:
                raise
        else:
            if len(collages) > len(best):
                for collage in collages:
                    collage.stock_floor = stock_floor
                best = collages
            if len(best) == MAX_COLLAGES:
                break
    return best


def cover_image(collage):
    image = Image.new('RGB', (WIDTH, HEIGHT), 'white')
    for box, painting in zip(collage.boxes, collage.paintings):
        x, y, r, b = box
        image.paste(ImageOps.fit(painting.canvas, (r-x, b-y), Image.Resampling.LANCZOS), (x, y))
    return image


def render(collages, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    files = []
    for slide, collage in enumerate(collages, 1):
        image = cover_image(collage)
        if slide > 1 or not collage.uniform:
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
