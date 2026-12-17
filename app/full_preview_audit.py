"""Audit the saved dry-run materials against the project publication rules."""
from collections import Counter
from datetime import date
from types import SimpleNamespace
from PIL import Image

import accessories
import assortment
import captions
import interiors
import library
import main
import palette


def audit(lib, rows, destination):
    issues = []
    posts = slides = rooms = 0
    collage_previous = set()
    for index,row in enumerate(rows,1):
        folder = destination / f'p{index}'
        day = date.fromisoformat(row['date'])

        def flag(kind, rule, slide='—'):
            issues.append(dict(row=index,post=main.TYPES.get(kind,kind),slide=slide,rule=rule))

        posts += len(row['published'])
        slides += sum(len(row['files'].get(kind,[])) for kind in row['published'])
        for kind in row['order']:
            if kind not in row['published']:
                flag(kind, 'Пропуск — ' + row['issues'].get(kind,'ряд перервано попередньою позицією'))
        if row.get('collage_skipped'):
            flag('assortment','Заміна на рілс — '+row['collage_skipped'])
        expected_collage = any((row['start_count']+offset)%18 in (4,15) for offset in range(1,4))
        if expected_collage != bool(row.get('collages') or row.get('collage_skipped')):
            flag('assortment','Позиція колажу не відповідає ротації 4 і 15')
        occupied = set()
        room_counts = Counter()
        for kind in row['published']:
            skus = row['artwork'].get(kind,[])
            ids = [lib.identity(sku) for sku in skus]
            if len(set(ids)) != len(ids) or occupied.intersection(ids):
                flag(kind,'Повтор сюжету в межах ряду')
            occupied.update(ids)
            if any(sku not in lib.card_paintings for sku in skus):
                flag(kind,'Артикул відсутній серед придатних картин сайту')
                continue
            products = [lib.available[sku] for sku in skus]
            assigned = row['accessories'].get(kind,[])
            extras = [sku for sku in assigned if sku in accessories.ITEMS]
            winter = [sku for sku in assigned if sku in accessories.WINTER]
            needed_winter = [s for s in accessories.WINTER if day.month in (12,1,2) and accessories.usable(lib.available,s)]
            if winter != needed_winter:
                flag(kind,'Святковий блок не відповідає даті публікації та наявності')
            if len(extras)>4 or len(extras)+len(winter)!=len(assigned) or len(set(assigned))!=len(assigned):
                flag(kind,'Ліміт, невідомий артикул або повтор аксесуарів')
            if any(not accessories.usable(lib.available,sku) for sku in assigned):
                flag(kind,'Аксесуар недоступний або без актуальної ціни')
                continue
            groups = [accessories.EXCLUSIVE.get(s,s) for s in extras]
            if len(set(groups))!=len(groups):
                flag(kind,'У дописі більше одного лаку або одного мольберта')
            if 'RN88' in extras and not any(tuple(sorted(library.dimensions(p.get('size'))[:2]))==(40,50) for p in products):
                flag(kind,'Рамка без картини 40×50 см')
            if kind=='premium' and accessories.PREMIUM_EXCLUSIONS.intersection(extras):
                flag(kind,'Преміум містить виключений аксесуар')

            names = row['files'].get(kind,[])
            expected_names = ['reel_cover.jpg'] if kind=='reel' else names
            for slide,name in enumerate(expected_names,1):
                try:
                    with Image.open(folder/name) as image:
                        image.load()
                        expected = (1080,1350) if kind=='assortment' else (1440,1440) if kind=='news' else (1080,1080)
                        if kind!='reel' and image.size!=expected:
                            flag(kind,f'Формат {image.size} замість {expected}',slide)
                except (OSError,ValueError):
                    flag(kind,'Відсутнє або пошкоджене зображення',slide)
            if kind in main.CAROUSELS:
                carousel = row['carousel_artwork'][kind]
                style = carousel['style']
                minimum = 9 if style in ('author','assortment_cards') else 5
                if not minimum<=len(skus)<=9 or len(names)!=len(skus)+1:
                    flag(kind,'Кількість карток або обкладинок поза межами')
                header = captions.selection([lib.details(s) for s in skus],products,style,carousel['title'])
            elif kind=='news':
                kit_ids = row['news_sets']
                sequences = row['news_slide_artwork']
                offset = 1 if len(sequences)==len(kit_ids) else 2
                if not 5<=len(names)<=10 or len(names)!=len(sequences):
                    flag(kind,'Кількість слайдів поза 5–10. '+row.get('news_shortfall_reason',''))
                by_sku = {item['sku']:item for item in lib.sets}
                for j,sku in enumerate(kit_ids,offset):
                    if sku not in by_sku or list(by_sku[sku]['items'])!=sequences[j-1]:
                        flag(kind,f'Набір {sku} недоступний або його склад відрізняється',j)
                header = captions.news([(j,library.price_of(lib.available[s])) for j,s in enumerate(kit_ids,offset)],products)
            elif kind=='assortment':
                collages = row['collages']
                if not 3<=len(collages)<=10 or len(names)!=len(collages) or not collages[0]['uniform']:
                    flag(kind,'Обкладинка або кількість колажів поза правилами')
                chosen_themes = set()
                for j,slide in enumerate(collages,1):
                    theme = slide['theme']
                    items = slide['skus']
                    pictures = [lib.available[s] for s in items]
                    styles = {assortment.collage_style(p) for p in pictures}
                    if (theme in chosen_themes or theme not in lib.leaf_categories or
                            any(theme not in p.get('categories',[]) for p in pictures)):
                        flag(kind,'Кінцева підкатегорія не спільна або повторюється',j)
                    chosen_themes.add(theme)
                    if len(styles)!=1 or None in styles:
                        flag(kind,'Стилі або ознаки написів несумісні',j)
                    lights = [lib.feat[s]['light'] for s in items]
                    if lights!=sorted(lights,reverse=True):
                        flag(kind,'Картини розташовані не від світлих до темних',j)
                    if len(items) not in assortment.LAYOUTS or len({library.maker(s)==library.OWN for s in items})!=2:
                        flag(kind,'Розкладка або склад виробників не відповідають правилам',j)
                    if any(lib.card_paintings[s]['orientation'] not in ('vertical','horizontal')
                           or lib.card_paintings[s]['premium'] or lib.products[s]['availableForSale']<slide['stock_floor']
                           for s in items):
                        flag(kind,'Непридатна форма, преміум або недостатній залишок',j)
                    if j==1 and len({(lib.details(s)['size'],lib.details(s)['price']) for s in items})!=1:
                        flag(kind,'На обкладинці різні ціни або розміри',j)
                    if any(lib.identity(s) in collage_previous for s in items):
                        flag(kind,'Повтор із попереднім постом колажів',j)
                collage_previous = set(ids)
                header = captions.assortment([
                    SimpleNamespace(paintings=[SimpleNamespace(pair=(lib.details(s)['size'],lib.details(s)['price']))
                                              for s in slide['skus']])
                    for slide in collages])
            else:
                if not row['channel_reel'] or row['reel'] not in lib.channel_reels:
                    flag(kind,'Рілс не підтверджено чинним записом каналу')
                header = captions.reel(lib.details(row['reel_sku']),products[0])
            actual = (folder/f'{row["labels"][kind]}.txt').read_text(encoding='utf-8').rstrip('\n')
            try:
                expected,_ = captions.with_products(kind,header,lib.available,extras,winter)
                if actual != expected or not 0<len(actual)<=2200:
                    flag(kind,'Назва, ціни, розміри, аксесуари або ліміт опису не пройшли звірку')
            except captions.CaptionLengthError:
                flag(kind,'Опис понад 2200 знаків')
        for m in row['interior_metrics']:
            kind,j = m['kind'],m['slide']
            if kind not in row['published']:
                continue
            rooms += 1
            room_counts[kind,m['file']] += 1
            if room_counts[kind,m['file']]>1:
                flag(kind,'Інтер’єр повторюється у цьому дописі',j)
            if m['obstacle_clearance'] is not None and m['obstacle_clearance']<2:
                flag(kind,'Менше 2% до перешкоди',j)
            low,high = interiors.WIDTH_LIMIT[len(m['widths'])]
            if any(not low<=width<=high for width in m['widths']) or m['group_width']>85.17:
                flag(kind,'Розміри полотен або ширина групи поза межами',j)
            if m['wall_below']<8 or not 1.48<=m['wall_ratio']<=2.02 or min(m['contrasts'])<18:
                flag(kind,'Вільна стіна або контраст поза межами',j)
            if any(not 3<=gap<=5 for gap in m['gaps']):
                flag(kind,'Проміжок поза 3–5%',j)
            if len(m['boxes'])==3:
                _,gaps,heights = interiors.composition(m['boxes'],m['shapes'])
                if gaps[0]!=gaps[1] or interiors.triple_height_errors(heights,interiors.SIDE) or interiors.saved_triple_errors(m['boxes'],m['shapes'],1440):
                    flag(kind,'Трійка не пройшла перевірку рівних проміжків і монотонних сходинок',j)
            if j==1:
                if len(m['boxes'])>2 or any(l<220 or r>980 for l,_,r,_ in m['boxes']):
                    flag(kind,'Обкладинка поза полями обрізки 3:4',j)
            try:
                with Image.open(folder/row['files'][kind][j-1]) as image:
                    if interiors.edge_crop(image)!=(0,0,*image.size):
                        flag(kind,'Однотонна смуга після збереження',j)
            except (IndexError,OSError):
                flag(kind,'Відсутній готовий інтер’єрний слайд',j)
        for card in row['card_metrics']:
            kind,sku = card['kind'],card['sku']
            actual = set(card['badges'])
            own = library.badge_sources(lib.products[sku])
            inherited = library.badge_sources(lib.products.get(library.base_sku(sku),{}))
            expected = {name for name,signals in own.items() if signals}
            if inherited['Metallic']:
                expected.add('Metallic')
            if expected!=actual:
                flag(kind,f'Плашки {sku} не відповідають категоріям сайту',card['slide'])
        for item in row.get('interior_failures',[]):
            flag('news',f'Набір {item["set"]} пропущено — {item["reason"]}')
        for note in row['warnings']:
            if note.startswith(('Вимушений повтор','Стовпчик','Різниця кольору','Для рілса')):
                flag('Ряд',note)
    return issues, dict(posts=posts,slides=slides,interiors=rooms)
