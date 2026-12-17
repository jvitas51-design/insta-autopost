"""Send only the explicitly labelled preview to the configured report bot."""
import base64
import json
import os
from pathlib import Path
from urllib.request import Request,urlopen
from uuid import uuid4


LABEL = "ПРЕВ'Ю, НЕ ОПУБЛІКОВАНО"


def send(image, text):
    boundary = uuid4().hex
    parts = []
    def field(name, data, photo=False):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'.encode())
        parts.append(b'; filename="preview.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' if photo else b'\r\n\r\n')
        parts.extend((data,b'\r\n'))

    field('chat_id',os.environ['TG_REPORT_CHAT_ID'].encode())
    field('caption',text.encode())
    field('photo',image,photo=True)
    parts.append(f'--{boundary}--\r\n'.encode())
    try:
        url = 'https://api.telegram.org/bot'+os.environ['TG_REPORT_BOT_TOKEN']+'/sendPhoto'
        request = Request(url,data=b''.join(parts),headers={'Content-Type':f'multipart/form-data; boundary={boundary}'})
        with urlopen(request,timeout=45) as response:
            return bool(json.load(response).get('ok'))
    except Exception:
        return False


def run():
    import main
    root = Path(os.environ['PREVIEW_ROOT'])/'deliver'
    rows = json.loads((root/'preview_details.json').read_text(encoding='utf-8'))
    checks = json.loads((root/'verification.json').read_text(encoding='utf-8'))
    sent = {'grid':send((root/'Сітка Instagram.jpg').read_bytes(),f'{LABEL}\nСітка · {checks["counts"]["posts"]} із 18 постів')}
    for i,row in enumerate(rows,1):
        text = [LABEL,f'{row["date"]} · ряд {i}', ' → '.join(main.TYPES[kind] for kind in row['published'])]
        flags = [item for item in checks['findings'] if item['row']==i]
        if flags:
            text.append(f'Відхилень і пропусків у звіті — {len(flags)}.')
        sent[str(i)] = send((root/f'p{i}'/'Ряд.jpg').read_bytes(),'\n'.join(text))
    (root/'telegram_delivery.json').write_text(json.dumps(sent)+'\n',encoding='utf-8')
    print(f'Telegram: {sum(sent.values())} із {len(sent)} позначених повідомлень.')
    return all(sent.values())


def resend_row_one():
    payload = json.loads(os.environ['PREVIEW_ROW_ONE'])
    success = send(base64.b64decode(payload['photo'], validate=True),payload['caption'])
    print('Telegram row 1:', 'confirmed' if success else 'not confirmed')
    return success


if __name__=='__main__':
    raise SystemExit(0 if run() else 1)
