import asyncio
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, SecretStr

from backend.services.website_service import Article
from backend.services.reel_creator.articles import download_image, extract_article
from backend.services.reel_creator.audio_presets import preset_path
from backend.services.ai import AIConfig
from backend.services.ai.key_pool import MAX_KEYS, POOL
from backend.services.reel_creator.composition import AnyDocument, Composition, DocumentDraftInput, DocumentRenderInput
from backend.services.reel_creator.quality import review
from backend.services.reel_creator.coach import CoachRequest
from backend.services.reel_creator.composer import ComposeDirectRequest, ComposeRequest, ScriptRequest, compose, direct_composition, write_script
from backend.services.reel_creator.vision_check import VisionRequest, check_with_ai
from backend.services.reel_creator.director import DirectRequest, check_model, direct
from backend.services.reel_creator.reel import MAX_HOUSE_STYLES, DraftInput, HouseStyle, Reel
from backend.services.reel_creator.service import MAX_UPLOAD, get_service
from backend.services.reel_creator.store import Conflict
from backend.services.reel_creator.writer import WriteRequest, write_reel

router = APIRouter(prefix='/api/reel-creator', tags=['reel-creator'])
Id = Annotated[str, Path(pattern=r'^[a-f0-9]{32}$')]


def checked(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def public(job):
    return {key: value for key, value in job.items() if key not in ('process', 'workdir')}


@router.get('/capabilities')
def capabilities(refresh: bool = False):
    return get_service().capabilities(refresh)


@router.get('/drafts')
def drafts():
    return get_service().store.drafts()


@router.put('/drafts/{draft_id}')
def save_draft(draft_id: Id, value: DocumentDraftInput):
    return checked(get_service().store.save_draft, draft_id, value.revision,
                   dict(reel=value.reel.model_dump(), caption=value.caption, hooks=value.hooks, goal=value.goal, comment=value.comment,
                        source_text=value.source_text, source_url=value.source_url,
                        source_title=value.source_title, source_publisher=value.source_publisher))


@router.delete('/drafts/{draft_id}')
def delete_draft(draft_id: Id):
    get_service().store.delete_draft(draft_id)
    return {}


class ArticleLink(BaseModel):
    connection_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    url: str = Field(default='', max_length=2048)
    article: Article
    # What Reel Studio supplied, so a later send can tell whether the story itself changed.
    source_title: str = Field(default='', max_length=2000)
    source_text: str = Field(default='', max_length=200000)


@router.get('/drafts/{draft_id}/article')
def article_link(draft_id: Id):
    return get_service().store.article_link(draft_id)


@router.put('/drafts/{draft_id}/article')
def save_article_link(draft_id: Id, value: ArticleLink):
    return get_service().store.save_article_link(draft_id, value.model_dump())


class ArticleInput(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


def _article_with_image(url):
    """The article's text, and its lead photo imported as an image asset when one can be fetched.
    A missing or broken photo never fails the article: the reel is written without it."""
    found = extract_article(url)
    found['image'] = None
    if found.get('image_url'):
        try:
            data, final = download_image(found['image_url'])
            name = final.rsplit('/', 1)[-1].split('?')[0] or 'article-photo'
            found['image'] = get_service().import_asset(data, name, 'image')
        except ValueError:
            pass
    return found


@router.post('/article')
def article(value: ArticleInput):
    return checked(_article_with_image, value.url)


@router.post('/write')
def write(value: WriteRequest):
    return checked(write_reel, value)


@router.post('/direct')
def direct_reel(value: DirectRequest):
    return checked(direct, value)


def _photo_facts(ids):
    """Each photo's record (size, faces) and file, for the composer and the quality rules."""
    service = get_service()
    ids = list(dict.fromkeys(i for i in ids if i))
    return {i: service.store.asset(i, 'image') for i in ids}, {i: service.asset_path(i, 'image') for i in ids}


@router.post('/compositions/compose')
def compose_reel(value: ComposeRequest):
    def run():
        assets, images = _photo_facts(value.photos)
        return compose(value, assets, images)
    return checked(run)


@router.post('/compositions/direct')
def direct_composition_reel(value: ComposeDirectRequest):
    def run():
        assets, images = _photo_facts(value.reel.image_ids())
        return direct_composition(value, assets=assets, images=images)
    return checked(run)


class FactsInput(BaseModel):
    composition: Composition
    source_text: str = Field(default='', max_length=120000)


@router.post('/compositions/facts')
def composition_facts(value: FactsInput):
    """Every number, name and quote in the reel next to the article sentence it comes from. Local and free."""
    from backend.services.reel_creator.coach import fact_panel
    return fact_panel(value.composition, value.source_text)


@router.post('/compositions/hooks')
def composition_hooks(value: CoachRequest):
    """Three checked hook options for scene 1, best first."""
    from backend.services.reel_creator.coach import coach_hooks
    return checked(coach_hooks, value)


@router.post('/compositions/story-check')
def composition_story(value: CoachRequest):
    """The AI's read of the running order, with suggestions this reel can take."""
    from backend.services.reel_creator.coach import story_check
    return checked(story_check, value)


@router.post('/compositions/script')
def voice_script(value: ScriptRequest):
    """Write what each unlocked scene says aloud, from the article; the lines are checked and nothing is voiced yet."""
    return checked(write_script, value)


class VoiceoverInput(AIConfig):
    composition: Composition
    voice: str = Field(default='Kore', max_length=40)


@router.post('/compositions/voiceover')
def voiceover(value: VoiceoverInput):
    """Narrate each scene (Gemini text-to-speech) and turn on captions that follow the voice."""
    config = AIConfig(provider=value.provider, api_key=value.api_key, api_keys=value.api_keys, model=value.model, base_url=value.base_url)
    return checked(get_service().add_voiceover, config, value.composition, value.voice)


@router.post('/compositions/vision-check')
def vision_check(value: VisionRequest):
    """One picture of every scene to a vision model; its visual fixes are applied only where they pass every rule."""
    def run():
        assets, images = _photo_facts(value.composition.image_ids())
        return check_with_ai(value, assets, images)
    return checked(run)


@router.post('/compositions/review')
def review_composition(value: Composition):
    """The composition with what the quality rules could fix fixed, what was changed, and what still needs the operator."""
    def run():
        service = get_service()
        ids = value.image_ids()
        fixed, fixes, problems = review(value, {i: service.store.asset(i) for i in ids}, {i: service.asset_path(i, 'image') for i in ids})
        return dict(composition=fixed.model_dump(), fixes=[vars(f) for f in fixes], problems=[vars(p) for p in problems])
    return checked(run)


@router.post('/ai-check')
def ai_check(value: AIConfig):
    """Test the given key(s) now, even ones resting after a limit: a test is how a fixed key comes back."""
    POOL.forget(value.keys())
    return checked(check_model, value)


class KeyStatusInput(BaseModel):
    api_keys: list[SecretStr] = Field(default_factory=list, max_length=MAX_KEYS)


@router.post('/ai-keys/status')
def ai_key_status(value: KeyStatusInput):
    """What each saved Gemini key is doing, in the order given: ready, cooling down, out of daily quota, or rejected."""
    return {'keys': [POOL.status(key.get_secret_value().strip()) for key in value.api_keys]}


@router.post('/assets/{kind}')
async def import_asset(kind: str, file: UploadFile = File(...)):
    if kind not in ('image', 'logo', 'audio'):
        raise HTTPException(400, 'Choose image, logo or audio.')
    data = bytearray()
    try:
        while chunk := await file.read(1024 * 1024):
            data.extend(chunk)
            if len(data) > MAX_UPLOAD:
                raise HTTPException(413, 'Choose a file no larger than 25 MB.')
        return await asyncio.to_thread(checked, get_service().import_asset, bytes(data), file.filename or 'asset', kind)
    finally:
        await file.close()


@router.get('/assets/{asset_id}')
def asset(asset_id: Id):
    value = checked(get_service().store.asset, asset_id)
    return {key: item for key, item in value.items() if key != 'filename'}


@router.get('/assets/{asset_id}/thumbnail')
def thumbnail(asset_id: Id):
    return FileResponse(checked(get_service().thumbnail_path, asset_id), media_type='image/jpeg')


@router.post('/poster')
def poster(value: AnyDocument, scene: int = Query(default=0, ge=0, le=7)):
    image = checked(get_service().render_poster, value, scene)
    return Response(image, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})


@router.post('/photo')
def photo(value: AnyDocument, scene: int = Query(default=0, ge=0, le=7), ratio: str = Query(default='4:5')):
    return checked(get_service().create_photo, value, scene, ratio)


@router.post('/cover')
def cover(value: AnyDocument):
    return checked(get_service().create_cover, value)


@router.get('/photos/{photo_id}/download')
def download_photo(photo_id: Id):
    path = get_service().photo_path(photo_id)
    if not path.is_file():
        raise HTTPException(404, 'This photo is no longer available. Make it again.')
    return FileResponse(path, media_type='image/jpeg', filename=path.name)


@router.post('/layout')
def layout(value: AnyDocument, scene: int = Query(default=0, ge=0, le=7)):
    return checked(get_service().scene_layout, value, scene)


class MusicAdd(BaseModel):
    asset_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    source_url: str = Field(default='', max_length=300)


class MusicChange(BaseModel):
    source_url: str | None = Field(default=None, max_length=300)
    role: str | None = Field(default=None, pattern=r'^(bed|intro)$')


@router.get('/music/library')
def music_library():
    return get_service().music_library()


@router.post('/music/library')
async def add_music(value: MusicAdd):
    return await asyncio.to_thread(checked, get_service().add_music, value.asset_id, value.source_url)


@router.put('/music/library/{asset_id}')
def update_music(asset_id: Id, value: MusicChange):
    return checked(get_service().update_music, asset_id, value.source_url, value.role)


@router.delete('/music/library/{asset_id}')
def remove_music(asset_id: Id):
    get_service().remove_music(asset_id)
    return {'ok': True}


@router.get('/music/library/{asset_id}/preview')
def preview_library_music(asset_id: Id):
    return FileResponse(checked(get_service().asset_path, asset_id, 'audio'), media_type='audio/wav')


@router.get('/music/{track}/preview')
def preview_music(track: str):
    return FileResponse(checked(preset_path, track), media_type='audio/wav')


@router.get('/house-styles')
def house_styles():
    return get_service().store.house_styles()


@router.put('/house-styles/{style_id}')
def save_house_style(style_id: Id, value: HouseStyle):
    if value.id != style_id:
        raise HTTPException(400, 'The house style ID does not match the address.')
    return checked(get_service().store.save_house_style, value.model_dump(), MAX_HOUSE_STYLES)


@router.delete('/house-styles/{style_id}')
def delete_house_style(style_id: Id):
    return get_service().store.delete_house_style(style_id)


@router.get('/brand')
def brand():
    return get_service().store.brand()


@router.put('/brand')
def save_brand(value: Reel):
    if value.logo_id:
        checked(get_service().asset_path, value.logo_id, 'logo')
    return get_service().store.brand(dict(brand=value.brand, logo_id=value.logo_id, source=value.source))


@router.get('/jobs')
def jobs():
    return [public(j) for j in get_service().store.jobs()[:50]]


@router.post('/jobs')
def render(value: DocumentRenderInput):
    return public(checked(get_service().enqueue, value))


@router.get('/jobs/{job_id}')
def job(job_id: Id):
    return public(checked(get_service().store.job, job_id))


@router.post('/jobs/{job_id}/cancel')
def cancel(job_id: Id):
    return public(checked(get_service().store.cancel, job_id))


@router.post('/jobs/{job_id}/retry')
def retry(job_id: Id):
    return public(checked(get_service().retry, job_id))


@router.get('/jobs/{job_id}/video')
def video(job_id: Id):
    job = checked(get_service().store.job, job_id)
    path = checked(get_service().output_path, job)
    return FileResponse(path, media_type='video/mp4', headers={'Cache-Control': 'no-store'})


@router.get('/jobs/{job_id}/thumbnail')
def job_thumbnail(job_id: Id):
    service = get_service()
    path = checked(service.job_thumbnail_path, checked(service.store.job, job_id))
    return FileResponse(path, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})


@router.get('/jobs/{job_id}/download')
def download(job_id: Id):
    job = checked(get_service().store.job, job_id)
    if job['kind'] != 'final':
        raise HTTPException(409, 'Render a full-quality video before exporting.')
    path = checked(get_service().output_path, job)
    return FileResponse(path, media_type='video/mp4', filename=path.name)


class RecipeChange(BaseModel):
    composition: Composition
    recipe: str = Field(max_length=24)


@router.post('/compositions/recipe')
def change_recipe(value: RecipeChange):
    """The composition in another recipe, with the quality rules run over the result."""
    from backend.services.reel_creator.composer import apply_recipe
    from backend.services.reel_creator.components import RECIPE_BY_ID
    if value.recipe not in RECIPE_BY_ID:
        raise HTTPException(400, 'Choose one of the available recipes.')
    return review_composition(apply_recipe(value.composition, value.recipe))
