"""Render one site painting on the supplied square card bases."""
from functools import lru_cache

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps
from scipy import ndimage

from compose import place_canvas
from headers import _font
from library import ROOT, IDEYKA, dimensions

SIZE = 1080
TEMPLATES = ROOT / 'library' / 'templates' / 'single_cards'
# Coordinates measured on the 285 px reference thumbnails.
ZONES = {
    'classic': {'round': (33, 13, 250, 230), 'vertical': (56, 13, 227, 225),
                'horizontal': (30, 35, 260, 220)},
    'premium': {'round': (33, 13, 250, 230), 'vertical': (58, 17, 226, 226),
                'horizontal': (33, 36, 252, 213)},
}
# Solid edges measured on the unscaled template references. Shadows are separate.
SCHEME_RECT = ((-2, 187.5), (63.5, 169.7), (94, 287), (-2, 287))
PREMIUM_BOX = ((-2, 178), (77.9, 158.2), (112, 273), (60, 287), (-2, 287))
BADGE_SIZE = (340, 67)


def scaled(values):
    return tuple(round(v * SIZE / 285) for v in values)


@lru_cache
def background(name):
    with Image.open(TEMPLATES / (name + '.jpg')) as source:
        return source.convert('RGB').resize((SIZE, SIZE), Image.Resampling.LANCZOS)


@lru_cache
def scheme_mask(name):
    mask = Image.new('L', (SIZE*4, SIZE*4))
    draw = ImageDraw.Draw(mask)
    scale = lambda pt: tuple(round(value*SIZE*4/285) for value in pt)
    if name.startswith('round'):
        # Ellipse includes the part of the existing sheet outside the canvas.
        inset = .52 if name == 'round-black' else 0.
        draw.ellipse((*scale((-94.7+inset, 140.1+inset)),
                      *scale((93.45-inset, 328.25-inset))), fill=255)
    else:
        outline = PREMIUM_BOX if name == 'premium' else SCHEME_RECT
        draw.polygon([scale(point) for point in outline], fill=255)
    return mask.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


@lru_cache
def solid_layer(name):
    base = np.array(background(name))
    mask = np.asarray(scheme_mask(name))
    core = ndimage.binary_erosion(mask >= 250, iterations=2)
    edge = (mask > 0) & ~core
    nearest = ndimage.distance_transform_edt(~core, return_distances=False, return_indices=True)
    base[edge] = base[nearest[0][edge], nearest[1][edge]]
    return Image.fromarray(base)


@lru_cache
def prop_clearance(name):
    source = np.asarray(background(name))
    solid = source.min(axis=2) < 242
    # The sheet and the premium box are the only overlapping foreground layers.
    solid[:, :scaled((114 if name == 'premium' else 98,))[0]] = False
    return np.asarray(Image.fromarray(solid.astype('uint8')*255).filter(ImageFilter.MaxFilter(23))) > 0


BADGE_TOP = scaled((5,))[0]
RIGHT_EDGE, TEXT_CENTER = scaled((277, 17))
BADGE_ORDER = ('Black Canvas', 'Neon', 'Metallic')
REFERENCE_SIZES = {'vertical': (40, 50), 'horizontal': (50, 40), 'round': (40, 40)}


def base_name(info, premium):
    shape = info['shape']
    if info['maker'] == IDEYKA:
        return f'{shape}-ideyka'
    if premium:
        return 'premium'
    return f"{shape}-{'black' if info['badges']['Black Canvas'] else 'white'}"


def positions(labels):
    return [(label, (0, BADGE_TOP + i*BADGE_SIZE[1])) for i, label in enumerate(labels)]


def centered_box(center, width, height):
    cx, cy = center
    left, top = round(cx-width/2), round(cy-height/2)
    return left, top, left+width, top+height


def fits_props(name, bounds, circular):
    x,y,r,b = bounds
    if x < 0 or y < 0 or r > SIZE or b > SIZE:
        return False
    conflict = prop_clearance(name)[y:b,x:r]
    if circular:
        yy,xx = np.ogrid[-1:1:complex(0,b-y),-1:1:complex(0,r-x)]
        conflict = conflict & (xx*xx+yy*yy <= 1)
    return not conflict.any()


@lru_cache
def reference_box(name, orientation):
    """Use the original template position for 40×50, 50×40 or d40."""
    layout = ZONES['premium' if name == 'premium' else 'classic']
    left, top, right, bottom = scaled(layout[orientation])
    nominal_w, nominal_h = REFERENCE_SIZES[orientation]
    unit = min((right-left)/nominal_w, (bottom-top)/nominal_h)
    if name == 'premium' and orientation == 'vertical':
        unit *= .95
    width, height = round(nominal_w*unit), round(nominal_h*unit)
    cx, cy = (left+right)/2, (top+bottom)/2
    # The legacy shift was only for prop clearance on the reference artwork.
    for shift in (0, 4, 8, 12, 16, 20, 25, 32, 40, 50, 64):
        for dx,dy in ((0,-shift),(-shift,0),(-shift,-shift),(shift,-shift)):
            box = centered_box((cx+dx, cy+dy), width, height)
            if fits_props(name, box, orientation == 'round'):
                return box, unit
    raise ValueError(f'{name}: еталонна картина не вміщується з проміжком до предметів')


@lru_cache
def fitting_box(name, orientation, nominal):
    if orientation in REFERENCE_SIZES and nominal == REFERENCE_SIZES[orientation]:
        return reference_box(name, orientation)[0]
    reference_orientation = 'round' if orientation == 'round' else 'vertical'
    original, unit = reference_box(name, reference_orientation)
    l,t,r,b = original
    center = ((l+r)/2, (t+b)/2)
    # Square 40×40 keeps the 70% target, with the vertical reference centre.
    target_width = round(SIZE*.70) if orientation == 'square' and nominal == (40, 40) else round(nominal[0]*unit)
    low, high = 1, min(target_width,SIZE)
    result = None
    while low <= high:
        width = (low+high)//2
        height = max(1, round(width*nominal[1]/nominal[0]))
        bounds = centered_box(center, width, height)
        if fits_props(name, bounds, orientation=='round'):
            result = bounds
            low = width+1
        else:
            high = width-1
    if result is None:
        raise ValueError(f'{name}: картина не вміщується в центрі шаблону')
    return result


@lru_cache
def badge(name, single):
    with Image.open(TEMPLATES / (name + '.png')) as source:
        rgba = source.convert('RGBA')
        ink = rgba.getchannel('A').point(lambda value: 255 if value > 20 else 0)
        multiplier = 1.15 if single else 1.
        size = tuple(round(value*multiplier) for value in BADGE_SIZE)
        return rgba.crop(ink.getbbox()).resize(size, Image.Resampling.LANCZOS)


def render(lib, sku, premium, *, audit=False):
    info = lib.card_paintings[sku]
    art = lib.canvas(sku)
    shape = info['shape']
    labels = tuple(label for label in BADGE_ORDER if info['badges'][label])
    name = base_name(info, premium)
    orientation = info['orientation']
    nominal = tuple(sorted(dimensions(info['product']['size'])[:2]))
    if orientation in ('round', 'square'):
        nominal = (nominal[0], nominal[0])
    elif orientation == 'horizontal':
        nominal = nominal[::-1]
    text = lib.details(sku)['size'].removesuffix(' см').replace('х', 'x')
    font = _font(scaled((15,))[0])
    bounds = fitting_box(name, orientation, nominal)
    l, t, r, b = bounds
    card = Image.new('RGB', (SIZE, SIZE), 'white')
    fitted = ImageOps.fit(art, (r-l, b-t), Image.Resampling.LANCZOS)
    place_canvas(card, fitted, bounds, shape, shadow=5)
    # On white the original pixels remain unchanged. Over artwork, the original shadow
    # darkens the artwork without replacing it with pixels from the white backdrop.
    backing = ImageChops.multiply(card, background(name))
    card = Image.composite(solid_layer(name), backing, scheme_mask(name))
    draw = ImageDraw.Draw(card)
    draw.text((RIGHT_EDGE, TEXT_CENTER), text, anchor='rm', font=font, fill='black')
    for label, position in positions(labels):
        stamp = badge(label, len(labels) == 1)
        card.paste(stamp, position, stamp)
    metrics = {'sku': sku, 'base': name, 'size': text, 'shape': orientation, 'width': r-l, 'height': b-t,
               'badges': labels, 'badge_positions': positions(labels), 'bounds': bounds, 'warnings': []}
    return (card, metrics) if audit else card
