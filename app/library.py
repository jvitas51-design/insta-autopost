"""Fresh site products, local media and image templates."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from io import BytesIO
import re
import ssl
import subprocess
import urllib.request
from pathlib import Path
from urllib.error import URLError
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageOps

from cover import cover_frame
from artwork_titles import cardboard_coloring
import artwork
import palette
from posting_state import read_json, write_json


ROOT = Path(__file__).resolve().parent.parent
MEDIA_ROOT = Path(os.environ.get('AUTOPOST_LIBRARY_DIR', ROOT / 'library'))


def P(*parts):
    if parts and parts[0] == 'library':
        return str(MEDIA_ROOT.joinpath(*parts[1:]))
    return str(ROOT.joinpath(*parts))

CACHE = Path(os.environ.get('AUTOPOST_CACHE_DIR', P('cache')))
H = {'User-Agent': 'Mozilla/5.0 (compatible; autopost-bot)'}
ARTICUL = re.compile(r'^ABN-\d{3}[KB]$|^ABN-\d{4}$')
VARIANT = re.compile(r'(?:[_ -]+V(\d+)|\s*\(V(\d+)\))$', re.IGNORECASE)
PAINTING_CATEGORY = 'kartyny-za-nomeramy'
SET_CATEGORY = 'nabory-kartyn'

PREMIUM_ARTICUL = re.compile(r'^ABN-(\d{3}[KB]|\d{4})P$')
SMALL_ARTICUL = re.compile(r'^ABN-(\d{3}[KB]|\d{4})[MМ]$')
AUTHOR = '@k_hryhorieva'


def category_path(value):
    path = unquote(urlsplit(value).path).strip('/').lower()
    return re.sub(r'-+', '-', path)


def in_category(product, category):
    root = category_path(category)
    return any(path == root or path.startswith(root + '/')
               for path in map(category_path, product.get('categories') or ()))


BLACK_CATEGORY = PAINTING_CATEGORY + '/kartyny-na-chornomu-polotni'
NEON_CATEGORY = PAINTING_CATEGORY + '/kartyny-z-neonovymy-farbamy'
METALLIC_CATEGORY = PAINTING_CATEGORY + '/kartyny-v--zoloti-z-farbamy-metalik'
ROUND_CATEGORY = PAINTING_CATEGORY + '/kruhli-kartyny'
MOSAIC_CATEGORY = PAINTING_CATEGORY + '/kartyny-za-nomeramy-almazamy'
BRUSHME = ('BS', 'KBS', 'BSB', 'RC', 'RBS', 'RCB', 'SBS', 'PBS', 'RBSB', 'SQ')
OWN = 'Art by Numbers'
IDEYKA = 'Ідейка'
OTHER = 'Інший виробник'


def artwork_exclusion(product):
    if in_category(product, MOSAIC_CATEGORY):
        return 'Алмазна мозаїка'
    if cardboard_coloring(product):
        return 'Розмальовка на картоні'
    return None


def maker(sku):
    sku = sku.strip().upper()
    if sku.startswith('ABN-'):
        return OWN
    if sku.translate(str.maketrans('КНО', 'KHO')).startswith('KHO'):
        return IDEYKA
    if sku.startswith(BRUSHME):
        return 'Brushme'
    return OTHER



def round_sources(product):
    sources = []
    if in_category(product, ROUND_CATEGORY):
        sources.append('категорія')
    if (product.get('size') or '').strip().lower().startswith('d'):
        sources.append('d у розмірі')
    return sources


def badge_sources(product):
    badges = {}
    for name, category in (('Black Canvas', BLACK_CATEGORY), ('Neon', NEON_CATEGORY),
                           ('Metallic', METALLIC_CATEGORY)):
        sources = []
        if name == 'Metallic' and 'metallic' in (product.get('label') or ()):
            sources.append('мітка')
        if in_category(product, category):
            sources.append('категорія')
        sku = (product.get('articul') or '').upper()
        if name == 'Black Canvas' and (re.fullmatch(r'ABN-\d+B(?:P|M)?', sku)
                                       or sku.startswith(('BSB', 'RBSB'))):
            sources.append('артикул')
        badges[name] = sources
    return badges


def art_style(product):
    """Use catalogue cues; ambiguous styles do not form groups."""
    name = (product.get('name') or {}).get('ua', '').lower()
    tags = ' '.join(product.get('categories') or ())
    if any(word in name for word in ('скрудж','мульт','стікер','сонік','пікачу','стіч','міньйон','сімпсон')):
        return 'мультяшна'
    if 'abstraktsiia' in tags or any(word in name for word in ('абстрак','мандала','орнамент')):
        return 'абстрактна'
    if any(term in tags for term in ('pryroda-ta-peizazhi','natiurmorty','dyki-tvaryny','domashni-uliublentsi','kvity')):
        if 'kartyny-dlia-ditei' not in tags:
            return 'реалістична'
    return None


def is_author(product):
    return AUTHOR in ((product.get('name') or {}).get('ua') or '').lower()


def clean_name(name):
    without_author = re.sub(r'\s*' + re.escape(AUTHOR) + r'\s*', ' ', name, flags=re.I)
    return re.sub(r' +([»”")])', r'\1', without_author).strip()


def base_sku(sku):
    return sku[:-1] if sku and PREMIUM_ARTICUL.fullmatch(sku) else sku



def media_id(stem):
    match = VARIANT.search(stem)
    suffix = f'_v{next(x for x in match.groups() if x)}' if match else ''
    base = stem[:match.start()] if match else stem
    base = base.strip().upper().replace('К', 'K').replace('В', 'B')
    return (base if base.startswith('ABN-') else 'ABN-' + base) + suffix


def sku_of(item_id):
    return item_id.split('_v')[0]


def available(product):
    stock = product.get('availableForSale')
    return type(stock) in (int, float) and stock > 0


def price_of(product):
    sale = product.get('discountPrice')
    return sale if sale is not None else product.get('price')


def dimensions(size):
    if not isinstance(size, str):
        return ()
    return tuple(int(n) for n in re.findall(r'\d+', size))


def shape_of(product):
    dims = dimensions(product.get('size'))
    if dims and round_sources(product):
        return 'round'
    return 'rect' if len(dims) >= 2 else None


def gallery_image(product, index=0):
    images = (product.get('gallery') or {}).get('images') or []
    return images[index] if len(images) > index else None


def first_image(product):
    return gallery_image(product)


def painting_image(product):
    return gallery_image(product, int(bool(PREMIUM_ARTICUL.fullmatch(product['articul']))))


def open_product_photo(url):
    request = urllib.request.Request(url, headers=H)
    try:
        return urllib.request.urlopen(request, timeout=30)
    except URLError as error:
        source = urlsplit(url)
        if (source.scheme != 'https' or source.hostname != 'img.brushme.com.ua'
                or not isinstance(error.reason, ssl.SSLCertVerificationError)):
            raise
    # Use the same alternate trust root as the catalogue bot for this image host.
    root = Path(__file__).with_name('isrg-root-x2.pem')
    context = ssl.create_default_context(cafile=str(root))
    return urllib.request.urlopen(request, timeout=30, context=context)


class ProductDataError(RuntimeError):
    def __init__(self, sku, missing):
        self.report_detail = f'{sku}: бракує даних сайту ({", ".join(missing)})'
        super().__init__(self.report_detail)


def display_size(product, shape=None):
    values = dimensions(product.get('size'))
    shape = shape or shape_of(product)
    if shape == 'round':
        return f'd{values[0]} см'
    if shape == 'rect':
        return f'{values[0]}х{values[1]} см'
    raise ProductDataError(product['articul'], ['розмір'])


def painting_details(product, shape=None):
    name = (product.get('name') or {}).get('ua')
    price = price_of(product)
    size = product.get('size')
    missing = [label for label, good in (
        ('назва', bool(name)), ('розмір', bool(dimensions(size))),
        ('ціна', type(price) in (int, float)), ('наявність', available(product)),
    ) if not good]
    if missing:
        raise ProductDataError(product['articul'], missing)
    return {'name': clean_name(name), 'size': display_size(product, shape), 'price': price}


class Library:
    def __init__(self, catalog, reel_posts=None, *, screened_rooms=None):
        self.products = {p['articul']: p for p in catalog if p.get('articul')}
        paths = {category for product in self.products.values() for category in product.get('categories') or ()}
        branches = {'/'.join(parts[:depth]) for category in paths
                    for parts in [category.split('/')] for depth in range(1,len(parts))}
        self.leaf_categories = {category for category in paths - branches
                                if category.startswith(PAINTING_CATEGORY + '/')}
        self.available = {sku: p for sku, p in self.products.items() if available(p)}
        self.photos = self._media('photos', ('.jpg', '.jpeg', '.png'), allow_premium=True)
        self.channel_reels = {post.id: post for post in reel_posts or [] if post.sku in self.available}
        self.reels = (self._media('reels', ('.mp4', '.mov')) if reel_posts is None
                      else self.channel_reels)
        self.templates = read_json(MEDIA_ROOT / 'templates' / 'templates.json', {})
        self.templates.setdefault('interiors', {}).update(
            read_json(ROOT / 'library/templates/empty_interiors.json', {}))
        disabled = read_json(ROOT / 'library/templates/interior_duplicates.json', {})
        for name in disabled:
            if name in self.templates['interiors']:
                self.templates['interiors'][name].setdefault('reason', disabled[name] if isinstance(disabled, dict) else 'Вимкнено під час перевірки інтер’єрів')
                self.templates['interiors'][name]['disabled'] = True
        if screened_rooms is None:
            from interiors import screen_templates
            screen_templates(self.templates['interiors'])
        else:
            for template in self.templates['interiors'].values():
                if template['file'] in screened_rooms:
                    template.update(disabled=True, reason=screened_rooms[template['file']])
        self.source_lock = Lock()
        self.sources = read_json(CACHE / 'art_sources.json', {})
        self.feat = read_json(CACHE / 'features.json', {})
        self.feature_sources = self.feat.pop('_site_sources', {})
        self.media_colours = {}
        self.interior_options = {}
        self.legacy_kit_artwork = read_json(ROOT / 'library/history_kit_artwork.json', {})
        self.profiles = read_json(CACHE / 'canvas_profiles.json', {})
        self.audit = {}
        self.excluded_kits = {}
        candidates = {sku for sku, product in self.available.items()
                      if product.get('kind') == 'single' and in_category(product, PAINTING_CATEGORY)
                      and not SMALL_ARTICUL.fullmatch(sku)}
        related = {base_sku(sku) for sku in candidates if base_sku(sku) in self.products}
        excluded = {sku: artwork_exclusion(self.products[sku]) for sku in related | candidates}
        measurable = sorted(sku for sku, reason in excluded.items() if reason is None)
        with ThreadPoolExecutor(max_workers=8) as workers:
            measurements = dict(zip(measurable, workers.map(self.measure, measurable)))
        write_json(CACHE / 'canvas_profiles.json', self.profiles)
        for sku in sorted(related | candidates):
            product = self.products[sku]
            direct_round = round_sources(product)
            profile = measurements.get(sku)
            reasons = [*direct_round]
            if profile and profile['circle']:
                reasons.append('коло на фото')
            self.audit[sku] = {'product': product, 'direct_round': direct_round,
                               'round_sources': reasons, 'profile': profile,
                               'badges': badge_sources(product), 'candidate': sku in candidates}
        self.card_paintings = {}
        for sku, entry in self.audit.items():
            product = entry['product']
            classic = self.audit.get(base_sku(sku), {})
            premium = base_sku(sku) != sku
            if premium and classic.get('round_sources'):
                entry['round_sources'].append('класична версія')
            if premium and badge_sources(self.products.get(base_sku(sku), {}))['Metallic']:
                entry['badges']['Metallic'].append('класична версія')
            values = dimensions(product.get('size'))
            profile = entry['profile']
            shape = 'round' if entry['round_sources'] else 'rect'
            actual = artwork.proportions(profile) if profile else None
            owner = maker(sku)
            error = None
            excluded_reason = excluded.get(sku) or (artwork_exclusion(classic.get('product', {})) if premium else None)
            if excluded_reason:
                error = f'{excluded_reason}, виключено з усіх постів'
            elif not values or not values[0] or (shape == 'rect' and (len(values) < 2 or not values[1])):
                error = 'Немає придатного розміру на сайті'
            elif actual is None:
                error = 'Немає придатного фото з галереї'
            else:
                expected = 1 if shape == 'round' else min(values[:2]) / max(values[:2])
                deviation = abs(min(actual) / max(actual) / expected - 1)
                if deviation > .05:
                    error = f'Пропорції відрізняються від розміру на {deviation:.1%}'
            entry.update(shape=shape, actual=actual, error=error,
                         orientation=('round' if shape == 'round' else 'square' if actual and
                                      abs(actual[0] / actual[1] - 1) <= .025 else
                                      'horizontal' if actual and actual[0] > actual[1] else 'vertical'),
                         premium=premium, owned=owner == OWN, maker=owner, author=is_author(product),
                         card_error=('Немає чорної основи для Ідейки'
                                     if owner == IDEYKA and entry['badges']['Black Canvas'] else None),
                         new='new' in (product.get('label') or {}))
            if not error and entry['candidate']:
                try:
                    painting_details(product, shape)
                except ProductDataError as issue:
                    entry['error'] = issue.report_detail
                else:
                    self.card_paintings[sku] = entry
        self.paintings = {sku: entry for sku, entry in self.card_paintings.items() if not entry['premium']}
        self.load_features(self.card_paintings)
        keys = {sku: entry['profile']['image_key'] for sku, entry in self.card_paintings.items()}
        self.identities = artwork.same_images(keys, base_sku)
        self.sets = self._sets()

    def identity(self, sku):
        return self.identities.get(sku, base_sku(sku))

    def measure(self, sku):
        url = painting_image(self.products[sku])
        cached = self.profiles.get(sku)
        if cached and 'image_key' in cached and cached['url'] == url and self.sources.get(sku) == url and (CACHE / 'art' / (sku + '.jpg')).is_file():
            return cached
        try:
            image = self.art(sku)
            profile = dict(artwork.inspect(image), url=url)
            profile['image_key'] = artwork.image_key(image.crop(profile['crop']))
        except (OSError, ValueError, ProductDataError):
            return None
        self.profiles[sku] = profile
        return profile

    def canvas(self, sku):
        return self.art(sku).crop(self.audit[sku]['profile']['crop'])

    def details(self, sku):
        return painting_details(self.available[sku], self.audit[sku]['shape'])

    def load_features(self, skus):
        changed = False
        for sku in skus:
            entry = self.card_paintings.get(sku)
            if not entry:
                continue
            source = ['focus-v1', entry['profile']['url'], *entry['profile']['crop'], entry['shape']]
            if self.feature_sources.get(sku) != source or sku not in self.feat:
                self.feat[sku] = palette.features(self.canvas(sku))
                self.feature_sources[sku] = source
                changed = True
        if changed:
            write_json(CACHE / 'features.json', dict(self.feat, _site_sources=self.feature_sources))

    def photo_feature(self, asset):
        key = 'photo', asset
        if key not in self.media_colours:
            with Image.open(self.photos[asset]) as image:
                self.media_colours[key] = palette.grid_features(ImageOps.fit(ImageOps.exif_transpose(image), (400, 400)))
        return self.media_colours[key]

    def make_reel_cover(self, video, path, sku):
        try:
            reference = self.canvas(sku) if sku in self.paintings else None
        except (OSError, ValueError, ProductDataError):
            reference = None
        return cover_frame(str(video), str(path), reference=reference)

    def local_reel_cover(self, asset):
        source = Path(self.reels[asset])
        folder = CACHE / 'local_reel_covers_centered_v2'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f'{asset}-{source.stat().st_mtime_ns}.jpg'
        if not path.is_file():
            temporary = path.with_suffix('.tmp.jpg')
            self.make_reel_cover(source, temporary, self.reel_sku(asset))
            temporary.replace(path)
        return path

    def reel_feature(self, asset):
        key = 'reel', asset
        if key not in self.media_colours:
            if asset in self.channel_reels:
                return self.feat[self.reel_sku(asset)]
            try:
                with Image.open(self.local_reel_cover(asset)) as image:
                    self.media_colours[key] = palette.grid_features(image)
            except (OSError, ValueError, subprocess.CalledProcessError):
                return self.feat[self.reel_sku(asset)]
        return self.media_colours[key]

    def reel_sku(self, asset):
        channel = self.channel_reels.get(asset)
        return channel.sku if channel else sku_of(asset)

    def _media(self, folder, extensions, *, allow_premium=False):
        files = sorted((MEDIA_ROOT / folder).glob('*'))
        media = {}
        for file in files:
            if file.suffix.lower() not in extensions:
                continue
            asset = media_id(file.stem)
            sku = sku_of(asset)
            if sku in self.available or (allow_premium and sku + 'P' in self.available):
                media[asset] = str(file)
        return media

    def _sets(self):
        result = []
        for product in self.available.values():
            if product.get('kind') != 'kit' or not any(
                category == SET_CATEGORY or category.startswith(SET_CATEGORY + '/')
                for category in product.get('categories') or []
            ):
                continue
            parts = [part.get('product') or {} for part in product.get('kitProducts') or []]
            items = [part.get('articul') for part in parts]
            exclusion = artwork_exclusion(product) or next((
                reason for sku, part in zip(items, parts)
                if (reason := artwork_exclusion(part) or artwork_exclusion(self.products.get(sku, {})))
            ), None)
            if exclusion:
                self.excluded_kits[product['articul']] = f'Набір відхилено: {exclusion.lower()}'
                continue
            price = price_of(product)
            name = (product.get('name') or {}).get('ua')
            if not name or type(price) not in (int, float):
                continue
            if not parts:
                if first_image(product):
                    result.append({'sku': product['articul'], 'name': clean_name(name), 'price': price,
                                   'items': [], 'shape': None})
                continue
            if len(items) not in (2, 3) or not all(sku in self.paintings for sku in items):
                continue
            result.append({'sku': product['articul'], 'name': clean_name(name), 'price': price,
                           'items': items})
        return result

    def art(self, sku):
        product = self.products[sku]
        url = painting_image(product)
        if not url:
            which = 'друге фото' if PREMIUM_ARTICUL.fullmatch(sku) else 'перше фото'
            raise ProductDataError(sku, [which])
        path = CACHE / 'art' / (sku + '.jpg')
        if self.sources.get(sku) != url or not path.is_file():
            with open_product_photo(url) as response:
                data = response.read()
            with Image.open(BytesIO(data)) as source:
                image = ImageOps.exif_transpose(source).convert('RGB')
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix('.tmp')
            image.save(temporary, format='JPEG', quality=96)
            temporary.replace(path)
            with self.source_lock:
                self.sources[sku] = url
                write_json(CACHE / 'art_sources.json', self.sources)
            return image
        with Image.open(path) as source:
            return source.convert('RGB')
