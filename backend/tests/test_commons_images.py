import httpx
import pytest
from fastapi import HTTPException

from backend.app.integrations import commons_images as commons


def image_page(pageid, license='https://creativecommons.org/licenses/by/4.0/',
               url='https://upload.wikimedia.org/wikipedia/commons/thumb/a/a0/Photo.jpg/960px-Photo.jpg'):
    return {
        'pageid': pageid, 'title': 'File:Photo.jpg', 'index': pageid,
        'imageinfo': [{'mime': 'image/jpeg', 'thumburl': url,
                       'descriptionurl': 'https://commons.wikimedia.org/wiki/File:Photo.jpg',
                       'extmetadata': {'LicenseShortName': {'value': 'CC BY 4.0'},
                                       'LicenseUrl': {'value': license},
                                       'Artist': {'value': '<a href="#">作者</a> &amp; 团队'}}}],
    }


def test_search_returns_ranked_candidates_with_usable_license_and_image_url(monkeypatch):
    def reply(request):
        assert request.url.host == 'commons.wikimedia.org'
        assert request.url.params['gsrnamespace'] == '6'
        assert request.url.params['gsrsearch'] == 'insurance policy'
        return httpx.Response(200, json={'query': {'pages': [
            image_page(4),
            image_page(1, license='https://creativecommons.org/licenses/by-nc/4.0/'),
            image_page(2, url='https://upload.wikimedia.org.example.net/wikipedia/commons/Photo.jpg'),
            image_page(3),
        ]}})

    client = httpx.Client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(commons.httpx, 'Client', lambda **kwargs: client)
    result = commons.search('insurance policy')
    assert [item['page_id'] for item in result] == [3, 4]
    assert result[0]['creator'] == '作者 & 团队'


def test_download_revalidates_page_id_and_does_not_follow_redirects(monkeypatch):
    urls = []

    def reply(request):
        urls.append(request.url)
        if request.url.host == 'commons.wikimedia.org':
            assert request.url.params['pageids'] == '3'
            return httpx.Response(200, json={'query': {'pages': [image_page(3)]}})
        return httpx.Response(302, headers={'Location': 'https://example.org/other.jpg'})

    original_client = httpx.Client
    monkeypatch.setattr(commons.httpx, 'Client',
                        lambda **kwargs: original_client(transport=httpx.MockTransport(reply), **kwargs))
    with pytest.raises(HTTPException) as error:
        commons.download(3)
    assert error.value.status_code == 502
    assert [url.host for url in urls] == ['commons.wikimedia.org', 'upload.wikimedia.org']
