"""Quality rules for AI Reel Studio compositions: compatibility, busyness, variety and fit."""
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.services.reel_creator.composition import Background, Composition, CScene, PartStyle
from backend.services.reel_creator.quality import review


@pytest.fixture(autouse=True)
def cpu_scaling(monkeypatch):
    from backend.services.reel_creator import acceleration
    monkeypatch.setattr(acceleration, '_local', SimpleNamespace(disabled=True))


def rules(fixes):
    return [(f.scene, f.rule) for f in fixes]


def test_parts_that_do_not_suit_a_scene_are_replaced():
    composition = Composition(recipe='editorial', scenes=[
        CScene(headline='A story scene has no figure', styles={'lead': PartStyle(animation='count_up')}),
        CScene(kind='stat', stat='7-2', headline='Council vote', styles={'headline': PartStyle(animation='count_up')}),
        CScene(headline='No photo to push into', camera='push_face'),
        CScene(headline='x ' * 60, styles={'headline': PartStyle(animation='typewriter')})])
    fixed, fixes, problems = review(composition)
    assert [s.layout for s in fixed.scenes] == ['magazine'] * 4
    assert fixed.scenes[1].styles['headline'].animation == 'pop'
    assert fixed.scenes[2].camera == 'zoom_in'
    assert fixed.scenes[3].styles['headline'].animation == 'fade'
    assert {(2, 'compatibility'), (3, 'compatibility'), (4, 'compatibility')} <= set(rules(fixes))
    assert not problems


def test_one_loud_part_per_scene():
    composition = Composition(camera_waits=False, scenes=[CScene(headline='A punchy hook for the reel', camera='push_face', transition='zoom_through',
                                             background=Background(image_id='a' * 32), styles={'headline': PartStyle(animation='punch_in')})])
    fixed, fixes, _ = review(composition)
    scene = fixed.scenes[0]
    loud = [scene.camera == 'push_face', scene.transition == 'zoom_through', scene.styles['headline'].animation == 'punch_in']
    assert sum(loud) == 1 and ('busy' in {f.rule for f in fixes})


def test_one_loud_part_while_text_arrives_and_one_while_the_photo_moves():
    """With the camera waiting for the text, a loud entrance and a loud camera no longer happen at once."""
    scene = CScene(headline='A punchy hook for the reel', highlight='punchy hook', camera='push_face', transition='zoom_through',
                   emphasis='word_pop', background=Background(image_id='a' * 32), styles={'headline': PartStyle(animation='punch_in')})
    fixed = review(Composition(scenes=[scene]))[0].scenes[0]
    assert fixed.camera == 'push_face' and fixed.emphasis == 'highlight_sweep'  # the photo's moment: the camera stays
    assert [fixed.transition, fixed.styles['headline'].animation].count('zoom_through') + [fixed.styles['headline'].animation].count('punch_in') == 1


def test_emphasis_suits_its_scene():
    fixed, fixes, _ = review(Composition(scenes=[CScene(headline='No figure here', emphasis='pulse')]))
    assert fixed.scenes[0].emphasis == 'underline' and (1, 'compatibility') in rules(fixes)


def test_no_entrance_three_times_in_a_row():
    rise = {'headline': PartStyle(animation='rise')}
    fixed, fixes, _ = review(Composition(scenes=[CScene(headline=f'Scene number {n}', styles=rise) for n in range(4)]))
    animations = [s.styles['headline'].animation for s in fixed.scenes]
    assert animations[:2] == ['rise', 'rise'] and animations[2] != 'rise' and (3, 'variety') in rules(fixes)


def test_text_that_cannot_fit_is_reported_not_hidden():
    composition = Composition(scenes=[CScene(layout='photo_panel', kind='stat', stat='W' * 23, headline='Count')])
    _, _, problems = review(composition)
    assert problems and problems[0].rule == 'fit' and 'Scene 1' in problems[0].message


def test_review_route(tmp_path, monkeypatch):
    import io
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.routers import reel_creator as router
    from backend.services.reel_creator.service import ReelCreator
    creator = ReelCreator(tmp_path / 'creator', tmp_path / 'media', admission=lambda: None)
    monkeypatch.setattr(router, 'get_service', lambda: creator)
    try:
        data = io.BytesIO()
        Image.new('RGB', (900, 1600), '#335577').save(data, 'PNG')
        asset = creator.import_asset(data.getvalue(), 'p.png', 'image')
        body = Composition(scenes=[CScene(headline='Not a figure', styles={'headline': PartStyle(animation='count_up')},
                                          background=Background(image_id=asset['id']))]).model_dump()
        app = FastAPI()
        app.include_router(router.router)
        answer = TestClient(app).post('/api/reel-creator/compositions/review', json=body).json()
        assert answer['composition']['scenes'][0]['styles']['headline']['animation'] != 'count_up' and answer['fixes'][0]['rule'] == 'compatibility'
    finally:
        creator.stop()
