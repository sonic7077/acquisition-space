"""Search Wikimedia Commons and import a verified image for draft review."""

from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

API_URL = 'https://commons.wikimedia.org/w/api.php'
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_HEADERS = {'User-Agent': 'AcquisitionSpace/0.1 (https://github.com/sonic7077/acquisition-space)'}
IMAGE_MIME = {'image/jpeg': b'\xff\xd8\xff', 'image/png': b'\x89PNG\r\n\x1a\n'}
LICENSE = re.compile(r'https://creativecommons\.org/(?:licenses/by(?:-sa)?/\d\.\d|publicdomain/(?:zero|mark)/1\.0)/')
INFO_PARAMS = {
    'action': 'query', 'format': 'json', 'formatversion': 2, 'prop': 'imageinfo',
    'iiprop': 'url|mime|extmetadata', 'iiurlwidth': 960,
    'iiextmetadatafilter': 'LicenseShortName|LicenseUrl|Artist|Attribution|Restrictions',
}


class ImageSearch(BaseModel):
    query: str = Field(min_length=1, max_length=120)


class ImagePlacement(BaseModel):
    page_id: int = Field(gt=0)
    version: int = Field(gt=0)
    after_paragraph: int = Field(ge=0)


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(html):
    parser = PlainText()
    parser.feed(html)
    return ' '.join(' '.join(parser.parts).split())


def image_url_allowed(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https'
            and parsed.netloc in ('upload.wikimedia.org', 'thumb.wikimedia.org')
            and parsed.path.startswith('/wikipedia/commons/'))


def candidate(page):
    info = next(iter(page.get('imageinfo') or []), {})
    if info.get('mime') not in IMAGE_MIME:
        return None
    metadata = info.get('extmetadata') or {}

    def value(field):
        return (metadata.get(field) or {}).get('value') or ''

    license_url = value('LicenseUrl').rstrip('/') + '/'
    if not LICENSE.fullmatch(license_url) or plain_text(value('Restrictions')):
        return None
    license_name = plain_text(value('LicenseShortName'))
    creator = plain_text(value('Attribution') or value('Artist'))
    if not license_name or ('/licenses/' in license_url and not creator):
        return None
    preview = info.get('thumburl') or info.get('url') or ''
    source_url = info.get('descriptionurl') or ''
    source = urlsplit(source_url)
    if (not image_url_allowed(preview) or source.scheme != 'https' or source.netloc != 'commons.wikimedia.org'
            or not source.path.startswith('/wiki/File:')):
        return None
    return {'page_id': page['pageid'], 'title': page['title'].removeprefix('File:'),
            'source_url': source_url, 'preview_url': preview, 'creator': creator[:1000],
            'license': license_name[:120], 'license_url': license_url}


def pages(client, **params):
    try:
        response = client.get(API_URL, params={**INFO_PARAMS, **params})
        response.raise_for_status()
        body = response.json()
        if isinstance(body, dict) and 'error' not in body:
            return body.get('query', {}).get('pages', [])
    except (httpx.HTTPError, ValueError):
        pass
    raise HTTPException(502, 'Wikimedia Commons 暂时无法查询，请稍后重试')


def search(query):
    with httpx.Client(timeout=8, headers=IMAGE_HEADERS, follow_redirects=False, trust_env=False) as client:
        results = pages(client, generator='search', gsrsearch=query, gsrnamespace=6, gsrlimit=20)
    return [item for page in sorted(results, key=lambda page: page.get('index', 0))
            if (item := candidate(page)) is not None][:8]


def download(page_id):
    with httpx.Client(timeout=8, headers=IMAGE_HEADERS, follow_redirects=False, trust_env=False) as client:
        results = pages(client, pageids=page_id)
        item = next((candidate(page) for page in results if page.get('pageid') == page_id), None)
        if not item:
            raise HTTPException(422, '这张图片的来源或许可已变化，请重新搜索')
        try:
            with client.stream('GET', item['preview_url']) as response:
                response.raise_for_status()
                mime = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
                if mime not in IMAGE_MIME:
                    raise HTTPException(422, '配图仅支持 JPEG 或 PNG')
                raw = bytearray()
                for chunk in response.iter_bytes(64 * 1024):
                    raw.extend(chunk)
                    if len(raw) > MAX_IMAGE_BYTES:
                        raise HTTPException(422, '配图超过 5 MB，请换一张图片')
                if not raw.startswith(IMAGE_MIME[mime]):
                    raise HTTPException(422, '图片文件格式无效')
        except httpx.HTTPError as error:
            raise HTTPException(502, '图片暂时无法下载，请重试或选择其他图片') from error
    return item, bytes(raw), mime
