"""Locate the artwork inside the site's gallery photo."""
import numpy as np
from PIL import Image


def inspect(image):
    sample = image.copy()
    sample.thumbnail((480, 480), Image.Resampling.LANCZOS)
    rgb = np.asarray(sample)
    neutral = (rgb.min(axis=2) >= 231) & (np.ptp(rgb, axis=2) <= 24)
    painted = ~neutral

    def bounds(axis):
        visible = np.flatnonzero(painted.mean(axis=axis) > .006)
        return (int(visible[0]), int(visible[-1]) + 1) if len(visible) else None

    horizontal, vertical = bounds(0), bounds(1)
    if horizontal is None or vertical is None:
        raise ValueError('На фото немає видимого полотна')
    x0, x1 = horizontal
    y0, y1 = vertical
    crop = tuple(round(v * length / small) for v, length, small in (
        (x0, image.width, sample.width), (y0, image.height, sample.height),
        (x1, image.width, sample.width), (y1, image.height, sample.height),
    ))
    subject = painted[y0:y1, x0:x1]
    height, width = subject.shape
    yy, xx = np.ogrid[-1:1:complex(0, height), -1:1:complex(0, width)]
    radius = np.hypot(xx, yy)
    outside = subject[radius >= 1.08]
    inside = subject[(radius >= .79) & (radius <= .94)]
    circular = (min(width, height) / max(width, height) >= .93
                and outside.size > 0 and outside.mean() <= .045
                and inside.size > 0 and inside.mean() >= .74)
    return {'crop': crop, 'circle': bool(circular)}


def proportions(profile):
    l, t, r, b = profile['crop']
    return r - l, b - t

 
def image_key(image):
    return np.asarray(image.convert('RGB').resize((20, 20), Image.Resampling.LANCZOS)).tobytes().hex()


def same_images(keys, base_sku):
    """Group renditions of one artwork by spatial colours and luminance structure."""
    from scipy.spatial.distance import pdist
    skus = sorted(keys)
    if not skus:
        return {}
    images = np.stack([np.frombuffer(bytes.fromhex(keys[sku]), dtype=np.uint8) for sku in skus])
    gray = images.reshape((-1, 400, 3)).mean(axis=2)
    structure = gray - gray.mean(axis=1, keepdims=True)
    parents = {sku: sku for sku in skus}

    def root(sku):
        while parents[sku] != sku:
            sku = parents[sku]
        return sku

    def union(left, right):
        left, right = sorted((root(left), root(right)))
        parents[right] = left

    for sku in skus:
        base = base_sku(sku)
        if base != sku and base in parents:
            union(base, sku)
    distances = pdist(images, metric='cityblock') / images.shape[1]
    similarity = pdist(structure, metric='correlation')
    k = 0
    for i, left in enumerate(skus):
        for right in skus[i + 1:]:
            if distances[k] <= 6 or (distances[k] <= 19 and similarity[k] <= .075):
                union(left, right)
            k += 1
    return {sku: base_sku(root(sku)) for sku in skus}
