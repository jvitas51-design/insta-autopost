"""Цветовой «отпечаток» картинки и расстояние между ними."""
import numpy as np
from PIL import Image

BINS = 12


def features(img):
    im = img.convert('RGB').resize((96, 96))
    a = np.asarray(im).astype(float) / 255
    mask = a.min(2) < 0.94                      # без белого фона
    if mask.sum() < 50:
        mask = np.ones(mask.shape, bool)
    px = a[mask]
    mx, mn = px.max(1), px.min(1)
    v = mx
    s = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    r, g, b = px[:, 0], px[:, 1], px[:, 2]
    d = np.maximum(mx - mn, 1e-6)
    h = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) / 6
    w = s * v
    hist, _ = np.histogram(h, bins=BINS, range=(0, 1), weights=w)
    hist = hist / max(hist.sum(), 1e-6)
    yy, xx = np.mgrid[:96, :96] / 95
    emphasis = (.25 + .75 * np.exp(-((xx-.5)**2/.13 + (yy-.41)**2/.095)))[mask]
    chroma = (mx - mn)
    accent_weights = emphasis * np.maximum(chroma-.10, 0.)**1.4
    focus, _ = np.histogram(h, bins=BINS, range=(0, 1), weights=accent_weights)
    focus = focus / max(focus.sum(), 1e-8)
    subject = emphasis * (np.maximum(chroma-.11, 0.) + .65*np.maximum(.49-v, 0.))
    luma = px @ np.array([.21, .72, .07])
    light_bins, _ = np.histogram(luma, bins=5, range=(0,1), weights=subject)
    light_bins = light_bins / max(light_bins.sum(), 1e-8)
    return {'hue': hist.round(4).tolist(), 'sat': float(s.mean()), 'light': float(v.mean()),
            'mean': px.mean(0).round(4).tolist(), 'focus': focus.tolist(),
            'luma': light_bins.tolist()}


def distance(f1, f2):
    h1, h2 = np.array(f1['hue']), np.array(f2['hue'])
    # круговое сглаживание: соседние оттенки считаются близкими
    k = np.array([0.25, 0.5, 0.25])
    sm = lambda h: np.convolve(np.r_[h[-1], h, h[0]], k, 'valid')
    hd = 0.5 * np.abs(sm(h1) - sm(h2)).sum()
    return float(hd + 0.6 * abs(f1['light'] - f2['light']) + 0.6 * abs(f1['sat'] - f2['sat']))


def group_distance(fs, f):
    return float(np.mean([distance(x, f) for x in fs])) if fs else 0.0


def mix(items, weights=None):
    return {key: np.average([item[key] for item in items], axis=0, weights=weights).tolist()
            for key in items[0]}


def grid_features(image):
    width, height = image.size
    crop_width, crop_height = min(width, height * .75), min(height, width / .75)
    x, y = (width - crop_width) / 2, (height - crop_height) / 2
    return features(image.crop((round(x), round(y), round(x+crop_width), round(y+crop_height))))


def temperature(colours):
    if not colours:
        return 'neutral'
    feature = mix(colours)
    hue = np.asarray(feature['hue'])
    warm = hue[[11, 0, 1, 2]].sum()
    cold = hue[[4, 5, 6, 7, 8, 9, 10]].sum()
    if feature['sat'] < .14:
        return 'neutral'
    if warm > .60 and cold < .35:
        return 'warm'
    if cold > .60 and warm < .35:
        return 'cold'
    return 'mixed'


def row_distance(left, right):
    a, b = (np.asarray(item.get('focus', item['hue'])) for item in (left, right))
    hue = .5 * np.abs(a - b).sum()
    intensity = min(1., 4.2 * min(left['sat'], right['sat']))
    if 'luma' in left and 'luma' in right:
        light = np.abs(np.cumsum(left['luma']) - np.cumsum(right['luma'])).mean()
    else:
        light = abs(left['light'] - right['light'])
    saturation = abs(left['sat'] - right['sat'])
    overall_light = abs(left['light'] - right['light'])
    rgb = np.linalg.norm(np.asarray(left['mean']) - np.asarray(right['mean']))
    return float(.73*hue*intensity + .36*light + .64*overall_light + .31*saturation + .24*rgb)


ROW_LIMIT = .215


def row_score(colours):
    from itertools import combinations
    return max((row_distance(a, b) for a, b in combinations(colours, 2)), default=0.)
