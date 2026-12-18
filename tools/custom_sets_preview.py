"""Generate independent, local examples of bundles from the public catalogue."""

import argparse
from collections import Counter
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory


THEME_NAMES = {
    'portrety,-fihury-ta-syluety': 'Портрети, фігури та силуети',
    'pryroda-ta-peizazhi': 'Природа та пейзажі',
    'kvity': 'Квіти',
    'dukhovnist-ta-harmoniia': 'Духовність та гармонія',
    'zymova-kazka': 'Зимова казка',
    'dukhovna-kolektsiia': 'Духовна колекція',
    'dyki-tvaryny-ta-ptakhy': 'Дикі тварини та птахи',
    'chorna-kolektsiia': 'Чорна колекція',
    'kvitkova-kolektsiia': 'Квіткова колекція',
    'kruhla-kolektsiia': 'Кругла колекція',
    'osinnii-nastrii': 'Осінній настрій',
    'kartyny-dlia-ditei': 'Картини для дітей',
    'natiurmorty-ta-kukhonni-siuzhety': 'Натюрморти та кухонні сюжети',
    'krainy-ta-mista': 'Країни та міста',
    'stosunky-ta-emotsii': 'Стосунки та емоції',
    'reproduktsii-khudozhnykiv': 'Репродукції художників',
    'domashni-uliublentsi': 'Домашні улюбленці',
    'abstraktsiia-i-kosmos': 'Абстракція і космос',
    "inter'ierna-kolektsiia": 'Інтер’єрна колекція',
    'chorno-bili-kartyny': 'Чорно-білі картини',
    'smarahdova-kolektsiia': 'Смарагдова колекція',
    'personazhi-ta-heroi': 'Персонажі та герої',
    'hroshova-kolektsiia': 'Грошова колекція',
    'patriotychni-siuzhety': 'Патріотичні сюжети',
    'mystetstvo,-khobi-ta-sport': 'Мистецтво, хобі та спорт',
    'hroshi-ta-dostatok': 'Гроші та достаток',
    'relihiini-siuzhety': 'Релігійні сюжети',
}

def render_example(lib, example, work, name):
    import interiors
    import render

    skus = example['skus']
    rooms = tuple(interiors.options(lib, skus))
    if not rooms:
        return False
    with TemporaryDirectory(prefix='bundle-', dir=work) as staging:
        plan = {'news_first': [], '_first_interior': None, '_first_set': None, '_carousels': {},
                '_sets': [{'sku': name, 'items': list(skus), 'interior': rooms[0]}], 'artwork': {}}
        files = render.render_news(lib, plan, staging, 0)
        if len(files) != 1:
            return False
        shutil.copyfile(files[0], work / f'{name}.jpg')
        example['room'] = plan['news_interiors'][0]
        return True


def pick_examples(lib, variants, work):
    examples = []
    occupied = set()
    used_themes = set()
    failed = set()
    totals = Counter()

    def rank(example):
        theme = min(example['themes'], key=lambda x: (x in used_themes, -x.count('/'), x))
        return (theme in used_themes, -example['new'], max(x[2] for x in example['distances']), example['skus']), theme

    def pick(count=None, circular=False):
        candidates = [item for item in variants if item['skus'] not in failed
                      and not item['identities'] & occupied
                      and (count is None or len(item['skus']) == count)
                      and (not circular or item['shape'][0] == 'коло')]
        for item in sorted(candidates, key=lambda x: rank(x)[0]):
            name = f'{len(examples) + 1:02d}'
            if not render_example(lib, item, work, name):
                failed.add(item['skus'])
                continue
            _, theme = rank(item)
            examples.append(dict(item, name=name, theme=theme))
            occupied.update(item['identities'])
            used_themes.add(theme)
            totals[len(item['skus'])] += 1
            return True
        return False

    for preferred in (2, 3):
        if not pick(preferred, circular=True):
            pick(circular=True)
    while len(examples) < 10:
        count = 2 if totals[2] <= totals[3] else 3
        if not pick(count) and not pick(5 - count):
            break
    return examples


def money(value):
    return format(value.normalize(), 'f').replace('.', ',')


def write_report(lib, examples, variants, counts, work):
    from captions import kit_info
    from palette import ROW_LIMIT

    circular = sum(example['shape'][0] == 'коло' for example in examples)
    themes = {tag for item in variants for tag in item['themes']}
    lines = ['ПРИКЛАДИ НОВИХ НАБОРІВ', '',
             f'Зібрано {len(examples)} прикладів, із них {circular} круглі. Кожна картина використана лише один раз.',
             'Усі зображення пройшли чинну перевірку інтер’єрів «Новинок». Набори підготовлені для перегляду.', '']
    for item in examples:
        shape, *dims = item['shape']
        measure = f'діаметр {dims[0]} см' if shape == 'коло' else '×'.join(map(str, dims)) + ' см'
        tag = item['theme'].rsplit('/', 1)[-1]
        lines.extend([f'{item["name"]} · {THEME_NAMES.get(tag, tag)}', f'Розмір {measure}.'])
        prices = []
        products = []
        for sku in item['skus']:
            info = lib.details(sku)
            entry = lib.paintings[sku]
            prices.append(Decimal(str(info['price'])))
            products.append(entry['product'])
            lines.append(f'• «{info["name"]}» ({sku}), {entry["maker"]}, {money(prices[-1])} грн.')
        discount = Decimal(30 * len(prices))
        total = sum(prices) - discount
        lines.append(f'Ціна набору — {money(total)} грн. Розрахунок: '
                     + ' + '.join(map(money, prices)) + f' − {money(discount)} = {money(total)} грн.')
        distances = ', '.join(f'{a} і {b} — {distance:.3f}'.replace('.', ',') for a, b, distance in item['distances'])
        lines.extend([f'Кольорова відстань: {distances}.', kit_info(products), ''])
    totals = Counter(len(item['skus']) for item in variants)
    lines.extend([f'За правилами складання каталог дає {totals[2]} пар і {totals[3]} трійок у {len(themes)} підкатегоріях.',
                  'Кожну комбінацію пораховано один раз, навіть якщо вона належить до кількох підкатегорій.',
                  f'Колір перевірено для кожної пари в наборі з межею {ROW_LIMIT:.3f}.'.replace('0.215', '0,215'),
                  'Рендер і придатність сцени перевірено для 10 показаних прикладів.', ''])
    for count, stages in counts.items():
        previous, largest = None, (0, '')
        for stage, remaining in stages.items():
            if previous is not None and previous - remaining > largest[0]:
                largest = previous - remaining, stage
            previous = remaining
        title = 'Пар' if count == 2 else 'Трійок'
        lines.append(f'{title} найбільше відсіяв крок «{largest[1]}» — {largest[0]} комбінацій.')
        lines.extend(f'• {stage} — {remaining}' for stage, remaining in stages.items())
    (work / 'Приклади нових наборів.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
    return totals, len(themes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, required=True, help='Public catalogue snapshot; fetched if absent')
    parser.add_argument('--library', type=Path, required=True, help='Project media and template directory')
    parser.add_argument('--cache', type=Path, required=True, help='Temporary photo cache')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    os.environ['AUTOPOST_LIBRARY_DIR'] = str(args.library.resolve())
    os.environ['AUTOPOST_CACHE_DIR'] = str(args.cache.resolve())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
    import catalog
    from custom_sets import collect
    import interiors
    from library import Library

    interiors.ROOT = args.library.resolve().parent
    args.cache.mkdir(parents=True, exist_ok=True)
    if not args.catalog.exists():
        args.catalog.write_text(json.dumps(catalog.fetch(), ensure_ascii=False), encoding='utf-8')
    products = json.loads(args.catalog.read_text(encoding='utf-8-sig'))
    library = Library(products)
    variants, counts = collect(library, products)
    print('Catalogue:', len(products), 'eligible combinations:', len(variants), flush=True)
    args.output.mkdir(parents=True, exist_ok=False)
    examples = pick_examples(library, variants, args.output)
    totals, themes = write_report(library, examples, variants, counts, args.output)
    print('Examples:', len(examples), 'pairs/triples:', totals[2], totals[3], 'categories:', themes,
          'round:', sum(item['shape'][0] == 'коло' for item in examples), flush=True)
    if len(examples) != 10:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
