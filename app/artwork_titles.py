"""Name rules specific to artwork selection."""
import re
import unicodedata


def product_names(product):
    names = product.get('name') or {}
    return tuple(value for value in names.values() if isinstance(value, str)) if isinstance(names, dict) else (str(names),)


def cardboard_coloring(product):
    return any('розмальовк' in name and 'картон' in name for name in
               (name.casefold() for name in product_names(product)))


# Unmarked artist credits found in reproduction titles and their common forms.
ARTIST_CREDIT = re.compile(
    r'\b(?:(?:вінсент\s+)?ван\s+гог(?:а)?|vincent\s+van\s+gogh|van\s+gogh|'
    r'(?:сальвадор\s+)?дал[іи]|(?:клод\s+)?моне|(?:густав(?:а)?\s+)?клімт(?:а)?|'
    r'(?:(?:пєр\s+)?огюст\s+)?ренуар(?:а)?|(?:едвард\s+)?мунк(?:а)?|'
    r'(?:пабло\s+)?пікассо|леонардо\s+да\s+вінчі|(?:йоганнес\s+|ян\s+)?вермеєр(?:а)?|'
    r'фріда\s+кало|(?:кацусіка\s+)?хокуса[йя]|(?:іван\s+)?шишкін(?:а)?|'
    r'(?:рене\s+)?магрітт(?:а)?|(?:анн\s+марі\s+)?зільберман|(?:іван\\s+)?айвазовськ(?:ий|ого)|(?:альфонс\\s+)?муха|'
    r'рембрандт(?:\s+ван\s+рейн)?|(?:поль\s+)?гоген(?:а)?|(?:поль\s+)?сезанн(?:а)?|'
    r'(?:едгар\s+)?дега|(?:василь\s+)?кандинськ(?:ий|ого)|(?:казимир\s+)?малевич(?:а)?)\b'
)


def artwork_title(product):
    names = product.get('name') or {}
    title = (names.get('ua') or next(iter(product_names(product)), '')) if isinstance(names, dict) else str(names)
    text = unicodedata.normalize('NFKC', title).casefold()
    sku = (product.get('articul') or '').casefold()
    if sku:
        text = re.sub(r'(?<!\w)' + re.escape(sku) + r'(?!\w)', ' ', text)
    text = re.sub(r'(?<!\w)[a-z]{2,}[ -]?\d[\da-z-]*(?!\w)', ' ', text)
    measure = r'\d+(?:[.,]\d+)?(?:\s*(?:см|cm)\b)?'
    text = re.sub(r'(?<!\w)' + measure + r'(?:\s*[xх×*]\s*' + measure + r'){1,2}', ' ', text)
    text = re.sub(r'(?<!\w)(?:[dдø⌀]|\bдіаметр\b)\s*' + measure, ' ', text)
    text = re.sub(r'\b\d+(?:[.,]\d+)?\s*(?:см|cm)\b', ' ', text)
    text = re.sub(r'^\s*[@©][^|:—–]+[|:—–]\s*', ' ', text)
    text = re.sub(r'[@©][^|:—–»”"]*(?:[|:—–]|(?=[»”"])|$)', ' ', text)
    text = re.sub(r"[’'ʼ‘]", '', text)
    text = re.sub(r'[\W_]+', ' ', text)
    text = ARTIST_CREDIT.sub(' ', text)
    text = re.sub(r'\b(?:картина за номерами|авторка|авторки|автор|автора)\b', ' ', text)
    return ' '.join(text.split())


def sku_conflict(left, right):
    left, right = left.strip().upper(), right.strip().upper()
    if len(left) > len(right):
        left, right = right, left
    return bool(left) and right in ('P' + left, left + 'P')


def title_conflict(left, right):
    if ' ' not in left or ' ' not in right:
        return False
    short, long = sorted((left, right), key=len)
    return f' {short} ' in f' {long} '


def pair_conflict(left_sku, right_sku, left_title, right_title):
    return sku_conflict(left_sku, right_sku) or title_conflict(left_title, right_title)
