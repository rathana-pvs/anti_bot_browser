"""Article link import: lede recovery, layout clean-up and the lead photo, without network access."""
import io

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.routers import reel_creator as router
from backend.services.reel_creator.articles import extract_article, lead_image, tidy_text
from backend.services.reel_creator.service import ReelCreator

STYLE = 'font-family: Georgia, serif; font-size: 19px; line-height: 1.8;'
BODY = ('The council published its budget on Monday after weeks of debate among members. '
        'Officials said the plan funds new schools, road repairs and a flood barrier for the river district.')


def page(paragraphs):
    ad = "<div class='code-block'><script src='https://ads.example/x.js' async></script><div data-type='_mgwidget'></div></div>"
    body = ad.join(paragraphs)
    return (f'<html><head><title>Council approves budget &#8211; Example News</title></head><body>'
            f'<article class="post"><header><h1 class="entry-title">Council approves budget</h1></header>'
            f'<div class="cm-entry-summary">{body}</div></article></body></html>').encode()


def test_styled_lede_is_kept_and_cut_sentences_are_joined():
    html = page([
        f'<h2 class="wp-block-heading">Officials said the plan funds new schools…</h2>',
        f'<p style="{STYLE} font-style: italic; border-top: 1px solid #eee;">The lede says the vote was close and'
        ' ended late in the evening with a narrow majority.</p>',
        f'<p style="{STYLE}">{BODY} The mayor called it a fair deal for every</p>',
        f'<p style="{STYLE}">neighbourhood in the city, including the older districts near the port.</p>',
        f'<p style="{STYLE}">Critics said the barrier is too small. Residents will be consulted again next spring before'
        ' construction begins on the riverbank.</p>',
    ])
    article = extract_article('https://example.org/news/1', downloader=lambda url: (html, url))
    text = article['text']
    assert 'The lede says the vote was close' in text
    assert 'fair deal for every neighbourhood in the city' in text
    assert '…' not in text
    assert not text.startswith('Council approves budget')


def test_tidy_text_rejoins_splits_and_drops_repeats():
    text = '\n'.join([
        'Big news today',
        'The clip, titled “Where? !',
        ',” was released on Monday by the agency.',
        'Melania has kept a lower public profile this month. She skipped',
        'Friday night’s dinner; a source cited a “conflict.”',
        'Officials said the plan funds new…',
        'One display read “Blood for blood.”',
        'One display read “Blood for blood.” Another showed images. Officials said the plan funds new schools.',
        'Background',
        'A short heading above is kept on its own line.',
    ])
    assert tidy_text(text, title='Big news today').split('\n') == [
        'The clip, titled “Where? !,” was released on Monday by the agency.',
        'Melania has kept a lower public profile this month. She skipped Friday night’s dinner; a source cited a “conflict.”',
        'One display read “Blood for blood.”',
        'Another showed images. Officials said the plan funds new schools.',
        'Background',
        'A short heading above is kept on its own line.',
    ]


def test_lead_image_prefers_share_image_then_featured_photo():
    base = 'https://news.example/ST/1'
    share = b'<html><head><meta property="og:image" content="/img/share.jpg"></head><body></body></html>'
    assert lead_image(share, base) == 'https://news.example/img/share.jpg'
    featured = (b'<html><body><img src="/logo.png" class="custom-logo" width="200">'
                b'<article><img width="40" src="/avatar.jpg">'
                b'<img class="attachment-large wp-post-image" src="/f-300x164.jpg"'
                b' srcset="/f-300x164.jpg 300w, /f.jpg 731w"></article></body></html>')
    assert lead_image(featured, base) == 'https://news.example/f.jpg'
    assert lead_image(b'<html><body><article><p>No photo</p></article></body></html>', base) == ''
    assert lead_image(b'<html><head><meta property="og:image" content="http://10.0.0.1:8080/x.jpg"></head></html>', base) == ''


def test_article_endpoint_imports_the_lead_photo_and_survives_without_one(tmp_path, monkeypatch):
    creator = ReelCreator(tmp_path / 'creator', tmp_path / 'media', admission=lambda: None)
    monkeypatch.setattr(router, 'get_service', lambda: creator)
    app = FastAPI()
    app.include_router(router.router)
    client = TestClient(app)
    found = dict(url='https://news.example/1', title='T', text='x' * 200, publisher='news.example', published_date='',
                 characters=200, image_url='https://news.example/f.jpg')
    monkeypatch.setattr(router, 'extract_article', lambda url: dict(found))
    photo = io.BytesIO()
    Image.new('RGB', (731, 400), (120, 30, 30)).save(photo, 'JPEG')
    monkeypatch.setattr(router, 'download_image', lambda url: (photo.getvalue(), url))
    body = client.post('/api/reel-creator/article', json={'url': 'https://news.example/1'}).json()
    assert body['image']['kind'] == 'image' and body['image']['width'] == 731 and body['image']['name'] == 'f.jpg'
    assert client.get(f"/api/reel-creator/assets/{body['image']['id']}/thumbnail").status_code == 200

    def blocked(url):
        raise ValueError('blocked')
    monkeypatch.setattr(router, 'download_image', blocked)
    body = client.post('/api/reel-creator/article', json={'url': 'https://news.example/1'}).json()
    assert body['image'] is None and body['text'] == 'x' * 200
