"""Simple-mode reel studio: document, renderer, AI writer, local render queue."""
import io
import json
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from backend.routers import reel_creator as router
from backend.services.reel_creator.reel import LOOKS, TEXT_LOOKS, Inset, Reel, Scene
from backend.services.reel_creator.renderer import OPENING_COVER_HOLD, OPENING_COVER_SECONDS, POSTER_BANNER, Plan
from backend.services.reel_creator.service import ReelCreator
from backend.services.reel_creator.store import Conflict
from backend.services.reel_creator.writer import WriteRequest, write_reel

ARTICLE = ('The city council voted 7 to 2 on Tuesday to approve a new flood relief plan covering three provinces. '
           'Officials said payments will begin next week after the cabinet signs the order.')


def image_bytes(size=(960, 540), color='#346482'):
    data = io.BytesIO()
    Image.new('RGB', size, color).save(data, 'PNG')
    return data.getvalue()


@pytest.fixture
def creator(tmp_path):
    service = ReelCreator(tmp_path / 'creator', tmp_path / 'media', admission=lambda: None)
    yield service
    service.stop()


@pytest.fixture
def reel(creator):
    asset = creator.import_asset(image_bytes(), '../news.png', 'image')
    return Reel(look='politics', brand='LOCAL NEWS', source='City Wire', ratio='9:16', scenes=[
        Scene(headline='Flood relief plan approved for three provinces', detail='Payments begin next week.',
              image_id=asset['id'], seconds=3),
        Scene(headline='Council vote was 7 to 2', seconds=2)])


# --- document -------------------------------------------------------------

def test_scene_time_follows_reading_length_within_limits():
    assert Scene(headline='Short').length() == 3.5
    assert Scene(headline=' '.join(['word'] * 20), detail=' '.join(['word'] * 25)).length() == 8
    assert Scene(headline='x', seconds=5).length() == 5


def test_reel_defaults_come_from_the_look():
    for name, look in LOOKS.items():
        value = Reel(look=name)
        assert value.tag_text == look['tag'] and value.accent_color == look['accent']
    custom = Reel(look='politics', tag='', accent='#ABCDEF')
    assert custom.tag_text == '' and custom.accent_color == '#abcdef'


def test_reel_rejects_bad_input():
    with pytest.raises(ValidationError):
        Reel(scenes=[])
    with pytest.raises(ValidationError):
        Reel(scenes=[Scene()] * 9)
    with pytest.raises(ValidationError):
        Reel(accent='red')
    with pytest.raises(ValidationError):
        Reel(scenes=[Scene(headline='x', seconds=20)] * 5)  # 90 seconds is the ceiling
    with pytest.raises(ValidationError):
        Reel(ratio='1:1')
    with pytest.raises(ValidationError):
        Reel(music='nonsense')
    assert Reel(music='washington_watch').music == 'auto'  # a retired built-in track opens as the look's music
    with pytest.raises(ValidationError):
        Reel(music='custom')  # a custom track needs its file
    with pytest.raises(ValidationError):
        Reel(music='off', music_id='a' * 32)
    with pytest.raises(ValidationError):
        Scene(image_id='../../etc/passwd')


# --- renderer -------------------------------------------------------------





@pytest.mark.parametrize('ratio', ['9:16', '4:5'])
@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_every_look_renders_in_both_ratios(look, ratio, creator, reel):
    reel.look, reel.ratio = look, ratio
    reel.scenes.append(Scene(headline='Café owners’ “résumé” — naïve plan?', detail='Münich & São Paulo: 50% growth', seconds=3))
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(reel, 360, images, logo)
    for index in range(3):
        frame = plan.frame(plan.settled(index))
        assert frame.size == reel.size(360)
    assert plan.frame(0).size == plan.frame(plan.duration).size == reel.size(360)
    assert reel.size(360) == ((360, 640) if ratio == '9:16' else (360, 450))


def test_text_animates_in_and_progress_advances(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(reel, 360, images, logo)
    start, settled, near_end = plan.frame(0), plan.frame(plan.settled(0)), plan.frame(plan.duration - .05)
    assert start.tobytes() != settled.tobytes()
    top = lambda frame: frame.crop((0, 0, 360, 4)).getpixel((300, 1))
    assert top(settled) != top(near_end)  # progress fill has reached further


@pytest.mark.parametrize('ratio', ['9:16', '4:5'])
@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_first_frame_is_three_second_still_and_remaining_frames_are_unchanged(look, ratio, creator, reel):
    reel.look, reel.ratio = look, ratio
    reel.scenes[0].seconds = 2  # shortest scene must still have a stable opening and a transition
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(reel, 360, images, logo)
    first = plan.frame(0)
    assert first.tobytes() == plan.frame(OPENING_COVER_SECONDS).tobytes()
    # The opening is a composed card, not just the background awaiting text.
    assert first.tobytes() != plan.background(0, 0).tobytes()
    for number in range(1, round(OPENING_COVER_HOLD * 30)):
        assert plan.frame(number / 30).tobytes() == plan._timeline_frame(number / 30).tobytes()
    assert plan.frame(OPENING_COVER_HOLD + .2).tobytes() != first.tobytes()
    assert plan.duration == reel.duration == 4
    assert plan.locate(2) == (1, 0)
    # Later cards keep their entrance animation.
    assert plan.frame(2).tobytes() != plan.frame(plan.settled(1)).tobytes()


@pytest.mark.parametrize('seconds', [2, 3])
def test_short_video_opening_uses_settled_card(seconds, creator, reel):
    reel.scenes = [reel.scenes[0].model_copy(update=dict(seconds=seconds))]
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(reel, 360, images, logo)
    assert plan.frame(0).tobytes() == plan.frame(plan.settled(0)).tobytes()
    assert plan.duration == seconds


def test_overflowing_text_names_the_scene(creator):
    value = Reel(scenes=[Scene(headline='ok'), Scene(headline='W' * 120)])
    with pytest.raises(ValueError, match='Scene 2'):
        creator.validate_assets(value)


def test_headline_is_required_somewhere(creator):
    with pytest.raises(ValueError, match='headline'):
        creator.validate_assets(Reel(scenes=[Scene()]))


# --- AI writer ------------------------------------------------------------

def request(**extra):
    return WriteRequest(api_key='k', model='gemini-test', text=ARTICLE + ' ' * 5 + 'x' * 0, publisher='City Wire',
                        source_url='https://example.com/story', **extra)


def copy(**changes):
    value = dict(
        scenes=[dict(headline='Council backs flood relief plan', detail='Vote was 7 to 2',
                     source_quote='voted 7 to 2 on Tuesday to approve a new flood relief plan'),
                dict(headline='Payments start next week', source_quote='payments will begin next week')],
        hook_alternatives=['Who gets flood relief money?', 'Three provinces get help'],
        look='politics', post_caption='The council approved a flood relief plan. ' * 3, hashtags=['#Flood', 'relief'])
    value.update(changes)
    return value


def test_writer_returns_hooks_scenes_and_caption_with_source():
    result = write_reel(request(caption=True, scenes=2), provider=lambda r: copy())
    assert result['hooks'][0] == 'Council backs flood relief plan' and len(result['hooks']) == 3
    assert result['scenes'][1]['headline'] == 'Payments start next week'
    assert 'http' not in result['caption'] and '#Flood' in result['caption']      # links never ride in the caption
    assert result['comment'] == ''                                                  # engage reels have no link comment
    # The model's look stands unless the operator chose one.
    assert result['look'] == 'politics'
    assert write_reel(request(look='editorial'), provider=lambda r: copy())['look'] == 'editorial'
    # The caption is only written on request; scenes and hooks never wait for it.
    plain = write_reel(request(), provider=lambda r: copy())
    assert plain['caption'] == '' and plain['scenes']
    with pytest.raises(ValueError):
        write_reel(request(caption=True), provider=lambda r: copy(post_caption=''))


def test_writer_rejects_ungrounded_drafts_and_retries_once():
    calls = []

    def provider(r):
        calls.append(1)
        return copy(scenes=[dict(headline='Invented claim', source_quote='this sentence is not in the article')] * 2) \
            if len(calls) == 1 else copy()
    assert write_reel(request(), provider=provider)['scenes'][0]['headline']
    assert len(calls) == 2
    with pytest.raises(ValueError, match='grounded'):
        write_reel(request(caption=True), provider=lambda r: copy(post_caption='The council approved 99 homes. ' * 3))


def test_writer_blocks_links_in_generated_text():
    bad = copy(post_caption='Read more at https://evil.example/now ' * 3)
    with pytest.raises(ValueError):
        write_reel(request(caption=True), provider=lambda r: bad)


# --- storage --------------------------------------------------------------

def test_cover_is_the_first_uploaded_photo_without_text(creator, reel):
    source = creator.asset_path(reel.image_ids()[0], 'image')
    first = creator.create_cover(reel)
    path = creator.media_dir / first['filename']
    with Image.open(path) as cover, Image.open(source) as original:
        assert cover.format == 'JPEG' and cover.size == original.size
        assert all(abs(a - b) <= 3 for a, b in zip(cover.getpixel((5, 5)), original.convert('RGB').getpixel((5, 5))))
    assert creator.create_cover(reel) == first  # the same file, so the article does not count as changed


def test_cover_flattens_transparency_and_is_empty_without_a_photo(creator, reel):
    data = io.BytesIO()
    Image.new('RGBA', (40, 40), (0, 0, 0, 0)).save(data, 'PNG')
    asset = creator.import_asset(data.getvalue(), 'clear.png', 'image')
    scene = reel.scenes[0].model_copy(update=dict(image_id=asset['id']))
    cover = creator.create_cover(reel.model_copy(update=dict(scenes=[scene])))
    with Image.open(creator.media_dir / cover['filename']) as image:
        assert image.getpixel((5, 5)) == (255, 255, 255)
    blank = reel.scenes[0].model_copy(update=dict(image_id=''))
    assert creator.create_cover(reel.model_copy(update=dict(scenes=[blank]))) == dict(filename='')


def test_drafts_use_revisions(creator, reel):
    payload = dict(reel=reel.model_dump(), caption='hi', source_text='', source_url='')
    saved = creator.store.save_draft('a' * 32, 0, payload)
    assert saved['revision'] == 1
    with pytest.raises(Conflict):
        creator.store.save_draft('a' * 32, 0, payload)
    assert creator.store.drafts()[0]['caption'] == 'hi'


def test_old_studio_data_is_dropped(tmp_path):
    root = tmp_path / 'creator'
    root.mkdir()
    db = sqlite3.connect(root / 'creator.sqlite3')
    db.executescript("CREATE TABLE drafts(id TEXT); INSERT INTO drafts VALUES('old');"
                     "CREATE TABLE jobs(id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL);"
                     "INSERT INTO jobs VALUES('1','r1','f','{\"composition\": {}}');")
    db.commit(); db.close()
    from backend.services.reel_creator.store import Store
    store = Store(root)
    assert store.drafts() == [] and store.jobs() == []


# --- rendering ------------------------------------------------------------

def wait(creator, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        job = creator.store.job(job_id)
        if job['state'] in ('completed', 'failed', 'cancelled', 'interrupted'):
            return job
        time.sleep(.2)
    raise AssertionError('render did not finish')


@pytest.mark.parametrize('kind', ['preview', 'final'])
def test_real_render_is_verified_h264_with_music(creator, reel, kind):
    from backend.services.reel_creator.reel import RenderInput
    creator.start()
    job = creator.enqueue(RenderInput(request_id='1' * 32, reel=reel, kind=kind, caption='caption'))
    job = wait(creator, job['id'])
    assert job['state'] == 'completed', job['error']
    path = creator.output_path(job)
    assert path.stat().st_size > 10_000
    assert job['post_caption'] == 'caption'


def test_render_cancel_and_idempotent_requests(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    first = creator.enqueue(RenderInput(request_id='2' * 32, reel=reel))
    again = creator.enqueue(RenderInput(request_id='2' * 32, reel=reel))
    assert first['id'] == again['id']
    with pytest.raises(Conflict):
        creator.enqueue(RenderInput(request_id='2' * 32, reel=reel.model_copy(update=dict(brand='Other'))))
    assert creator.store.cancel(first['id'])['state'] == 'cancelled'
    assert creator.retry(first['id'])['state'] == 'queued'


def test_pressured_render_waits_in_the_queue_and_resumes(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    reason = ['App maintenance or shutdown']
    creator.admission = lambda: reason[0]
    job = creator.enqueue(RenderInput(request_id='4' * 32, reel=reel, kind='preview'))
    creator._render(creator.store.claim())
    job = creator.store.job(job['id'])
    assert job['state'] == 'queued' and job['reason'] == reason[0] and job['requeues'] == 1 and not job['error']
    reason[0] = None
    creator.start()
    assert wait(creator, job['id'])['state'] == 'completed'


def test_render_that_keeps_getting_pressured_stops(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    from backend.services.reel_creator.service import MAX_REQUEUES
    creator.admission = lambda: 'App maintenance or shutdown'
    job = creator.enqueue(RenderInput(request_id='5' * 32, reel=reel, kind='preview'))
    creator.store.update(job['id'], requeues=MAX_REQUEUES)
    creator._render(creator.store.claim())
    job = creator.store.job(job['id'])
    assert job['state'] == 'interrupted' and 'Retry' in job['error']
    assert creator.retry(job['id'])['requeues'] == 0


def test_cancelled_while_pressured_is_not_requeued(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    job = creator.enqueue(RenderInput(request_id='6' * 32, reel=reel, kind='preview'))
    claimed = creator.store.claim()
    creator.store.cancel(job['id'])
    creator.admission = lambda: 'Waiting for available CPU'
    creator._render(claimed)
    assert creator.store.job(job['id'])['state'] == 'cancelled'


def test_scene_preview_is_available_while_a_video_renders(creator, reel):
    with creator.render_lock:  # held by the worker for a whole render
        assert creator.render_poster(reel, 1)[:2] == b'\xff\xd8'


def test_missing_asset_is_reported(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    reel.scenes[0].image_id = 'f' * 32
    with pytest.raises(ValueError, match='missing'):
        creator.enqueue(RenderInput(request_id='3' * 32, reel=reel))


def test_imports_normalize_images_and_find_focus(creator):
    asset = creator.import_asset(image_bytes((400, 300)), 'x.png', 'image')
    assert asset['focus']['x'] == .5 and asset['width'] == 400
    with pytest.raises(ValueError):
        creator.import_asset(b'not an image', 'x.png', 'image')
    with pytest.raises(ValueError):
        creator.import_asset(image_bytes(), 'x.png', 'audio')


# --- HTTP -----------------------------------------------------------------

@pytest.fixture
def client(creator, monkeypatch):
    monkeypatch.setattr(router, 'get_service', lambda: creator)
    app = FastAPI()
    app.include_router(router.router)
    return TestClient(app)


def test_article_link_survives_draft_saves_and_goes_with_the_draft(client, creator, reel):
    draft = 'a' * 32
    link = dict(connection_id='b' * 32, url='https://news.example/story', source_title='Title', source_text='Text',
                article=dict(id='7', title='Edited title', content='Text', slug='story', tags='news'))
    assert client.get(f'/api/reel-creator/drafts/{draft}/article').json() is None
    assert client.put(f'/api/reel-creator/drafts/{draft}/article', json=link).status_code == 200
    creator.store.save_draft(draft, 0, dict(reel=reel.model_dump(), caption=''))
    saved = client.get(f'/api/reel-creator/drafts/{draft}/article').json()
    assert saved['article']['id'] == '7' and saved['article']['slug'] == 'story' and saved['url'] == link['url']
    assert client.put(f'/api/reel-creator/drafts/{draft}/article', json={**link, 'connection_id': 'nope'}).status_code == 422
    creator.store.delete_draft(draft)
    assert client.get(f'/api/reel-creator/drafts/{draft}/article').json() is None


def test_api_poster_and_validation_errors(client, reel):
    response = client.post('/api/reel-creator/poster?scene=0', json=reel.model_dump())
    assert response.status_code == 200 and response.headers['content-type'] == 'image/jpeg'
    assert Image.open(io.BytesIO(response.content)).size == (540, 960)
    assert client.post('/api/reel-creator/poster?scene=1', json=reel.model_dump()).status_code == 200
    reel.scenes[0].headline = 'W' * 110
    assert 'Scene 1' in client.post('/api/reel-creator/poster', json=reel.model_dump()).json()['detail']
    assert client.post('/api/reel-creator/assets/audio', files={'file': ('a.mp3', b'x')}).status_code == 400


def test_api_draft_roundtrip_and_conflict(client, reel):
    body = dict(revision=0, reel=reel.model_dump(), caption='c', goal='readmore', comment='Read it:\nhttps://example.com',
                source_text=ARTICLE, source_url='https://example.com/story', source_title='Flood plan', source_publisher='City Wire')
    assert client.put(f'/api/reel-creator/drafts/{"b" * 32}', json=body).json()['revision'] == 1
    assert client.put(f'/api/reel-creator/drafts/{"b" * 32}', json=body).status_code == 409
    saved = client.get('/api/reel-creator/drafts').json()[0]
    assert saved['reel']['look'] == 'politics' and saved['goal'] == 'readmore' and saved['comment'].endswith('example.com')
    assert saved['source_title'] == 'Flood plan' and saved['source_publisher'] == 'City Wire'
    assert client.delete(f'/api/reel-creator/drafts/{"b" * 32}').status_code == 200
    assert client.get('/api/reel-creator/drafts').json() == []


# --- layouts and ratios ---------------------------------------------------

def rows_with_ink(frame, background):
    """Vertical extent of everything that differs from a flat background color."""
    width, height = frame.size
    pixels = frame.load()
    rows = [y for y in range(height) if any(pixels[x, y] != background for x in range(0, width, 3))]
    return rows[0], rows[-1]


def test_each_look_has_its_own_layout(creator, reel):
    """Same text, same photo: the compositions must differ in structure, not only color."""
    reel.scenes = reel.scenes[:1]
    images, logo, _ = creator.validate_assets(reel)
    plans = {}
    for look in TEXT_LOOKS:
        reel.look = look
        plans[look] = Plan(reel, 360, images, logo)
    assert set(LOOKS) == {'politics', 'editorial', 'breaking_card', 'poster', 'image'}
    politics, editorial, card, poster = plans['politics'], plans['editorial'], plans['breaking_card'], plans['poster']
    x0, y0, rw, rh, _ = poster.rect                                                               # a card inside the frame
    assert x0 > 0 and y0 > 0 and x0 + rw < poster.W and y0 + rh < poster.H
    assert any(e.role == 'label' for e in poster.scene_elements[0])
    assert card.rect[1] == 0 and card.page == (0, 0, 0)                                          # photo fading into black
    assert any(e.rule for e in card.scene_elements[0]) and any(e.role == 'label' for e in card.scene_elements[0])
    assert politics.rect[1] == 0 and politics.rect[3] < politics.H * .6 and politics.page    # photo above a solid panel
    assert editorial.page and editorial.rect[1] > editorial.H * .4 and editorial.rect[3] < editorial.H * .6   # photo across the bottom
    assert min(e.y for e in editorial.scene_elements[0]) < editorial.rect[1]                     # headline above the photo
    assert not any(e.anim == 'marquee' for p in plans.values() for e in p.global_elements)       # no ticker
    frames = {look: plans[look].frame(plans[look].settled(0)).tobytes() for look in TEXT_LOOKS}
    assert len(set(frames.values())) == len(TEXT_LOOKS)


@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_layout_adapts_to_ratio_and_keeps_text_inside_the_safe_area(look, creator, reel):
    reel.look = look
    images, logo, _ = creator.validate_assets(reel)
    for ratio, bottom_margin in (('9:16', 380), ('4:5', 100), ('2:3', 100)):
        reel.ratio = ratio
        plan = Plan(reel, 360, images, logo)
        limit = plan.px(plan.DH - bottom_margin)
        for element in plan.scene_elements[0]:
            assert element.y + element.tile.height <= limit + plan.px(30), (look, ratio)  # glyph tails may dip a little
    reel.ratio = '9:16'
    portrait = Plan(reel, 360, images, logo)
    reel.ratio = '4:5'
    feed = Plan(reel, 360, images, logo)
    assert feed.H < portrait.H and feed.W == portrait.W


@pytest.mark.parametrize('ratio', ['9:16', '4:5'])
@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_longest_allowed_text_fits_every_look_and_ratio(look, ratio):
    value = Reel(look=look, ratio=ratio, tag='BREAKING NEWS', source='A long publisher name here', brand='Brand',
                 scenes=[Scene(headline=('Headline words ' * 8)[:120].strip(), detail=('detail words ' * 13)[:160].strip())])
    Plan(value, 360, {}, None)


@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_text_runs_the_full_width_with_even_margins(look, creator, reel):
    """Text keeps the same small margin on both sides on every ratio, 9:16 included."""
    reel.look = look
    images, logo, _ = creator.validate_assets(reel)
    for ratio, right in (('9:16', 64), ('4:5', 64)):
        reel.ratio = ratio
        plan = Plan(reel, 1080, images, logo)
        for element in plan.scene_elements[0]:
            if element.tile.width < plan.W * .95:          # full-width straps are backgrounds, not text
                assert element.x + element.tile.width <= plan.W - right + 10, (look, ratio)


def test_each_look_sets_its_own_display_face():
    from backend.services.reel_creator.renderer import TYPE
    from backend.services.reel_creator.typeset import FACES, FONTS
    assert {TYPE[look]['head'][0] for look in LOOKS} == {'condensed', 'serif', 'display'}
    assert set(TYPE) == set(LOOKS)
    assert all((FONTS / name).is_file() for name in FACES.values())
    for look in LOOKS:
        assert TYPE[look]['detail'][2] >= 34                # the smallest detail text stays readable on a phone


def test_display_face_hands_missing_characters_to_noto():
    from backend.services.reel_creator.typeset import resolve
    assert resolve('Council vote', 'display') == 'display'
    assert resolve('λ council', 'display') == 'bold' and resolve('Ŧ', 'serif-italic') == 'regular'
    Plan(Reel(look='hot', scenes=[Scene(headline='λ is drawn in Noto')]), 360, {}, None).frame(1)


@pytest.mark.parametrize('look', ['politics', 'editorial'])
def test_photo_keeps_its_usual_share_whatever_the_text(look):
    value = Reel(look=look, scenes=[Scene(headline='Vote passes', backdrop='#334455'),   # a color keeps the photo frame
                                   Scene(headline='Council approves a flood relief plan for three provinces after a long debate',
                                         detail='Payments begin next week after the cabinet signs the order, officials said.', backdrop='#334455')])
    plan = Plan(value, 1080, {}, None)
    short, long = plan.rects
    assert short[3] == long[3] == pytest.approx(plan.H * .55, abs=2)  # 55% of the frame; the text fits the rest
    assert plan.rect == short                                # the opening card's frame


def test_blur_fill_shows_the_whole_photo(creator):
    wide = io.BytesIO()
    photo = Image.new('RGB', (1600, 900), (40, 40, 40))
    photo.paste((255, 0, 0), (0, 0, 120, 900))               # red left edge
    photo.paste((0, 0, 255), (1480, 0, 1600, 900))           # blue right edge
    photo.save(wide, 'PNG')
    asset = creator.import_asset(wide.getvalue(), 'wide.png', 'image')
    images = {asset['id']: creator.asset_path(asset['id'], 'image')}

    def edges(fit):
        value = Reel(look='politics', motion='none', scenes=[Scene(headline='Vote', image_id=asset['id'], fit=fit)])
        frame = Plan(value, 360, images, None).background(0, 1)
        colors = {frame.getpixel((x, y)) for x in range(frame.width) for y in range(0, frame.height, 8)}
        return any(r > 200 and g < 60 and b < 60 for r, g, b in colors), any(b > 200 and r < 60 and g < 60 for r, g, b in colors)
    assert edges('cover') == (False, False)                  # a 16:9 photo loses both sides in the photo panel
    assert edges('blur') == (True, True)                     # blur fill keeps the whole width
    with pytest.raises(ValidationError):
        Scene(fit='stretch')


def test_feed_ratio_renders_a_verified_4_5_video(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    reel.ratio = '4:5'
    creator.start()
    job = creator.enqueue(RenderInput(request_id='4' * 32, reel=reel, kind='preview'))
    job = wait(creator, job['id'])
    assert job['state'] == 'completed', job['error']
    probe = __import__('subprocess').run(['ffprobe', '-v', 'error', '-select_streams', 'v', '-show_entries', 'stream=width,height',
                                          '-of', 'csv=p=0', str(creator.output_path(job))], capture_output=True, text=True)
    assert probe.stdout.strip() == '540,676'


# --- music ----------------------------------------------------------------

def wav_bytes(seconds=1):
    import wave
    data = io.BytesIO()
    with wave.open(data, 'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
        out.writeframes(b'\x00\x01' * 8000 * seconds)
    return data.getvalue()


def test_music_options_resolve_to_tracks(creator, reel):
    from backend.services.reel_creator.audio_presets import PRESETS
    assert Reel(look='politics').music_preset == LOOKS['politics']['music']            # auto follows the look
    assert Reel(music='off').music_preset is None
    assert Reel(music=next(iter(PRESETS))).music_preset == next(iter(PRESETS))
    assert creator.validate_assets(reel.model_copy(update=dict(music='off')))[2] is None
    assert creator.validate_assets(reel)[2].suffix == '.wav'


def test_uploaded_music_is_checked_then_used(creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    asset = creator.import_asset(wav_bytes(), 'theme.wav', 'audio')
    assert asset['kind'] == 'audio' and asset['duration'] == 1
    with pytest.raises(ValueError):
        creator.import_asset(b'#EXTM3U\nhttp://evil.example/x', 'list.m3u', 'audio')
    with pytest.raises(ValueError, match='no audio|Choose'):
        creator.import_asset(image_bytes(), 'cover.png', 'audio')
    reel.music, reel.music_id = 'custom', asset['id']
    assert creator.validate_assets(reel)[2].name == asset['filename']
    creator.start()
    job = wait(creator, creator.enqueue(RenderInput(request_id='5' * 32, reel=reel, kind='preview'))['id'])
    assert job['state'] == 'completed', job['error']  # a 1 second clip loops under the reel


def test_music_endpoints(client):
    tracks = client.get('/api/reel-creator/capabilities').json()['music']
    assert len(tracks) == 4 and {'id', 'name', 'description', 'duration'} <= set(tracks[0])
    assert client.get(f'/api/reel-creator/music/{tracks[0]["id"]}/preview').headers['content-type'] == 'audio/wav'
    assert client.get('/api/reel-creator/music/unknown/preview').status_code == 400
    assert client.get('/api/reel-creator/capabilities').json()['ratios'] == ['9:16', '4:5', '2:3']


# --- scene count follows photos -------------------------------------------

def test_writer_writes_one_scene_per_photo():
    def provider(r):
        return copy(scenes=[dict(headline=['Vote passes', 'Plan covers provinces', 'Payments soon', 'Cabinet signs order', 'Relief for floods'][i], source_quote='voted 7 to 2 on Tuesday to approve a new flood relief plan')
                            for i in range(5)])
    assert len(write_reel(request(scenes=4), provider=provider)['scenes']) == 4
    assert len(write_reel(request(scenes=1), provider=provider)['scenes']) == 1
    assert len(write_reel(request(), provider=lambda r: copy())['scenes']) == 1     # a new reel is one card
    with pytest.raises(ValueError, match='grounded'):
        write_reel(request(scenes=6), provider=provider)                           # model returned too few



def test_a_new_reel_is_one_card_with_no_end_card():
    seen = []

    def provider(r):
        seen.append(r.provider_context())
        return copy(end_card=dict(headline='What do you think?'))
    result = write_reel(request(look='politics'), provider=provider)
    assert len(result['scenes']) == 1 and result['end'] is None and seen[0]['scene_count'] == 1


def test_writer_adds_scenes_that_continue_an_existing_reel():
    seen = []

    def provider(r):
        seen.append(r.provider_context())
        return copy(scenes=[dict(headline='Payments start next week', source_quote='payments will begin next week')])
    result = write_reel(request(scenes=1, existing=['Council backs flood relief plan']), provider=provider)
    assert [s['headline'] for s in result['scenes']] == ['Payments start next week']
    assert seen[0]['existing_headlines'] == ['Council backs flood relief plan'] and seen[0]['scene_count'] == 1


# --- politics look, motion, cover image, brand line -------------------------

def test_old_story_drafts_open_as_politics():
    assert Reel.model_validate({'look': 'story'}).look == 'politics'
    assert LOOKS['politics']['tag'] == 'BREAKING NEWS' and 'story' not in LOOKS


def test_photo_zoom_follows_the_motion_setting(creator, reel):
    reel.scenes = reel.scenes[:1]
    images, logo, _ = creator.validate_assets(reel)
    first_vs_last = {}
    for motion in ('zoom_in', 'zoom_out', 'none', 'auto'):
        reel.motion = motion
        plan = Plan(reel, 360, images, logo)
        # A photo with a hard edge shows scale: compare early and late background frames.
        early, late = plan.background(0, 0), plan.background(0, plan.lengths[0])
        first_vs_last[motion] = early.tobytes() != late.tobytes()
    assert first_vs_last == {'zoom_in': True, 'zoom_out': True, 'none': False, 'auto': True}
    zoom_in = Plan(reel.model_copy(update=dict(motion='zoom_in')), 360, images, logo)   # a Plan reads its reel live
    zoom_out = Plan(reel.model_copy(update=dict(motion='zoom_out')), 360, images, logo)
    assert zoom_in.background(0, 0).tobytes() == zoom_out.background(0, zoom_out.lengths[0]).tobytes()


def test_brand_is_one_wide_line(creator, reel):
    reel.brand = 'A very long news organisation name that keeps going well past the edge of the screen'
    images, logo, _ = creator.validate_assets(reel)
    long = next(e for e in Plan(reel, 1080, images, logo).global_elements if e.anim == 'rise')
    assert long.x + long.tile.width <= 1080 - 56 * 1080 // 1080 + 8                 # one line that stops at the margin
    reel.look, reel.brand = 'editorial', 'Short name'
    short = next(e for e in Plan(reel, 1080, images, logo).global_elements if e.anim == 'rise')
    assert short.tile.height > long.tile.height * .95                  # short names get the larger type
    assert short.tile.width < 700


def test_finished_video_has_a_cover_from_the_complete_first_frame(creator, reel):
    import subprocess
    from backend.services.reel_creator.reel import RenderInput
    from backend.services.reel_creator.service import tool
    creator.start()
    job = wait(creator, creator.enqueue(RenderInput(request_id='6' * 32, reel=reel, kind='final'))['id'])
    assert job['state'] == 'completed', job['error']
    cover = Image.open(creator.job_thumbnail_path(job))
    assert cover.size == (1080, 1920) and job['output']['thumbnail'].endswith('.jpg')
    out = job['output']
    assert (out['width'], out['height']) == (1080, 1920) and abs(out['seconds'] - reel.duration) < .1 and out['size_bytes'] > 0
    plan = Plan(reel, 1080, *creator.validate_assets(reel)[:2], fps=30)
    expected = plan.frame(0).convert('RGB')
    diff = sum(abs(a - b) for a, b in zip(cover.convert('RGB').resize((54, 96)).tobytes(), expected.resize((54, 96)).tobytes()))
    assert diff / (54 * 96 * 3) < 3                                      # same picture, JPEG noise aside
    decoded = subprocess.run([tool('ffmpeg'), '-v', 'error', '-i', str(creator.output_path(job)),
                              '-frames:v', '1', '-threads', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'],
                             capture_output=True, check=True, timeout=30)
    first = Image.open(io.BytesIO(decoded.stdout)).convert('RGB').resize((54, 96))
    diff = sum(abs(a - b) for a, b in zip(first.tobytes(), expected.resize((54, 96)).tobytes()))
    assert diff / (54 * 96 * 3) < 5  # the encoded video starts with the same readable card


def test_cover_endpoint(client, creator, reel):
    from backend.services.reel_creator.reel import RenderInput
    creator.start()
    job = wait(creator, creator.enqueue(RenderInput(request_id='7' * 32, reel=reel, kind='preview'))['id'])
    assert client.get(f'/api/reel-creator/jobs/{job["id"]}/thumbnail').headers['content-type'] == 'image/jpeg'
    assert client.get(f'/api/reel-creator/jobs/{"0" * 32}/thumbnail').status_code == 404


def test_editorial_deck_is_serif_and_falls_back_for_glyphs_the_serif_lacks(creator):
    from backend.services.reel_creator.typeset import serif_ok
    assert serif_ok('Officials say payments begin next week.') and not serif_ok('Ŧ')
    value = Reel(look='editorial', scenes=[Scene(headline='Headline', detail='Ŧ is not in the serif face')])
    Plan(value, 360, {}, None).frame(2)                      # the deck renders in the sans face rather than failing


def test_unsupported_scripts_are_reported_not_drawn_as_boxes():
    with pytest.raises(ValueError, match='cannot display'):
        Plan(Reel(scenes=[Scene(headline='ព័ត៌មាន')]), 360, {}, None)


# --- goals: engage vs read more -----------------------------------------------

def test_goal_reaches_the_ai_and_defaults_to_engage():
    seen = []

    def provider(r):
        seen.append(r.provider_context())
        return copy()
    write_reel(request(), provider=provider)
    write_reel(request(goal='readmore'), provider=provider)
    assert [c['goal'] for c in seen] == ['engage', 'readmore']
    from backend.services.reel_creator.writer import SYSTEM
    assert 'engage:' in SYSTEM and 'readmore:' in SYSTEM and 'engagement\n  bait' in SYSTEM


def test_read_more_puts_the_link_in_a_first_comment_never_in_the_caption():
    lead = dict(comment_lead='Read what officials said about who qualifies:')
    result = write_reel(request(goal='readmore', caption=True), provider=lambda r: copy(**lead))
    assert result['comment'] == 'Read what officials said about who qualifies:\nhttps://example.com/story'
    assert 'http' not in result['caption'] and 'first comment' in result['caption'].lower()
    # A caption that already points to the comment is left alone.
    pointed = write_reel(request(goal='readmore', caption=True), provider=lambda r: copy(post_caption='Flood relief is coming. Details are in the comments.'))
    assert pointed['caption'].lower().count('comment') == 1
    # Pasted text has no link: the comment still leads the reader, and the user adds the link.
    no_url = request(goal='readmore', caption=True)
    no_url.source_url = ''
    assert write_reel(no_url, provider=lambda r: copy(**lead))['comment'] == lead['comment_lead']
    assert write_reel(no_url, provider=lambda r: copy())['comment'] == 'Read the full story:'


def test_engage_captions_do_not_link_or_send_readers_elsewhere():
    result = write_reel(request(goal='engage', caption=True), provider=lambda r: copy(comment_lead='ignored'))
    assert result['comment'] == '' and 'first comment' not in result['caption'].lower()


def test_comment_lead_cannot_smuggle_a_link():
    with pytest.raises(ValueError):
        write_reel(request(goal='readmore', caption=True), provider=lambda r: copy(comment_lead='More at https://evil.example'))


def test_no_comment_without_a_caption_request():
    assert write_reel(request(goal='readmore'), provider=lambda r: copy(comment_lead='Read more:'))['comment'] == ''


# --- scene kinds: stat, quote, end card, highlights ---------------------------

QUOTED = ARTICLE + ' "Families cannot wait another month for help," said Mayor Lina Chhay.'


def quoted_request(**extra):
    return WriteRequest(api_key='k', model='gemini-test', text=QUOTED, publisher='City Wire', **extra)


def test_writer_keeps_grounded_stats_quotes_and_end_card():
    scenes = [dict(headline='Council backs flood relief plan', source_quote='voted 7 to 2 on Tuesday', highlight='flood relief'),
              dict(kind='stat', stat='7 to 2', headline='Council vote on the plan', source_quote='voted 7 to 2 on Tuesday'),
              dict(kind='quote', headline='“Families cannot wait another month for help”', attribution='Mayor Lina Chhay',
                   source_quote='Families cannot wait another month for help', highlight='another month')]
    end = dict(headline='Should relief come before repairs?', highlight='before repairs')
    result = write_reel(quoted_request(scenes=3), provider=lambda r: copy(scenes=scenes, end_card=end))
    kinds = [(s['kind'], s['stat'], s['attribution']) for s in result['scenes']]
    assert kinds == [('story', '', ''), ('stat', '7 to 2', ''), ('quote', '', 'Mayor Lina Chhay')]
    assert result['scenes'][2]['headline'] == 'Families cannot wait another month for help'   # marks stripped, words verbatim
    assert result['scenes'][0]['highlight'] == 'flood relief' and result['scenes'][2]['highlight'] == 'another month'
    assert result['end'] == dict(headline='Should relief come before repairs?', detail='', highlight='before repairs')


def test_writer_turns_unsupported_stats_and_quotes_into_stories():
    scenes = [dict(kind='stat', stat='7 to 2', headline='Hook stays a story', source_quote='voted 7 to 2 on Tuesday'),
              dict(kind='quote', headline='Families need help now', attribution='Mayor Lina Chhay', source_quote='voted 7 to 2 on Tuesday'),
              dict(kind='quote', headline='Families cannot wait another month for help', attribution='Governor Sok Dara',
                   source_quote='voted 7 to 2 on Tuesday'),
              dict(kind='stat', stat='many', headline='Many provinces covered', source_quote='covering three provinces',
                   highlight='nowhere in headline')]
    result = write_reel(quoted_request(scenes=4), provider=lambda r: copy(scenes=scenes))
    assert [s['kind'] for s in result['scenes']] == ['story'] * 4         # hook, paraphrase, unnamed speaker, no figure
    assert all(not s['stat'] and not s['attribution'] for s in result['scenes'])
    assert result['scenes'][3]['highlight'] == '' and result['end'] is None
    whole = write_reel(quoted_request(), provider=lambda r: copy(scenes=[dict(headline='Council backs plan', highlight='Council backs plan',
                                                                              source_quote='voted 7 to 2 on Tuesday')]))
    assert whole['scenes'][0]['highlight'] == ''                           # never the whole headline


def test_writer_rejects_invented_figures_and_links_in_new_fields():
    stat = [dict(headline='Council backs plan', source_quote='voted 7 to 2 on Tuesday'),
            dict(kind='stat', stat='99%', headline='Support for the plan', source_quote='voted 7 to 2 on Tuesday')]
    with pytest.raises(ValueError, match='grounded'):
        write_reel(request(scenes=2), provider=lambda r: copy(scenes=stat))
    with pytest.raises(ValueError, match='grounded'):
        write_reel(request(scenes=2), provider=lambda r: copy(end_card=dict(headline='See www.example.com for more')))


def test_writer_adds_no_end_card_when_extending_a_reel():
    result = write_reel(request(scenes=1, existing=['Council backs flood relief plan']),
                        provider=lambda r: copy(scenes=[dict(headline='Payments start next week', source_quote='payments will begin next week')],
                                                end_card=dict(headline='What do you think?')))
    assert result['end'] is None


def test_scene_kinds_validate_and_count_toward_reading_time():
    with pytest.raises(ValidationError):
        Scene(kind='poll')
    assert Scene(kind='quote', headline='a b', attribution='c d e').length() > Scene(headline='a b').length()
    assert Scene(kind='quote', headline='Words', attribution='Mayor').detail_text == '— Mayor'
    assert Scene(kind='stat', stat='7-2').lead == '7-2' and Scene(kind='story', stat='7-2').lead == ''
    assert Scene(kind='end', headline='Agree?').lead == '?' and Scene(kind='end', headline='Full story below').lead == '→'


def test_highlight_spans_whole_words_across_wrapped_lines():
    from backend.services.reel_creator.reel import highlight_span
    assert highlight_span('Council approves  flood relief', 'FLOOD relief') == (17, 29)
    assert highlight_span('The vote was 72 to 2', '2') == (19, 20)                  # not the 2 inside 72
    assert highlight_span('Council approves', 'approve') is None
    plan = Plan(Reel(look='editorial', scenes=[Scene(headline='Council approves flood relief for three provinces',
                                                 highlight='flood relief for three')]), 360, {}, None)
    plan._scene = plan.reel.scenes[0]
    marked = plan._highlights(['Council approves flood', 'relief for three', 'provinces'])
    assert marked == [[(17, 22)], [(0, 16)], None]
    plan = Plan(Reel(look='breaking_card', scenes=[Scene(headline='Paper straws stayed while a forest went for a data center',
                                                     highlight='paper straws | a forest | missing')]), 360, {}, None)
    plan._scene = plan.reel.scenes[0]
    assert plan._highlights(['PAPER STRAWS STAYED WHILE A', 'FOREST WENT']) == [[(0, 12), (26, 27)], [(0, 6)]]


def test_highlight_takes_up_to_three_phrases():
    assert Scene(headline='a b c', highlight='a|b').highlight == 'a | b'
    with pytest.raises(ValueError, match='three'):
        Scene(headline='a b c d', highlight='a | b | c | d')


@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_stat_quote_and_end_scenes_render_in_every_look(look):
    value = Reel(look=look, scenes=[
        Scene(headline='Council approves flood relief', highlight='flood relief'),
        Scene(kind='stat', stat='7-2', headline='Council vote on the plan'),
        Scene(kind='quote', headline='Families cannot wait another month', attribution='Mayor Lina Chhay'),
        Scene(kind='end', headline='Should relief come before repairs?')])
    plan = Plan(value, 360, {}, None)
    for index in range(4):
        plan.frame(plan.settled(index))
    elements = plan.scene_elements[1]
    figure = max((e for e in elements if e.anim == 'pop'), key=lambda e: e.tile.height)
    lines = [e for e in elements if e.anim in ('rise', 'fade', 'words') and plan.px(20) < e.tile.width < plan.W * .95]   # headline lines, not straps
    assert figure.tile.height > max(e.tile.height for e in lines)               # the figure is the biggest type on the card
    highlighted = Plan(value, 360, {}, None).frame(plan.settled(0)).tobytes()
    plain = Plan(value.model_copy(update=dict(scenes=[value.scenes[0].model_copy(update=dict(highlight=''))])), 360, {}, None)
    assert plain.frame(plain.settled(0)).tobytes() != highlighted


def test_highlight_missing_from_the_headline_is_ignored():
    with_missing = Plan(Reel(scenes=[Scene(headline='Council approves plan', highlight='not there')]), 360, {}, None)
    without = Plan(Reel(scenes=[Scene(headline='Council approves plan')]), 360, {}, None)
    assert with_missing.frame(1).tobytes() == without.frame(1).tobytes()


def test_an_end_card_without_a_photo_is_the_page_itself():
    plan = Plan(Reel(look='editorial', scenes=[Scene(headline='Vote passes', backdrop='#334455'), Scene(kind='end', headline='Agree?')]), 360, {}, None)
    assert plan.rects[1][3] == 0 and plan.rects[0][3] > 0
    assert plan.background(1, 1).getpixel((180, 300)) == plan.page


def test_a_figure_too_wide_for_the_card_is_reported():
    with pytest.raises(ValueError, match='figure is too wide'):
        Plan(Reel(scenes=[Scene(kind='stat', stat='W' * 24, headline='Label')]), 360, {}, None)


def test_gemini_is_asked_for_scene_kinds_highlights_and_the_end_card():
    """Gemini skips optional schema fields; these must be required in what it receives, while the parser keeps defaults."""
    from backend.services.reel_creator.writer import ReelCopy
    schema = ReelCopy.model_json_schema()
    assert 'end_card' in schema['required']
    assert {'kind', 'stat', 'attribution', 'highlight'} <= set(schema['$defs']['SceneCopy']['required'])
    assert ReelCopy.model_validate(dict(scenes=[dict(headline='Vote passes', source_quote='voted 7 to 2 on Tuesday')])).end_card is None


def test_writer_takes_only_the_remaining_looks():
    assert WriteRequest(api_key='test', model='gemini-test', text=ARTICLE, look='editorial').look == 'editorial'
    with pytest.raises(ValidationError):
        WriteRequest(api_key='test', model='gemini-test', text=ARTICLE, look='pop_art')


# --- advanced mode --------------------------------------------------------

def styled(reel, style=None, scenes=None):
    """The reel validated again with advanced settings: per-scene dicts are merged into the scenes by index."""
    value = reel.model_dump()
    if style is not None:
        value['style'] = style
    for index, changes in (scenes or {}).items():
        value['scenes'][index].update(changes)
    return Reel.model_validate(value)


def test_styles_validate_and_merge_scene_over_reel():
    from backend.services.reel_creator.reel import ElementStyle
    value = Reel(style={'headline': {'color': '#FFEE00', 'font': 'serif'}},
                 scenes=[Scene(headline='A', style={'headline': {'color': '#222222', 'hidden': False}})])
    merged = value.scenes[0].style_for(value.style, 'headline')
    assert (merged.color, merged.font, merged.hidden) == ('#222222', 'serif', False)
    assert value.style['headline'].color == '#ffee00'
    assert value.scenes[0].style_for(value.style, 'detail') is None
    for bad in ({'scale': 2}, {'color': 'red'}, {'font': 'comic'}, {'animation': 'marquee'}, {'shadow': True}):
        with pytest.raises(ValidationError):
            Reel(style={'headline': bad})
    with pytest.raises(ValidationError):
        Reel(style={'footer': ElementStyle()})
    with pytest.raises(ValidationError):
        Scene(transition='spin')


@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_empty_styles_draw_exactly_the_simple_reel(look, creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    reel.look = look
    plain = Plan(reel, 360, images, logo)
    styled = Plan(reel.model_copy(update=dict(style={'headline': {}}, scenes=[s.model_copy(update=dict(style={'detail': {}})) for s in reel.scenes])), 360, images, logo)
    for t in (.5, 1.5, 3.5):
        assert plain.frame(t).tobytes() == styled.frame(t).tobytes(), (look, t)


@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_every_look_tags_its_text_by_role(look, creator, reel):
    reel.look = look
    reel.scenes[1] = Scene(kind='stat', stat='7-2', headline='Council vote', detail='Two members against.')
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(reel, 360, images, logo)
    roles = {e.role for e in plan.scene_elements[0]}
    assert 'headline' in roles and 'detail' not in roles  # every look is headline only
    assert 'lead' in {e.role for e in plan.scene_elements[1]}
    roles = {e.role for e in plan.global_elements}
    assert 'brand' in roles


def test_hidden_roles_are_not_drawn_and_give_their_room_back(creator, reel):
    reel.look = 'politics'
    reel.scenes[0].headline = 'Officials said payments will begin next week once the cabinet signs the order.'
    images, logo, _ = creator.validate_assets(reel)
    plain = Plan(reel, 1080, images, logo)
    hidden = Plan(styled(reel, {'brand': {'hidden': True}, 'label': {'hidden': True}}, {0: {'style': {'detail': {'hidden': True}}}}), 1080, images, logo)
    assert not {'detail', 'label'} & {e.role for e in hidden.scene_elements[0]}
    assert 'brand' not in {e.role for e in hidden.global_elements}
    size = lambda p: max(e.source[1] for e in p.scene_elements[0] if e.role == 'headline')
    assert size(hidden) > size(plain) and hidden.rects[0][3] == plain.rects[0][3]  # the photo keeps 55%; the headline grows


def test_scene_shows_what_the_reel_hides(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(styled(reel, {'headline': {'hidden': True}}, {1: {'style': {'headline': {'hidden': False}}}}), 360, images, logo)
    assert not any(e.role == 'headline' for e in plan.scene_elements[0])
    assert any(e.role == 'headline' for e in plan.scene_elements[1])


def test_font_color_size_and_line_box_change_the_headline(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    plain = Plan(reel, 1080, images, logo)
    boxed = Plan(styled(reel, {'headline': {'font': 'serif', 'scale': .8, 'color': '#ffee00', 'background': '#1e3a8a'}}), 1080, images, logo)
    assert boxed.type['head'] == plain.type['head']              # the identity row is back on the look's type
    first = lambda plan: next(e for e in plan.scene_elements[0] if e.role == 'headline')
    line = first(boxed)
    pixels = {line.tile.getpixel((x, line.tile.height // 2))[:3] for x in range(0, line.tile.width, 4)}
    assert (30, 58, 138) in pixels and (255, 238, 0) in pixels   # the box, and the text drawn over it
    assert line.x < first(plain).x                                 # the box reaches left; the letters stay on the margin


def test_entrance_override_keeps_the_look_timing(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    plain = Plan(reel, 360, images, logo)
    plan = Plan(styled(reel, {'headline': {'animation': 'none'}}), 360, images, logo)
    lines = [e for e in plan.scene_elements[1] if e.role == 'headline']
    look = [e for e in plain.scene_elements[1] if e.role == 'headline']
    assert lines and all(e.anim == 'none' for e in lines)
    assert [(e.start, e.dur) for e in lines] == [(e.start, e.dur) for e in look]


def test_retired_entrance_timing_in_older_drafts_is_ignored():
    value = Reel(style={'headline': {'delay': 2.5, 'duration': 1, 'color': '#ffee00'}})
    assert value.model_dump()['style'] == {'headline': {'color': '#ffee00'}}


def test_scene_transition_motion_shade_and_backdrop(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    reel.scenes[1] = reel.scenes[1].model_copy(update=dict(transition='cut', backdrop='#7c2d12', shade=0, motion='none'))
    plan = Plan(reel, 360, images, logo)
    before_cut = plan.starts[1] - .05
    cut = plan._timeline_frame(before_cut)
    fade = Plan(reel.model_copy(update=dict(scenes=[reel.scenes[0], reel.scenes[1].model_copy(update=dict(transition=None))])), 360, images, logo)._timeline_frame(before_cut)
    assert cut.tobytes() != fade.tobytes()
    still = plan.background(1, 0), plan.background(1, 1.9)
    assert still[0].tobytes() == still[1].tobytes()                # motion: still
    assert still[0].getpixel((plan.W // 2, plan.H // 2)) == (124, 45, 18)  # backdrop, with no shade over it
    slide = Plan(reel.model_copy(update=dict(scenes=[reel.scenes[0], reel.scenes[1].model_copy(update=dict(transition='slide'))])), 360, images, logo)
    frame = slide._timeline_frame(plan.starts[1] - .1)
    assert frame.getpixel((plan.W - 2, plan.H // 2)) == (124, 45, 18) and frame.getpixel((2, plan.H // 2)) != (124, 45, 18)


def test_styled_draft_and_poster_roundtrip(client, reel):
    body = reel.model_dump()
    body['style'] = {'headline': {'color': '#ffee00'}}
    body['scenes'][0]['style'] = {'detail': {'hidden': True}}
    body['scenes'][1]['transition'] = 'slide'
    saved = client.put('/api/reel-creator/drafts/' + 'a' * 32, json=dict(revision=0, reel=body))
    assert saved.status_code == 200, saved.text
    assert saved.json()['reel']['style'] == {'headline': {'color': '#ffee00'}}   # unset fields are left out, not null
    assert saved.json()['reel']['scenes'][0]['style'] == {'detail': {'hidden': True}}
    assert client.post('/api/reel-creator/poster?scene=1', json=body).status_code == 200


@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_line_boxes_stay_inside_the_margins(look, creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    boxes = {'headline': {'background': '#1e3a8a'}, 'detail': {'background': '#000000'}}
    for ratio, right in (('9:16', 64), ('4:5', 64)):
        plan = Plan(styled(reel, boxes, {0: {}}).model_copy(update=dict(look=look, ratio=ratio)), 1080, images, logo)
        for element in plan.scene_elements[0]:
            if element.role in ('headline', 'detail') and element.tile.width < plan.W * .95:
                assert element.x + element.tile.width <= plan.W - right + 10, (look, ratio)


# --- advanced mode: preview selection and text position --------------------

@pytest.mark.parametrize('look', list(TEXT_LOOKS))
def test_layout_boxes_cover_what_the_preview_draws(look, creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    reel.look = look
    plan = Plan(reel, 540, images, logo)
    layout = plan.layout(0)
    boxes = {box['role']: box for box in layout['boxes']}
    assert 'headline' in boxes and 'detail' not in boxes
    for box in boxes.values():
        assert 0 <= box['x'] and 0 <= box['y'] and box['x'] + box['w'] <= 1.0001 and box['y'] + box['h'] <= 1.0001
    for element in plan.scene_elements[0]:
        if element.role == 'headline':
            b = boxes['headline']
            assert b['x'] * plan.W - 1 <= element.x and element.y >= b['y'] * plan.H - 1
    areas = [box['w'] * box['h'] for box in layout['boxes']]
    assert areas == sorted(areas, reverse=True)          # smaller boxes last, so they sit on top


def test_layout_leaves_out_hidden_elements(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    plan = Plan(styled(reel, {'brand': {'hidden': True}}), 540, images, logo)
    roles = {box['role'] for box in plan.layout(1)['boxes']}
    assert 'brand' not in roles and 'headline' in roles


def test_older_drafts_with_a_removed_look_open_as_editorial():
    old = Reel.model_validate({'look': 'breaking', 'live': True, 'scenes': [{'headline': 'Vote', 'text_position': .2}]})
    assert old.look == 'editorial' and 'text_position' not in old.scenes[0].model_dump()
    assert Reel.model_validate({'look': 'story'}).look == 'politics'      # renamed before
    assert Reel.model_validate({'look': 'politics'}).look == 'politics'


def test_api_layout(client, reel):
    response = client.post('/api/reel-creator/layout?scene=1', json=reel.model_dump())
    assert response.status_code == 200
    assert {'boxes', 'photo', 'photo_size', 'text_y'} == set(response.json())
    assert client.post('/api/reel-creator/layout?scene=5', json=reel.model_dump()).status_code == 400


# --- photo credits and house styles ---------------------------------------

@pytest.mark.parametrize('look', list(TEXT_LOOKS))
@pytest.mark.parametrize('ratio', ['9:16', '4:5'])
def test_photo_credit_sits_on_the_photo_clear_of_text_and_reels_buttons(look, ratio, creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    value = styled(reel, scenes={0: {'credit': 'Photo: AP / Jane Doe'}}).model_copy(update=dict(look=look, ratio=ratio))
    plan = Plan(value, 1080, images, logo)
    credit = [e for e in plan.scene_elements[0] if e.role == 'credit']
    assert len(credit) == 1
    tile, x, y = credit[0].tile, credit[0].x, credit[0].y
    assert x + tile.width <= plan.W - plan.px(plan.right) + plan.px(10)          # clear of the Reels buttons
    assert plan.px(plan.inset + 110) <= y and y + tile.height <= plan.px(plan.limit)
    rx, ry, rw, rh, _ = plan.rects[0]
    assert rx <= x and x + tile.width <= rx + rw and ry <= y and y + tile.height <= ry + rh   # on the photo
    for element in plan.scene_elements[0]:
        if element.role in ('headline', 'detail', 'lead'):                     # never over the words
            assert y + tile.height <= element.y or element.y + element.tile.height <= y or x >= element.x + element.tile.width, look


def test_photo_credit_needs_a_photo_and_can_be_styled(creator, reel):
    images, logo, _ = creator.validate_assets(reel)
    value = styled(reel, scenes={0: {'credit': 'Photo: AP'}, 1: {'credit': 'Handout'}})   # scene 2 has no photo
    plan = Plan(value, 360, images, logo)
    assert [e.role for e in plan.scene_elements[0]].count('credit') == 1
    assert 'credit' not in {e.role for e in plan.scene_elements[1]}
    assert 'credit' in {box['role'] for box in plan.layout(0)['boxes']}
    hidden = Plan(styled(value, {'credit': {'hidden': True}}), 360, images, logo)
    assert 'credit' not in {e.role for e in hidden.scene_elements[0]}
    with pytest.raises(ValidationError):
        Scene(credit='x' * 61)
    assert Scene(credit='  Photo:   AP ').credit == 'Photo: AP'


def test_house_styles_are_saved_validated_and_deleted(client):
    style = dict(id='c' * 32, name='  Our  breaking ', look='politics', tag='LIVE NOW', accent='#FF0000', ratio='4:5',
                 motion='none', show_progress=False, music='off', style={'headline': {'color': '#ffee00'}})
    saved = client.put(f'/api/reel-creator/house-styles/{"c" * 32}', json=style)
    assert saved.status_code == 200, saved.text
    assert saved.json() == [dict(style, name='Our breaking', accent='#ff0000')]
    assert client.get('/api/reel-creator/house-styles').json()[0]['style'] == {'headline': {'color': '#ffee00'}}
    clash = client.put(f'/api/reel-creator/house-styles/{"d" * 32}', json=dict(style, id='d' * 32, name='our BREAKING'))
    assert clash.status_code == 400 and 'already called' in clash.json()['detail']
    for bad in (dict(music='custom'), dict(accent='red'), dict(name=''), dict(look='nope'), dict(scenes=[])):
        assert client.put(f'/api/reel-creator/house-styles/{"e" * 32}', json={**style, 'id': 'e' * 32, 'name': 'Other', **bad}).status_code in (400, 422), bad
    assert client.put(f'/api/reel-creator/house-styles/{"f" * 32}', json=dict(style, name='Mismatch')).status_code == 400
    assert client.delete(f'/api/reel-creator/house-styles/{"c" * 32}').json() == []


def test_house_styles_are_limited(creator):
    from backend.services.reel_creator.reel import MAX_HOUSE_STYLES
    for k in range(MAX_HOUSE_STYLES):
        creator.store.save_house_style(dict(id=f'{k:032x}', name=f'Style {k}'), MAX_HOUSE_STYLES)
    with pytest.raises(ValueError, match='up to'):
        creator.store.save_house_style(dict(id='f' * 32, name='One more'), MAX_HOUSE_STYLES)
    creator.store.save_house_style(dict(id=f'{0:032x}', name='Renamed'), MAX_HOUSE_STYLES)      # replacing one is fine


@pytest.mark.parametrize('look', ['politics', 'editorial'])
def test_a_scene_without_a_photo_is_the_page_with_its_text_mid_frame(look):
    """No empty photo frame on page looks: the page fills the scene and the text moves toward the middle."""
    with_color = Plan(Reel(look=look, scenes=[Scene(headline='Government approves aid', detail='The money goes to housing.', backdrop='#334455')]), 360, {}, None)
    bare = Plan(Reel(look=look, scenes=[Scene(headline='Government approves aid', detail='The money goes to housing.')]), 360, {}, None)
    assert bare.rects[0][3] == 0 and with_color.rects[0][3] > 0
    assert bare.background(0, 1).getpixel((180, bare.H * 5 // 8)) == bare.page
    top = min(e.y for e in bare.scene_elements[0] if e.role == 'headline')
    assert bare.px(bare.inset + 200) < top < bare.px(bare.limit) * .6


# --- rewriting one scene ---------------------------------------------------

def rewrite(**extra):
    return request(**{'existing': ['Council backs flood relief plan'], 'position': 2, 'replacing': 'Payments start next week', **extra})


def test_rewriting_one_scene_returns_that_scene_only_in_the_kind_asked_for():
    asked = []
    stat = dict(kind='stat', stat='7-2', headline='Council vote on the plan', source_quote='voted 7 to 2 on Tuesday')
    result = write_reel(rewrite(rewrite='stat'), provider=lambda r: asked.append(r.provider_context()) or copy(scenes=[stat]))
    assert [(s['kind'], s['stat'], s['headline']) for s in result['scenes']] == [('stat', '7-2', 'Council vote on the plan')]
    assert result['hooks'] == [] and result['end'] is None and result['caption'] == ''
    context = asked[0]
    assert context['rewrite_kind'] == 'stat' and context['scene_count'] == 1 and context['rewrite_position'] == 2
    assert context['existing_headlines'] == ['Council backs flood relief plan'] and context['replacing'] == 'Payments start next week'


def test_a_rewrite_never_invents_a_quote_or_figure_the_article_lacks():
    calls = []
    with pytest.raises(ValueError, match='quotes no one directly'):   # no quotation marks at all: the AI is not asked
        write_reel(rewrite(rewrite='quote'), provider=lambda r: calls.append(1) or copy(scenes=[]))
    assert calls == []
    quoting = WriteRequest(api_key='k', model='gemini-test', text=ARTICLE + ' "We will review every claim quickly," the mayor said.', rewrite='quote', position=2)
    with pytest.raises(ValueError, match='no direct quote'):          # the model says there is none: asked once
        write_reel(quoting, provider=lambda r: calls.append(1) or copy(scenes=[]))
    assert len(calls) == 1
    paraphrase = dict(kind='quote', headline='We must help families now', attribution='Mayor Lina Chhay',
                      source_quote='voted 7 to 2 on Tuesday')
    with pytest.raises(ValueError, match='quotes no one directly'):          # words not in the article are not a quote
        write_reel(rewrite(rewrite='quote'), provider=lambda r: copy(scenes=[paraphrase]))
    with pytest.raises(ValueError, match='no clear figure'):
        write_reel(rewrite(rewrite='stat'), provider=lambda r: copy(scenes=[dict(kind='stat', stat='many', headline='Many provinces',
                                                                               source_quote='covering three provinces')]))


def test_the_first_scene_takes_the_type_chosen_for_it_and_an_end_card_can_be_rewritten():
    story = dict(headline='Flood relief approved', source_quote='voted 7 to 2 on Tuesday')
    assert write_reel(rewrite(rewrite='story', position=1), provider=lambda r: copy(scenes=[story]))['scenes'][0]['kind'] == 'story'
    stat = dict(kind='stat', stat='7-2', headline='Council vote on the plan', source_quote='voted 7 to 2 on Tuesday')
    assert write_reel(rewrite(rewrite='stat', position=1), provider=lambda r: copy(scenes=[stat]))['scenes'][0]['kind'] == 'stat'
    end = dict(headline='Should relief come first?', detail='', highlight='relief')
    result = write_reel(rewrite(rewrite='end'), provider=lambda r: copy(end_card=end))
    assert result['scenes'] == [] and result['end']['headline'] == 'Should relief come first?'
    with pytest.raises(ValueError):
        write_reel(rewrite(rewrite='end'), provider=lambda r: copy(end_card=None))


def test_reported_speech_never_becomes_a_quote_scene():
    text = ('Mayor Ana Teller said the Route 9 bridge would stay closed until engineers inspect it. '
            '"We will not take any chances with people\'s lives," Teller told reporters on Wednesday evening.')
    reported = dict(kind='quote', headline='the Route 9 bridge would stay closed until engineers inspect it',
                    attribution='Mayor Ana Teller', source_quote='the Route 9 bridge would stay closed')
    quoted = dict(kind='quote', headline="We will not take any chances with people's lives", attribution='Mayor Ana Teller',
                  source_quote='We will not take any chances')
    ask = lambda **extra: WriteRequest(api_key='k', model='gemini-test', text=text, **extra)
    with pytest.raises(ValueError, match='no direct quote'):
        write_reel(ask(rewrite='quote', position=2), provider=lambda r: copy(scenes=[reported]))
    assert write_reel(ask(rewrite='quote', position=2), provider=lambda r: copy(scenes=[quoted]))['scenes'][0]['kind'] == 'quote'
    story = dict(headline='Bridge stays shut for safety checks', source_quote='the Route 9 bridge would stay closed')
    written = write_reel(ask(scenes=2), provider=lambda r: copy(scenes=[story, reported]))
    assert [s['kind'] for s in written['scenes']] == ['story', 'story']     # creating a reel follows the same rule


def test_a_rewrite_that_repeats_another_scene_is_tried_again():
    answers = iter([copy(end_card=dict(headline='Council backs flood relief plan?', detail='', highlight='')),
                    copy(end_card=dict(headline='Should relief come first?', detail='', highlight=''))])
    result = write_reel(rewrite(rewrite='end'), provider=lambda r: next(answers))
    assert result['end']['headline'] == 'Should relief come first?'
    with pytest.raises(ValueError):
        write_reel(rewrite(rewrite='story'), provider=lambda r: copy(scenes=[dict(headline='Council backs flood relief plan',
                                                                                    source_quote='voted 7 to 2 on Tuesday')]))


def test_a_figure_can_be_a_number_the_article_spells_out():
    text = ('Officials said three provinces will share the relief money, and half of the families affected have already '
            'applied. A dozen schools remain closed while someone checks the buildings.')
    ask = lambda: WriteRequest(api_key='k', model='gemini-test', text=text, rewrite='stat', position=2)
    stat = lambda figure: copy(scenes=[dict(kind='stat', stat=figure, headline='Provinces sharing the money', source_quote='three provinces will share')])
    for figure, shown in (('three', 'Three'), ('Half', 'Half'), ('a dozen', 'A dozen')):
        assert write_reel(ask(), provider=lambda r: stat(figure))['scenes'][0]['stat'] == shown
    for figure in ('four', 'one', 'many', 'Record'):     # not in the article, inside another word, or not a number
        with pytest.raises(ValueError, match='no clear figure'):
            write_reel(ask(), provider=lambda r: stat(figure))
    no_numbers = WriteRequest(api_key='k', model='gemini-test', rewrite='stat', position=2,
                              text='The governor signed the order on Thursday after a long debate in the state assembly.')
    with pytest.raises(ValueError, match='has no numbers'):
        write_reel(no_numbers, provider=lambda r: pytest.fail('the AI must not be asked'))


def test_photo_zoom_crops_tighter_around_the_focal_point(creator):
    marked = io.BytesIO()
    photo = Image.new('RGB', (1600, 900), (40, 40, 40))          # wider than the photo panel, so zoom 1 keeps its whole height
    photo.paste((255, 0, 0), (0, 0, 1600, 120))                  # red top edge
    photo.paste((0, 0, 255), (0, 780, 1600, 900))                # blue bottom edge
    photo.save(marked, 'PNG')
    asset = creator.import_asset(marked.getvalue(), 'tall.png', 'image')
    images = {asset['id']: creator.asset_path(asset['id'], 'image')}
    def edges(**scene):
        value = Reel(look='politics', motion='none', scenes=[Scene(headline='Vote', image_id=asset['id'], shade=0, **scene)])
        frame = Plan(value, 360, images, None).background(0, 1)
        column = [frame.getpixel((180, y)) for y in range(frame.height)]
        return any(r > 200 and b < 60 for r, g, b in column), any(b > 200 and r < 60 for r, g, b in column)
    assert edges(focal_y=.5) == (True, True)
    assert edges(zoom=2, focal_y=.5) == (False, False)                       # twice as close: both edges cropped away
    assert edges(zoom=2, focal_y=0) == (True, False)             # dragged up: the top stays in frame
    assert edges(zoom=2, focal_y=1) == (False, True)
    with pytest.raises(ValidationError):
        Scene(zoom=.5)
    with pytest.raises(ValidationError):
        Scene(zoom=3)


def test_scene_layout_says_where_the_photo_can_be_dragged(creator, reel):
    politics = creator.scene_layout(reel, 0)['photo']
    assert politics['x'] == 0 and politics['y'] == 0 and politics['w'] == 1 and politics['h'] < 1   # the photo panel above the text
    assert creator.scene_layout(reel, 1)['photo'] is None        # no photo
    editorial = creator.scene_layout(reel.model_copy(update=dict(look='editorial')), 0)['photo']
    assert editorial['y'] > .3 and editorial['y'] + editorial['h'] == pytest.approx(1)   # the photo across the bottom
    blurred = reel.model_copy(update=dict(scenes=[reel.scenes[0].model_copy(update=dict(fit='blur')), reel.scenes[1]]))
    assert creator.scene_layout(blurred, 0)['photo'] is None     # the whole photo shows: nothing to drag


@pytest.mark.parametrize('motion', ['auto', 'none', 'zoom_out'])
def test_scene_layout_gives_the_posters_camera_over_the_photo(creator, reel, monkeypatch, motion):
    from backend.services.reel_creator.renderer import OVERSCAN
    from backend.services.reel_creator.service import FPS, PREVIEW_WIDTH, plan_for
    reel = reel.model_copy(update=dict(motion=motion))
    images, logo, _ = creator.validate_assets(reel)
    plan = plan_for(reel, PREVIEW_WIDTH, images, logo, FPS)
    view = plan.layout(0)['photo']['view']
    assert 0 < view['size'] <= 1 and view['x'] is None and view['y'] is None
    seen = []
    original = Plan._view
    monkeypatch.setattr(Plan, '_view', lambda self, index, local, w, h: seen.append(self._camera(index, local)) or original(self, index, local, w, h))
    plan.frame(plan.settled(0))                                   # the poster's own frame
    width, across, down = seen[-1]
    assert view['size'] == round(width / OVERSCAN, 4) and (across, down) == (None, None)


@pytest.mark.parametrize('look', ['politics', 'editorial'])
def test_photo_size_moves_the_line_between_photo_and_text(look):
    def plan(**scene):
        value = Reel(look=look, scenes=[Scene(headline='Senate passes the budget after a long night of debate',
                                              detail='The vote was close.', image_id='a' * 32, **scene)])
        return Plan(value, 1080, {}, None)
    photo = lambda p: p.rects[0][3]                                   # the photo's height
    small, own, large = plan(photo_size=0), plan(), plan(photo_size=1)
    assert photo(small) < photo(own) <= photo(large)
    assert small.layout(0)['photo_size'] == 0 and large.layout(0)['photo_size'] == 1
    assert 0 < own.layout(0)['photo_size'] <= 1                       # where the look put it, for the slider
    text_top = lambda p: min(e.y for e in p.scene_elements[0] if e.role == 'headline')
    if look == 'editorial':
        assert large.rects[0][1] >= max(e.y + e.tile.height for e in large.scene_elements[0])  # the photo stays below the text
    else:
        assert text_top(large) >= large.rects[0][1] + photo(large)   # the text stays below the photo
    for p in (small, large):
        assert max(e.y + e.tile.height for e in p.scene_elements[0]) <= p.px(p.limit) + p.px(4)


def test_photo_size_shrinks_the_text_and_says_when_it_cannot_fit():
    def plan(headline, **scene):
        return Plan(Reel(look='politics', scenes=[Scene(headline=headline, image_id='a' * 32, **scene)]), 1080, {}, None)
    words = 'Senate passes the budget after a long night of debate over schools and roads'
    head = lambda p: next(e for e in p.scene_elements[0] if e.role == 'headline').tile.height
    assert head(plan(words, photo_size=1)) < head(plan(words))        # a bigger photo: smaller type
    with pytest.raises(ValueError, match='make the photo smaller'):
        Plan(Reel(look='politics', scenes=[Scene(headline=('wording ' * 74).strip(), image_id='a' * 32, photo_size=1)]), 1080, {}, None)
    assert Plan(Reel(look='politics', scenes=[Scene(headline='Vote', photo_size=1)]), 1080, {}, None).layout(0)['photo_size'] is None  # no photo


def test_photo_is_the_fully_drawn_scene_at_its_own_ratio_without_progress(creator, reel):
    photo = creator.create_photo(reel, 0, '4:5')
    path = creator.photo_path(photo['id'])
    assert path.name == photo['filename'] and path.parent == creator.media_dir   # shared media, ready for a photo post
    with Image.open(path) as image:
        assert image.size == (1080, 1350) and image.format == 'JPEG'
    assert creator.create_photo(reel, 0, '4:5') == photo                          # the same reel reuses its file
    assert creator.create_photo(reel, 1, '4:5')['id'] != photo['id']
    with Image.open(creator.photo_path(creator.create_photo(reel, 0, '9:16')['id'])) as image:
        assert image.size == (1080, 1920)
    unprogressed = creator.create_photo(reel.model_copy(update=dict(show_progress=False)), 0, '4:5')
    assert unprogressed == photo                                                  # the progress bar is never drawn
    with pytest.raises(ValueError):
        creator.create_photo(reel, 5, '4:5')
    with pytest.raises(ValueError):
        creator.create_photo(reel, 0, '1:1')


def test_api_makes_and_downloads_a_photo(client, reel):
    response = client.post('/api/reel-creator/photo?scene=0&ratio=4:5', json=reel.model_dump())
    assert response.status_code == 200
    download = client.get(f"/api/reel-creator/photos/{response.json()['id']}/download")
    assert download.status_code == 200 and download.headers['content-type'] == 'image/jpeg'
    assert client.get(f"/api/reel-creator/photos/{'0' * 32}/download").status_code == 404
    assert client.get('/api/reel-creator/photos/../download').status_code == 404


def test_caption_request_writes_only_the_caption_from_current_headlines():
    seen = []
    def provider(r):
        seen.append(r.provider_context())
        return dict(post_caption='The council approved a flood relief plan. ' * 3, comment_lead='What it means for you', hashtags=['#Flood'])
    long = ARTICLE + ' ' + 'y' * 5000
    result = write_reel(WriteRequest(api_key='k', model='gemini-test', text=long, source_url='https://example.com/story', goal='readmore',
                                     part='caption', existing=['My edited headline']), provider=provider)
    assert result['scenes'] == [] and result['hooks'] == []
    assert 'Full story in the first comment.' in result['caption'] and '#Flood' in result['caption']
    assert result['comment'] == 'What it means for you\nhttps://example.com/story'
    assert seen[0]['reel_headlines'] == ['My edited headline'] and len(seen[0]['text']) == 4000
    assert 'scene_count' not in seen[0] and 'source_url' not in seen[0]


def test_part_requests_use_their_own_small_prompt():
    from backend.services.reel_creator import writer
    assert len(writer.CAPTION_SYSTEM) < len(writer.SYSTEM) / 2 and len(writer.HOOKS_SYSTEM) < len(writer.SYSTEM) / 2
    assert 'scenes' not in writer.CaptionCopy.model_json_schema()['properties']
    assert 'source_quote' not in str(writer.HooksCopy.model_json_schema())


def test_hooks_request_returns_only_new_grounded_hooks():
    result = write_reel(request(part='hooks', existing=['Council backs flood relief plan']), provider=lambda r: dict(hooks=[
        'Council backs flood relief plan', 'Council approved 99 new homes', 'See www.example.com now', 'Who gets flood relief money?']))
    assert result['hooks'] == ['Who gets flood relief money?'] and result['scenes'] == []
    calls = []
    def empty(r):
        calls.append(r)
        return {}
    with pytest.raises(ValueError):
        write_reel(request(part='hooks'), provider=empty)
    assert len(calls) == 2


def test_gemini_usage_is_logged_as_counts_only(caplog):
    from backend.services.reel_creator.news_ai import log_usage
    with caplog.at_level('INFO', logger='backend.services.reel_creator.news_ai'):
        log_usage('caption', 'gemini-test', {'usageMetadata': {'promptTokenCount': 900, 'candidatesTokenCount': 80, 'totalTokenCount': 980},
                                             'candidates': [{'content': 'private article words'}]})
    assert 'action=caption' in caplog.text and 'input=900' in caplog.text and 'output=80' in caplog.text
    assert 'private article words' not in caplog.text


def test_renders_do_not_wait_for_automation_or_live(creator, monkeypatch):
    from backend.services import automation_service, docker_service, live_service
    monkeypatch.setattr(automation_service, 'active_automation_tasks', {'profile_001': {'status': 'running'}})
    monkeypatch.setattr(live_service, 'CONTROLS', {'profile_002': object()})
    monkeypatch.setattr(docker_service, 'sustained_cpu_percent', lambda: 10.0)
    creator.admission = None
    assert creator.pressure() is None




# --- Breaking card ----------------------------------------------------------

def test_breaking_card_writes_one_long_card_with_several_highlights():
    long = 'The council voted 7 to 2 to approve a flood relief plan for three provinces. Payments begin next week. Is that soon enough?'
    result = write_reel(request(look='breaking_card'), provider=lambda r: copy(
        scenes=[dict(headline=long, detail='dropped', highlight='flood relief | three provinces | not in it',
                     source_quote='voted 7 to 2 on Tuesday to approve a new flood relief plan'),
                dict(headline='Payments start next week', source_quote='payments will begin next week')],
        end_card=dict(headline='Agree?')))
    assert result['look'] == 'breaking_card' and len(result['scenes']) == 1 and result['end'] is None
    assert result['scenes'][0]['headline'] == long and result['scenes'][0]['detail'] == ''
    assert result['scenes'][0]['highlight'] == 'flood relief | three provinces'
    assert request(look='breaking_card').provider_context()['scene_count'] == 1
    scenes = write_reel(request(look='politics'), provider=lambda r: copy(
        scenes=[dict(headline=long, detail='dropped', source_quote='payments will begin next week')]))['scenes']
    assert scenes[0]['headline'] == long and all(s['detail'] == '' for s in scenes)  # every look is headline only
    assert write_reel(request(), provider=lambda r: copy(look='breaking_card'))['look'] == 'politics'  # a card is never chosen for the operator
    assert request(look='poster').provider_context()['scene_count'] == 1
    assert write_reel(request(), provider=lambda r: copy(look='poster'))['look'] == 'politics'


def test_breaking_card_draws_the_inset_photo(creator, reel):
    reel.look, reel.ratio, reel.scenes = 'breaking_card', '2:3', reel.scenes[:1]
    photo = reel.scenes[0].image_id
    images, logo, _ = creator.validate_assets(reel)
    plain = Plan(reel, 360, images, logo)
    assert not any(e.role == 'inset' for e in plain.scene_elements[0])
    for shape, position in (('circle', 'top_right'), ('square', 'bottom_left')):
        reel.scenes[0].inset = Inset(image_id=photo, shape=shape, position=position)
        assert reel.image_ids()[-1] == photo
        images, logo, _ = creator.validate_assets(reel)
        plan = Plan(reel, 360, images, logo)
        inset = next(e for e in plan.scene_elements[0] if e.role == 'inset')
        left = inset.x + inset.tile.width / 2 < plan.W / 2
        assert left == position.endswith('left') and inset.y + inset.tile.height < plan.rect[3]  # inside the photo, above the tag
        corner = inset.tile.getpixel((plan.px(20), plan.px(20)))[3]
        assert (corner < 200) == (shape == 'circle')  # a circle leaves its corners clear
        assert 'inset' in {b['role'] for b in plan.layout(0)['boxes']}
    for look in ('politics', 'editorial'):  # every look draws it, on the scene's photo
        other = Plan(reel.model_copy(update=dict(look=look)), 360, images, logo)
        inset = next(e for e in other.scene_elements[0] if e.role == 'inset')
        x0, y0, rw, rh, _ = other.rects[0]
        assert y0 - other.px(20) <= inset.y and inset.y + inset.tile.height <= y0 + rh + other.px(20), look
        bare = reel.model_copy(update=dict(look=look, scenes=[reel.scenes[0].model_copy(update=dict(image_id=None, backdrop=None))]))
        assert not any(e.role == 'inset' for e in Plan(bare, 360, images, logo).scene_elements[0])  # no photo to sit on


def test_breaking_card_is_all_headline_and_fits_a_long_one():
    long = ' '.join(['Officials said payments will begin next week once the cabinet signs the order.'] * 6)  # about 480 characters
    for look in ('breaking_card', 'politics', 'editorial'):
        for ratio in ('2:3', '9:16', '4:5'):
            for photo in (None, 'a' * 32):
                reel = Reel(look=look, ratio=ratio, scenes=[Scene(headline=long, detail='never drawn', image_id=photo)])
                plan = Plan(reel, 360, {}, None)
                roles = {e.role for e in plan.scene_elements[0]}
                assert 'headline' in roles and 'detail' not in roles, (look, ratio)
                bottom = max(e.y + e.tile.height for e in plan.scene_elements[0] if e.role == 'headline')
                assert bottom <= plan.px(plan.limit) + plan.px(10), (look, ratio, photo)  # clear of the Reels buttons
        short = Plan(Reel(look=look, ratio='9:16', scenes=[Scene(headline='Should the courts step in?', image_id='a' * 32)]), 360, {}, None)
        big = Plan(Reel(look=look, ratio='9:16', scenes=[Scene(headline=long, image_id='a' * 32)]), 360, {}, None)
        # The photo keeps 55% of the frame; only a headline too long for the rest even at its smallest size takes room from it.
        assert short.rects[0][3] == pytest.approx(short.H * .55, abs=2), look
        assert big.rects[0][3] <= short.rects[0][3], look
    short = Plan(Reel(look='breaking_card', ratio='2:3', scenes=[Scene(headline='Should the courts step in?')]), 360, {}, None)
    big = Plan(Reel(look='breaking_card', ratio='2:3', scenes=[Scene(headline=long)]), 360, {}, None)
    size = lambda p: max(e.source[1] for e in p.scene_elements[0] if e.role == 'headline')
    assert size(short) > size(big)  # a short card is set large; a long one shrinks to fit
    quote = Plan(Reel(look='breaking_card', scenes=[Scene(kind='quote', headline='We will rebuild it', attribution='Mayor Lina Chhay')]), 360, {}, None)
    assert any(e.role == 'detail' for e in quote.scene_elements[0])  # a quote keeps its credit


def test_poster_sets_two_tiers_between_two_photos_over_a_moving_backdrop(tmp_path):
    photo = tmp_path / 'p.jpg'
    Image.new('RGB', (800, 1000), (200, 160, 120)).save(photo)
    images = {'a' * 32: str(photo), 'b' * 32: str(photo)}
    text = 'Tell the American people the truth! Do not tell them to disbelieve their own checkbooks!'
    reel = Reel(look='poster', scenes=[Scene(kind='quote', headline=text, attribution='Sen. Lee', image_id='a' * 32, lower_image_id='b' * 32)])
    assert reel.image_ids() == ['a' * 32, 'b' * 32]
    plan = Plan(reel, 360, images, None)
    lines = [e for e in plan.scene_elements[0] if e.role == 'headline']
    sizes = sorted({e.source[1] for e in lines})
    assert len(sizes) == 2                                          # a big first sentence, the rest smaller
    assert lines[0].source[0].startswith('“') and lines[-1].source[0].endswith('”')
    assert any(e.role == 'detail' and e.tile.width < plan.W for e in plan.scene_elements[0])   # the quote keeps its credit
    x0, y0, rw, rh, _ = plan.rect
    lower = [e for e in plan.scene_elements[0] if not e.role and e.tile.width == rw]
    assert lower and abs(lower[0].y - (y0 + rh)) <= 1                # the second photo starts where the first ends
    assert abs(lower[0].tile.height - rh) <= plan.px(POSTER_BANNER) + 2  # two photos of the same height under the banner
    middle = (min(e.y for e in lines) + max(e.y + e.tile.height for e in lines)) / 2
    assert abs(middle - lower[0].y) < plan.px(160)                      # the text sits on the line between them
    centre = x0 + rw // 2
    assert all(abs(e.x + e.tile.width // 2 - centre) <= 2 for e in lines)
    assert plan.background(0, .2).tobytes() != plan.background(0, 3).tobytes()   # the backdrop moves
    assert plan.rect[3] < rh + 1 and plan.rect[1] + plan.rect[3] <= lower[0].y + 2   # the top photo ends where the lower one starts
    with_inset = reel.model_copy(update=dict(scenes=[reel.scenes[0].model_copy(update=dict(inset=Inset(image_id='a' * 32)))]))
    assert not any(e.role == 'inset' for e in Plan(with_inset, 360, images, None).scene_elements[0])  # two photos at most
    top = lambda p: min(e.y for e in p.scene_elements[0] if e.role == 'headline')
    size = lambda p: max(e.source[1] for e in p.scene_elements[0] if e.role == 'headline')
    moved = lambda **update: Plan(reel.model_copy(update=dict(scenes=[Scene.model_validate({**reel.scenes[0].model_dump(), **update})])), 360, images, None)
    assert top(moved(text_y=0)) < top(plan) < top(moved(text_y=1))     # the text moves up and down
    assert moved(text_y=.3).layout(0)['text_y'] == pytest.approx(.3, abs=.02)
    assert top(moved(photo_size=1)) == top(plan) and plan.layout(0)['photo_size'] is None  # another look's photo size cannot move it
    small = moved(style={'headline': {'scale': .7}})
    assert size(small) < size(plan)                                                    # and its size follows the headline's
    one = Plan(Reel(look='poster', scenes=[Scene(headline='Senate passes the budget', image_id='a' * 32)]), 360, images, None)
    assert len({e.source[1] for e in one.scene_elements[0] if e.role == 'headline'}) == 1   # one sentence: one tier


def test_image_reel_fills_the_frame_with_each_finished_image_and_no_text(tmp_path):
    tall = tmp_path / 'tall.png'
    Image.new('RGB', (853, 1280), (200, 30, 30)).save(tall)
    images = {'a' * 32: str(tall)}
    reel = Reel(look='image', ratio='2:3', show_progress=False, scenes=[Scene(image_id='a' * 32, seconds=4), Scene(image_id='a' * 32, seconds=3)])
    plan = Plan(reel, 360, images, None)
    assert plan.duration == 7 and not any(plan.scene_elements[0]) and not any(plan.scene_elements[1])   # no text at all
    assert plan.rects[0][:4] == (0, 0, plan.W, plan.H)                    # edge to edge
    first, late = plan.frame(.1), plan.frame(3.8)
    for point in ((2, 2), (plan.W - 3, plan.H - 3), (plan.W // 2, plan.H // 2)):
        assert first.getpixel(point)[:3] == (200, 30, 30)                # no background anywhere
    still = Plan(reel.model_copy(update=dict(motion='none')), 360, images, None)
    assert still.frame(.1).tobytes() == still.frame(3.8).tobytes()      # Still: the image does not move


def test_an_image_reel_needs_an_image_not_a_headline(creator, reel):
    images, _, _ = creator.validate_assets(reel)
    photo = next(iter(images))
    ready = Reel(look='image', ratio='2:3', scenes=[Scene(image_id=photo, seconds=4)])
    assert creator.validate_assets(ready)[0] == {photo: images[photo]}
    with pytest.raises(ValueError, match='Add an image'):
        creator.validate_assets(Reel(look='image', scenes=[Scene(seconds=4)]))


def test_new_reels_default_to_two_by_three():
    from backend.services.reel_creator.composition import Composition
    from backend.services.reel_creator.reel import HouseStyle
    assert Reel().ratio == '2:3' and Composition().ratio == '2:3'
    assert HouseStyle(id='a' * 32, name='House').ratio == '2:3'
    assert Plan(Reel(scenes=[Scene(headline='Default frame')]), 360, {}, None).H == 540


def test_auto_timed_reels_last_ten_to_fifteen_seconds():
    one = Reel(scenes=[Scene(headline='Short headline')])
    assert one.duration == 10 and one.scene_lengths() == [10]
    many = Reel(scenes=[Scene(headline=' '.join(['word'] * 20)) for _ in range(4)])  # 8 s each when read alone
    assert many.duration == 15 and all(length >= 3.5 for length in many.scene_lengths())
    crowded = Reel(scenes=[Scene(headline='Short') for _ in range(6)])  # never faster than a readable 3.5 s a scene
    assert crowded.scene_lengths() == [3.5] * 6
    fixed = Reel(scenes=[Scene(headline='Set by hand', seconds=4), Scene(headline='Auto timed')])
    assert fixed.scene_lengths() == [4, 6]
    assert Reel(scenes=[Scene(headline='Both set', seconds=3), Scene(headline='by hand', seconds=2)]).duration == 5
    assert Plan(one, 360, {}, None).duration == 10


def test_breaking_card_photo_falls_back_to_the_text_when_the_headline_cannot_fit_below_it():
    huge = ' '.join(['Officials said payments will begin next week once the cabinet signs the order.'] * 7)  # 552 characters
    plan = Plan(Reel(look='breaking_card', ratio='9:16', scenes=[Scene(headline=huge, image_id='a' * 32)]), 360, {}, None)
    assert plan.rects[0][3] < round(plan.H * .55)  # smaller photo, so the whole headline still fits
    chosen = Plan(Reel(look='breaking_card', scenes=[Scene(headline='Short', image_id='a' * 32, photo_size=0)]), 360, {}, None)
    assert chosen.rects[0][3] == round(chosen.H * .32)  # a photo size set by hand still wins
