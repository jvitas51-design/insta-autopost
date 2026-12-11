"""Read reel metadata and original documents from one Telegram channel."""
import asyncio
import os
import re
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import Channel, DocumentAttributeVideo, MessageMediaDocument

from library import media_id, sku_of


SKU = re.compile(r'ABN-[0-9]+[A-Z0-9]*')
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.m4v', '.webm', '.mkv', '.avi', '.mpeg', '.mpg'}


class ReaderUnavailable(RuntimeError):
    report_detail = 'Канал рілсів недоступний, потрібно заново ввести код входу'


class ReelDocumentChanged(RuntimeError):
    report_detail = 'Дописи каналу змінилися або файл завантажився не повністю'


@dataclass(frozen=True)
class ReelPost:
    id: int
    sku: str
    name: str
    size: int
    document_id: int


@dataclass(frozen=True)
class SkippedPost:
    id: int
    reason: str
    bad_caption: bool = False


def identify(message):
    if not isinstance(message.media, MessageMediaDocument) or not message.document:
        return SkippedPost(message.id, 'фото' if message.photo else 'немає відеофайлу')
    document = message.document
    file = message.file
    name = file.name if file else None
    mime = document.mime_type or ''
    extension = Path(name or '').suffix.lower()
    video = mime.startswith('video/') or any(
        isinstance(attr, DocumentAttributeVideo) for attr in document.attributes
    ) or (mime == 'application/octet-stream' and extension in VIDEO_EXTENSIONS)
    if not video:
        return SkippedPost(message.id, 'документ не є відео')
    caption = (message.raw_text or '').strip()
    candidate = caption.upper().replace('К', 'K').replace('В', 'B')
    if caption:
        sku = candidate if candidate.startswith('ABN-') else 'ABN-' + candidate
    else:
        sku = sku_of(media_id(Path(name).stem)) if name else ''
    if not SKU.fullmatch(sku):
        return SkippedPost(message.id, 'некоректний артикул у підписі' if caption
                           else 'немає артикула в назві файлу', bad_caption=True)
    return ReelPost(message.id, sku, name or f'{sku}.mp4', document.size, document.id)


class TelegramReels:
    def __init__(self, channel_id):
        self.channel_id = int(channel_id)
        if self.channel_id >= 0 or not str(self.channel_id).startswith('-100'):
            raise ValueError('Потрібен числовий ID каналу Telegram разом із префіксом -100')

    def link(self, message_id):
        return f'https://t.me/c/{str(self.channel_id)[4:]}/{message_id}'

    @asynccontextmanager
    async def _channel(self):
        try:
            client = TelegramClient(
                StringSession(os.environ['TG_READER_SESSION']),
                int(os.environ['TG_READER_API_ID']),
                os.environ['TG_READER_API_HASH'],
                receive_updates=False, connection_retries=2, timeout=12,
            )
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise ReaderUnavailable()
                async for dialog in client.iter_dialogs():
                    if dialog.id == self.channel_id and isinstance(dialog.entity, Channel) and dialog.entity.broadcast:
                        yield client, dialog.input_entity
                        return
                raise ReaderUnavailable()
            finally:
                await client.disconnect()
        except (ReaderUnavailable, ReelDocumentChanged):
            raise
        except Exception as error:
            from telethon.errors import RPCError
            if isinstance(error, (RPCError, ConnectionError, TimeoutError, KeyError, ValueError)):
                raise ReaderUnavailable() from None
            raise

    def index(self):
        return asyncio.run(self._index())

    async def _index(self):
        async with self._channel() as (client, peer):
            rows = [(message.grouped_id, identify(message)) async for message in client.iter_messages(peer)]
        grouped = Counter(key for key, _ in rows if key is not None)
        videos, skipped = [], []
        for key, entry in rows:
            if key is not None and grouped[key] != 1:
                skipped.append(SkippedPost(entry.id, 'альбом замість одного відеофайлу'))
            elif isinstance(entry, SkippedPost):
                skipped.append(entry)
            else:
                videos.append(entry)
        return sorted(videos, key=lambda post: post.id), sorted(skipped, key=lambda post: post.id)

    def download(self, post, directory):
        return asyncio.run(self._download(post, directory))

    async def _download(self, post, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        suffix = Path(post.name).suffix.lower()
        path = directory / f'reel-{post.id}{suffix if suffix in VIDEO_EXTENSIONS else ".mp4"}'
        progress = path.with_suffix('.part')
        try:
            async with self._channel() as (client, peer):
                message = await client.get_messages(peer, ids=post.id)
                if message is None or identify(message) != post:
                    raise ReelDocumentChanged()
                result = await client.download_media(message, file=str(progress))
                if not result or not progress.is_file() or progress.stat().st_size != post.size:
                    raise ReelDocumentChanged()
            progress.replace(path)
            return path
        finally:
            progress.unlink(missing_ok=True)
