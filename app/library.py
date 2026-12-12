"""Fresh site products, local media and image templates."""
import os
from io import BytesIO
import re
import ssl
import urllib.request
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit

from PIL import Image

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
    size = product.get('size') or ''
    dims = dimensions(size)
    if not dims:
        return None
    if size.lower().startswith('d') or any(
        c.endswith('/kruhli-kartyny') for c in product.get('categories') or []
    ):
        return 'round'
    return 'rect' if len(dims) >= 2 else None


def first_image(product):
    images = (product.get('gallery') or {}).get('images') or []
    return images[0] if images else None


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


def display_size(product):
    values = dimensions(product.get('size'))
    shape = shape_of(product)
    if shape == 'round':
        return f'd{values[0]} см'
    if shape == 'rect':
        return f'{values[0]}х{values[1]} см'
    raise ProductDataError(product['articul'], ['розмір'])


def painting_details(product):
    name = (product.get('name') or {}).get('ua')
    price = price_of(product)
    size = product.get('size')
    missing = [label for label, good in (
        ('назва', bool(name)), ('розмір', bool(dimensions(size))),
        ('ціна', type(price) in (int, float)), ('наявність', available(product)),
    ) if not good]
    if missing:
        raise ProductDataError(product['articul'], missing)
    return {'name': name, 'size': display_size(product), 'price': price}


class Library:
    def __init__(self, catalog, reel_posts=None):
        self.products = {p['articul']: p for p in catalog if p.get('articul')}
        self.available = {sku: p for sku, p in self.products.items() if available(p)}
        self.photos = self._media('photos', ('.jpg', '.jpeg', '.png'))
        self.channel_reels = {post.id: post for post in reel_posts or [] if post.sku in self.available}
        self.reels = (self._media('reels', ('.mp4', '.mov')) if reel_posts is None
                      else self.channel_reels)
        self.templates = read_json(MEDIA_ROOT / 'templates' / 'templates.json', {})
        self.sources = read_json(CACHE / 'art_sources.json', {})
        self.feat = read_json(CACHE / 'features.json', {})
        feature_sources = self.feat.pop('_site_sources', {})
        self.image_errors = set()

        owned = {sku for sku, p in self.available.items() if ARTICUL.fullmatch(sku)
                 and p.get('kind') == 'single' and any(
                     c == PAINTING_CATEGORY or c.startswith(PAINTING_CATEGORY + '/')
                     for c in p.get('categories') or [])}
        needed = owned | {sku_of(asset) for asset in self.photos} | {self.reel_sku(asset) for asset in self.reels}
        for sku in sorted(needed):
            try:
                url = first_image(self.available[sku])
                if feature_sources.get(sku) != url or sku not in self.feat:
                    self.feat[sku] = palette.features(self.art(sku))
                    feature_sources[sku] = url
            except (OSError, ValueError, ProductDataError) as error:
                self.image_errors.add(sku)
                self.feat.pop(sku, None)
                feature_sources.pop(sku, None)
                print(f'Фото сайту {sku}: {error}')
        write_json(CACHE / 'features.json', dict(self.feat, _site_sources=feature_sources))
        self.paintings = {
            sku: {'product': self.available[sku], 'shape': shape_of(self.available[sku]),
                  'metallic': 'metallic' in (self.available[sku].get('label') or {}),
                  'new': 'new' in (self.available[sku].get('label') or {})}
            for sku in sorted(owned)
            if sku not in self.image_errors and shape_of(self.available[sku])
        }
        self.sets = self._sets()

    def reel_sku(self, asset):
        channel = self.channel_reels.get(asset)
        return channel.sku if channel else sku_of(asset)

    def _media(self, folder, extensions):
        files = sorted((MEDIA_ROOT / folder).iterdir())
        return {media_id(file.stem): str(file) for file in files
                if file.suffix.lower() in extensions and sku_of(media_id(file.stem)) in self.available}

    def _sets(self):
        result = []
        for product in self.available.values():
            if product.get('kind') != 'kit' or not any(
                category == SET_CATEGORY or category.startswith(SET_CATEGORY + '/')
                for category in product.get('categories') or []
            ):
                continue
            parts = product.get('kitProducts') or []
            items = [(part.get('product') or {}).get('articul') for part in parts]
            price = price_of(product)
            name = (product.get('name') or {}).get('ua')
            if not name or type(price) not in (int, float):
                continue
            if not parts:
                if first_image(product):
                    result.append({'sku': product['articul'], 'name': name, 'price': price,
                                   'items': [], 'shape': None})
                continue
            if len(items) not in (2, 3) or not all(sku in self.paintings for sku in items):
                continue
            shapes = {self.paintings[sku]['shape'] for sku in items}
            if len(shapes) == 1:
                result.append({'sku': product['articul'], 'name': name, 'price': price,
                               'items': items, 'shape': shapes.pop()})
        return result

    def art(self, sku):
        url = first_image(self.available[sku])
        if not url:
            raise ProductDataError(sku, ['перше фото'])
        path = CACHE / 'art' / (sku + '.jpg')
        if self.sources.get(sku) != url or not path.is_file():
            with open_product_photo(url) as response:
                data = response.read()
            with Image.open(BytesIO(data)) as source:
                image = source.convert('RGB')
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix('.tmp')
            image.save(temporary, format='JPEG', quality=96)
            temporary.replace(path)
            self.sources[sku] = url
            write_json(CACHE / 'art_sources.json', self.sources)
            return image
        with Image.open(path) as source:
            return source.convert('RGB')
