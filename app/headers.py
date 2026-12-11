"""Apply the picture's current site size and number to each card header."""
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from library import P


HEIGHT = {'round': 168, 'rect': 140}
HALF = 540
RIGHT_EDGE = 0.941
SIZE_CENTER = 0.0735
NUMBER_CENTER = 0.114
FONT_HEIGHT = 0.03333


@lru_cache
def _strip(name, shape):
    with Image.open(P('library', 'templates', 'cards', name + '.png')) as source:
        return source.convert('RGB').crop((0, 0, HALF, HEIGHT[shape]))


@lru_cache
def _font(size):
    candidates = [
        Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'arial.ttf',
        Path('/usr/share/fonts/truetype/msttcorefonts/Arial.ttf'),
        Path('/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf'),
        Path('/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf'),
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
    ]
    return ImageFont.truetype(str(next(path for path in candidates if path.is_file())), size)


def _right_aligned(draw, text, right, center, font):
    x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font)
    draw.text((right - x1, round(center - (y0 + y1) / 2)), text, font=font, fill='black')


def _background(shape, metallic, width, height):
    if shape == 'round':
        name, erase_from = ('card6' if metallic else 'card9'), 330
    else:
        name, erase_from = ('card1' if metallic else 'card7'), 270
    strip = _strip(name, shape).copy()
    draw = ImageDraw.Draw(strip)
    draw.rectangle((erase_from, 44, HALF - 1, HEIGHT[shape] - 1), fill='white')
    return strip.resize((width, height), Image.LANCZOS) if strip.size != (width, height) else strip


def apply(card, shape, pictures):
    half_width = card.width // 2
    right = round(half_width * RIGHT_EDGE)
    size_center = card.height * SIZE_CENTER
    number_center = card.height * NUMBER_CENTER
    font = _font(round(card.height * FONT_HEIGHT))
    strip_height = round(card.height * HEIGHT[shape] / (2 * HALF))
    for half, (metallic, size, number) in enumerate(pictures):
        strip = _background(shape, metallic, half_width, strip_height)
        draw = ImageDraw.Draw(strip)
        _right_aligned(draw, size, right, size_center, font)
        _right_aligned(draw, f'№{number}', right, number_center, font)
        card.paste(strip, (half * half_width, 0))
    return card
