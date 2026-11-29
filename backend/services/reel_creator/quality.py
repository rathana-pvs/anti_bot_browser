"""Quality rules for compositions, enforced in code: whatever the AI or the operator picks, the reel stays readable.

`review` finds problems and fixes the ones it can (each with the plainest, cheapest fix), then reports the rest.
Text that cannot fit its layout is not fixed here; it stays an error that names the scene.
"""
from dataclasses import dataclass

from .components import DEFAULT_LAYOUT, RECIPE_BY_ID, part
from .composition import Composition, CompositionPlan

ROLES = ('headline', 'detail', 'lead')
CALMER = {'pop': 'rise', 'punch_in': 'rise', 'push_face': 'zoom_in', 'zoom_through': 'crossfade', 'word_pop': 'highlight_sweep'}
VARIETY = ('rise', 'fade', 'left', 'wipe')
LONG_TYPEWRITER = 90  # characters; letter by letter takes too long beyond this


@dataclass
class Issue:
    scene: int      # 1-based
    rule: str
    message: str


def _animation(scene, composition, role):
    return composition.animation_for(scene, role)


def _set_animation(scene, role, animation):
    from .composition import PartStyle
    style = scene.styles.get(role) or PartStyle()
    scene.styles = {**scene.styles, role: style.model_copy(update={'animation': animation})}


def _fallback_layout(composition, kind):
    recipe = RECIPE_BY_ID.get(composition.recipe or '')
    layout = recipe.layout_for(kind) if recipe else DEFAULT_LAYOUT
    return layout if kind in part('layout', layout).applies_to else DEFAULT_LAYOUT


def compatibility(composition, fixes):
    """Each part suits the scene it is used on; anything that does not is replaced by its plain counterpart."""
    for number, scene in enumerate(composition.scenes, 1):
        layout = part('layout', scene.layout)
        if scene.kind not in layout.applies_to or (layout.needs_photo and not scene.image_id):
            new = _fallback_layout(composition, scene.kind)
            fixes.append(Issue(number, 'compatibility', f'{layout.label} does not suit this scene; used {part("layout", new).label}.'))
            scene.layout = new
        for role in ROLES:
            animation = _animation(scene, composition, role)
            if not animation:
                continue
            reason = None
            if animation == 'count_up' and (role != 'lead' or scene.kind != 'stat'):
                reason = 'Count up is only for a scene\'s big figure'
            elif animation == 'typewriter' and len(scene.headline if role == 'headline' else scene.detail) > LONG_TYPEWRITER:
                reason = 'Typewriter is too slow for text this long'
            if reason:
                _set_animation(scene, role, 'pop' if animation == 'count_up' else 'fade')
                fixes.append(Issue(number, 'compatibility', reason + '; changed it.'))
        if scene.emphasis and scene.kind not in part('emphasis', scene.emphasis).applies_to:
            fixes.append(Issue(number, 'compatibility', f'{part("emphasis", scene.emphasis).label} does not suit this scene; used an underline.'))
            scene.emphasis = 'underline'
        if scene.camera == 'push_face' and not scene.image_id:
            scene.camera = 'zoom_in'
            fixes.append(Issue(number, 'compatibility', 'Push to face needs a photo; used Push in.'))


def busyness(composition, fixes):
    """At most one attention-grabbing part at a time in each scene; the others are calmed.

    When the camera waits for the text, the scene has two moments: the text arriving (transition and entrances), then the
    photo moving (camera and emphasis). Each may have one loud part. A loud layout is loud throughout.
    """
    for number, scene in enumerate(composition.scenes, 1):
        camera = [('camera', None)] if scene.camera and part('camera', scene.camera).loud else []
        arriving = [('transition', None)] if scene.transition and part('transition', scene.transition).loud else []
        for role in ROLES:
            animation = _animation(scene, composition, role)
            if animation and part('animation', animation).loud:
                arriving.append(('animation', role))
        moving = camera + ([('emphasis', None)] if scene.emphasis and part('emphasis', scene.emphasis).loud else [])
        moments = (arriving, moving) if composition.camera_waits else ((camera + arriving + moving[len(camera):]),)
        keep = 0 if part('layout', scene.layout).loud else 1  # the first loud part of each moment stays
        for kind, role in (item for moment in moments for item in moment[keep:]):
            if kind == 'emphasis':
                scene.emphasis = CALMER[scene.emphasis]
            elif kind == 'camera':
                scene.camera = CALMER[scene.camera]
            elif kind == 'transition':
                scene.transition = CALMER[scene.transition]
            elif kind == 'animation':
                _set_animation(scene, role, CALMER[_animation(scene, composition, role)])
            else:
                continue  # a loud layout is the scene's point; calm the rest instead
            fixes.append(Issue(number, 'busy', f'Too much motion at once; calmed the {kind}.'))


def variety(composition, fixes):
    """No headline entrance on more than two scenes in a row."""
    run, previous = 0, None
    for number, scene in enumerate(composition.scenes, 1):
        animation = _animation(scene, composition, 'headline')
        run = run + 1 if animation and animation == previous else 1
        if animation and run > 2:
            new = next(a for a in VARIETY if a != animation)
            _set_animation(scene, 'headline', new)
            fixes.append(Issue(number, 'variety', f'The same entrance three scenes in a row; used {part("animation", new).label}.'))
            animation, run = new, 1
        previous = animation


def review(composition: Composition, assets=None, images=None, width=360, rounds=3):
    """The composition with every fixable problem fixed, the fixes made, and what is still wrong (text that cannot fit)."""
    images = images or {}  # assets: kept for callers; no layout puts text over a photo, so faces need no check
    current = composition.model_copy(deep=True)
    fixes, problems = [], []
    for _ in range(rounds):
        before = len(fixes)
        compatibility(current, fixes)
        busyness(current, fixes)
        variety(current, fixes)
        try:
            CompositionPlan(current, width, images)  # text that cannot fit its layout
        except ValueError as exc:
            problems.append(Issue(0, 'fit', str(exc)))
            break
        if len(fixes) == before:
            break
    current = Composition.model_validate(current.model_dump())
    return current, fixes, problems
