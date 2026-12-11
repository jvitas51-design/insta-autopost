"""Публикация в Instagram через официальный Graph API."""
import json, os, time, urllib.request, urllib.parse

V = 'v21.0'
G = f'https://graph.facebook.com/{V}'


class InstagramError(RuntimeError):
    def __init__(self, detail, report_detail=None):
        super().__init__(detail)
        self.report_detail = report_detail or detail


class IG:
    def __init__(self, token):
        self.t = token
        acc = self.get('me/accounts', fields='instagram_business_account{id,username}')
        ig = [a['instagram_business_account'] for a in acc.get('data', []) if a.get('instagram_business_account')]
        if not ig:
            raise InstagramError('До токена не прив’язано акаунт Instagram')
        self.id, self.username = ig[0]['id'], ig[0]['username']

    def _req(self, method, path, params):
        params = dict(params, access_token=self.t)
        data = urllib.parse.urlencode(params).encode()
        url = f'{G}/{path}' + ('' if method == 'POST' else '?' + data.decode())
        req = urllib.request.Request(url, data=data if method == 'POST' else None, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            err = json.loads(e.read() or b'{}').get('error', {})
            code = err.get('code') or e.code
            subcode = err.get('error_subcode')
            code = f'{code}/{subcode}' if subcode else str(code)
            raise InstagramError(f'Instagram API: {err.get("message")} (код {code})',
                                 f'Instagram API повернув код {code}') from None

    def get(self, path, **p):
        return self._req('GET', path, p)

    def post(self, path, **p):
        return self._req('POST', path, p)

    def recent_media(self, limit):
        return self.get(f'{self.id}/media',
                        fields='id,caption,media_type,media_product_type,timestamp',
                        limit=limit).get('data', [])

    def latest(self):
        media = self.recent_media(1)
        return media[0] if media else None

    def container_status(self, container):
        return self.get(container, fields='status_code').get('status_code')

    def publish(self, container):
        return self.post(f'{self.id}/media_publish', creation_id=container)['id']

    def wait(self, cid, timeout=900):
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = self.container_status(cid)
            if st == 'FINISHED':
                return
            if st in ('ERROR', 'EXPIRED'):
                raise InstagramError(f'Instagram не прийняв файл: {self.get(cid, fields="status")}',
                                     f'Instagram відхилив файл ({st})')
            time.sleep(10)
        raise InstagramError('Instagram не обробив файл за відведений час')

    def prepare_photo(self, url, caption):
        container = self.post(f'{self.id}/media', image_url=url, caption=caption)['id']
        self.wait(container)
        return container

    def prepare_carousel(self, urls, caption):
        kids = []
        for u in urls[:10]:
            kids.append(self.post(f'{self.id}/media', image_url=u, is_carousel_item='true')['id'])
        for k in kids:
            self.wait(k)
        cid = self.post(f'{self.id}/media', media_type='CAROUSEL', children=','.join(kids), caption=caption)['id']
        self.wait(cid)
        return cid

    def prepare_reel(self, video_url, cover_url, caption):
        cid = self.post(f'{self.id}/media', media_type='REELS', video_url=video_url, cover_url=cover_url,
                        caption=caption, share_to_feed='true')['id']
        self.wait(cid)
        return cid
