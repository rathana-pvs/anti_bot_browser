"""The independent parts an AI Reel Studio scene is built from, and the recipes that combine them.

Every part is listed once here with when to use it. The composition schema, the composition renderer, the quality
checker and the AI composer all read these lists, so adding a part means: draw it, test it, list it here.
"""
from dataclasses import asdict, dataclass, field
from typing import Literal, get_args

LayoutId = Literal['photo_panel', 'magazine', 'breaking_card', 'poster']
DEFAULT_LAYOUT = 'magazine'  # what a scene saved with a layout that no longer exists opens as
RETIRED_LAYOUTS = ('news_strap', 'big_headline', 'light_card', 'wire_report', 'pop_collage', 'big_number', 'quote_card',
                   'centered_card', 'split', 'open_photo', 'paper', 'ruled_photo')
CameraId = Literal['zoom_in', 'zoom_out', 'still', 'pan_left', 'pan_right', 'pan_up', 'push_face']
TransitionId = Literal['crossfade', 'cut', 'slide', 'wipe', 'zoom_through']
AnimationId = Literal['fade', 'rise', 'left', 'pop', 'wipe', 'none', 'words', 'typewriter', 'count_up', 'punch_in']
EmphasisId = Literal['highlight_sweep', 'underline', 'word_pop', 'pulse', 'drift']
ExitId = Literal['fade', 'fade_up', 'slide_out', 'wipe_out']
TextStyleId = Literal['bold', 'regular', 'display', 'condensed', 'condensed-semi', 'serif', 'serif-italic']
Pacing = Literal['calm', 'normal', 'fast']
KINDS = frozenset({'story', 'stat', 'quote', 'end'})


@dataclass(frozen=True)
class Part:
    id: str
    kind: str                          # layout | camera | transition | animation | emphasis | exit | text_style
    label: str
    use_when: str
    avoid_when: str = ''
    applies_to: frozenset = KINDS      # scene kinds it suits
    mood: tuple = ()
    needs_photo: bool = False
    loud: bool = False                 # draws attention; the quality checker allows one per scene
    look: str = ''                     # layouts: the renderer layout that draws it

    def public(self):
        value = asdict(self)
        value.update(applies_to=sorted(self.applies_to), mood=list(self.mood))
        return value


PARTS = (
    # Layouts: where the photo and the text sit in the frame.
    Part('photo_panel', 'layout', 'Photo and panel', 'Photo on top, text on a dark panel below: politics, hard news and analysis.',
         mood=('serious', 'urgent'), look='politics'),
    Part('magazine', 'layout', 'Magazine', 'Headline on a light page, photo across the bottom: explainers, features, calm updates.',
         mood=('calm', 'explainer'), look='editorial'),
    Part('breaking_card', 'layout', 'Breaking card', 'Photo fading into black, a red BREAKING NEWS tag, a red rule and a long caps '
         'headline with red key words; an optional round or square inset photo. One-card reels and photo posts.',
         'Calm explainers; reels of many short scenes.', mood=('urgent', 'serious'), look='breaking_card'),
    Part('poster', 'layout', 'Poster', 'A poster card centred over a moving blurred background: a red BREAKING NEWS banner, the photo '
         'filling the card above the text and an optional second photo below it, big yellow caps headline in two tiers. One-card reels.',
         'Calm explainers; reels of many short scenes.', mood=('urgent', 'serious'), look='poster'),
    # Cameras: how the photo moves.
    Part('zoom_in', 'camera', 'Push in', 'Building tension or focus on one subject.', mood=('urgent', 'serious')),
    Part('zoom_out', 'camera', 'Pull out', 'Revealing context; the end of a story.', mood=('calm', 'explainer')),
    Part('still', 'camera', 'Still', 'Photos with details that motion would crop.'),
    Part('pan_left', 'camera', 'Pan left', 'Wide photos: a crowd, a skyline, a scene with things to see.', mood=('explainer', 'calm')),
    Part('pan_right', 'camera', 'Pan right', 'Wide photos, the other way: vary it with pan left.', mood=('explainer', 'calm')),
    Part('pan_up', 'camera', 'Tilt up', 'Tall subjects: buildings, a person standing, a reveal.', mood=('serious',)),
    Part('push_face', 'camera', 'Push to face', 'A strong push toward the person in the photo, for a quote or the hook.', 'Photos without a face.',
         mood=('urgent', 'serious'), loud=True),
    # Transitions: how a scene replaces the one before.
    Part('crossfade', 'transition', 'Crossfade', 'The default between scenes.', mood=('calm', 'serious')),
    Part('cut', 'transition', 'Cut', 'Fast, urgent pacing; a sharp change of subject.', 'Calm explainers.', mood=('urgent', 'energetic')),
    Part('slide', 'transition', 'Slide', 'Moving to the next fact in a sequence.', mood=('energetic', 'explainer')),
    Part('wipe', 'transition', 'Wipe', 'A clean change of topic, edged in the accent colour.', mood=('explainer', 'serious')),
    Part('zoom_through', 'transition', 'Zoom through', 'High energy: into the next big moment.', 'Calm or sad stories.', mood=('energetic', 'urgent'), loud=True),
    # Text animations: how a headline, detail or figure arrives.
    Part('fade', 'animation', 'Fade', 'Calm, serious or sad stories; works everywhere.', mood=('calm', 'serious')),
    Part('rise', 'animation', 'Rise', 'The default for headlines and detail lines.', mood=('calm', 'explainer')),
    Part('left', 'animation', 'Slide in', 'A new development, a list of facts.', mood=('energetic', 'explainer')),
    Part('pop', 'animation', 'Pop', 'A big figure or a short, punchy hook.', 'Tragedy, deaths or injuries.', mood=('energetic',), loud=True),
    Part('wipe', 'animation', 'Wipe', 'Revealing a headline for emphasis; quotes.', mood=('serious', 'explainer')),
    Part('none', 'animation', 'No animation', 'Text that must be readable from the first frame.', 'Use rarely.'),
    Part('words', 'animation', 'Word by word', 'Headlines that build as they are read; the hook.', mood=('energetic', 'explainer')),
    Part('typewriter', 'animation', 'Typewriter', 'Quotes and statements, letter by letter.', 'Long text.', applies_to=frozenset({'quote', 'story', 'end'}),
         mood=('serious',)),
    Part('count_up', 'animation', 'Count up', 'A figure that climbs from zero to its value. For the big figure only.', 'Figures in words, scores.',
         applies_to=frozenset({'stat'}), mood=('energetic', 'explainer')),
    Part('punch_in', 'animation', 'Punch in', 'A short, strong hook that lands hard.', 'Sad news; more than one per reel.',
         mood=('energetic', 'urgent'), loud=True),
    # Emphasis: what the text does once it is in, while the photo moves. One per scene.
    Part('highlight_sweep', 'emphasis', 'Highlight sweep', 'A marker sweeps behind the key words, a second after the headline lands.',
         'Headlines with no highlighted words (becomes an underline).', mood=('explainer', 'energetic', 'serious')),
    Part('underline', 'emphasis', 'Underline', 'A line draws itself under the headline: steady, for any story.', mood=('calm', 'serious', 'explainer')),
    Part('word_pop', 'emphasis', 'Word pop', 'The highlighted words swell once for a beat: the hook, a surprising fact.',
         'Sad news; headlines with no highlighted words.', mood=('energetic',), loud=True),
    Part('pulse', 'emphasis', 'Pulse', 'The big figure beats twice so it sticks.', 'Deaths or injuries.', applies_to=frozenset({'stat'}),
         mood=('energetic', 'explainer')),
    Part('drift', 'emphasis', 'Drift', 'The text floats slowly against the camera, for depth. Quiet; suits any scene.', mood=('calm', 'serious')),
    # Exits: how the text leaves just before the next scene.
    Part('fade', 'exit', 'Fade', 'The default: the text fades with the scene.'),
    Part('fade_up', 'exit', 'Float up', 'The text lifts away: a soft handover to the next point.', mood=('calm', 'explainer')),
    Part('slide_out', 'exit', 'Slide out', 'The text slides off to the left: a brisk move to the next fact.', 'Calm or sad stories.',
         mood=('energetic', 'urgent')),
    Part('wipe_out', 'exit', 'Wipe out', 'The text is cleared away left to right, like a page turned.', mood=('serious', 'explainer')),
    # Text styles: the typeface of a role.
    Part('bold', 'text_style', 'Bold sans', 'Clear, modern headlines.'),
    Part('regular', 'text_style', 'Regular sans', 'Detail lines and captions.'),
    Part('display', 'text_style', 'Display', 'Loud, urgent headlines.', mood=('urgent', 'energetic')),
    Part('condensed', 'text_style', 'Condensed', 'Long headlines in a narrow space; politics.', mood=('serious',)),
    Part('condensed-semi', 'text_style', 'Condensed semibold', 'Labels and tags.'),
    Part('serif', 'text_style', 'Serif', 'Analysis and quotes.', mood=('calm', 'serious')),
    Part('serif-italic', 'text_style', 'Serif italic', 'Supporting lines under a serif headline.', mood=('calm',)),
)
BY_ID = {(p.kind, p.id): p for p in PARTS}
LITERALS = {'layout': LayoutId, 'camera': CameraId, 'transition': TransitionId, 'animation': AnimationId, 'emphasis': EmphasisId,
            'exit': ExitId, 'text_style': TextStyleId}


def parts(kind, scene_kind=None, has_photo=True):
    """The parts of one kind a scene can use."""
    return [p for p in PARTS if p.kind == kind and (scene_kind is None or scene_kind in p.applies_to) and (has_photo or not p.needs_photo)]


def part(kind, id):
    return BY_ID[(kind, id)]


def layout_look(layout):
    return part('layout', layout).look


@dataclass(frozen=True)
class Recipe:
    """A starting combination. The AI or the operator may change any part of any scene afterwards."""
    id: str
    label: str
    use_when: str
    layouts: dict                        # scene kind -> layout
    cameras: tuple = ('zoom_in', 'zoom_out')  # used in turn, scene by scene
    transition: str = 'crossfade'
    pacing: str = 'normal'
    look: str = 'editorial'              # the look whose tag, accent and music it starts from
    animations: dict = field(default_factory=dict)  # role -> animation
    accent: str | None = None            # its own accent colour, tag and music instead of the look's
    tag: str | None = None
    music: str | None = None
    styles: dict = field(default_factory=dict)      # role -> PartStyle fields: its fonts, text colours and line boxes
    emphasis: dict = field(default_factory=dict)    # scene kind -> what the text does once it is in
    exit: str | None = None
    mood: tuple = ()

    def layout_for(self, kind):
        return self.layouts.get(kind) or self.layouts['story']

    def public(self):
        return asdict(self)


def _same(layout):
    return {'story': layout}


RECIPES = (
    Recipe('politics', 'Politics', 'Political news, hard news and analysis.', _same('photo_panel'), look='politics', mood=('serious',)),
    Recipe('editorial', 'Editorial', 'Explainers, features and calm updates; the default.', _same('magazine'), pacing='calm', look='editorial',
           mood=('calm', 'explainer')),
    Recipe('breaking_card', 'Breaking card', 'One hard-hitting card: breaking news or a debate question over a photo.',
           _same('breaking_card'), cameras=('zoom_in',), transition='cut', look='breaking_card', mood=('urgent', 'serious'),
           animations={'headline': 'words'}, emphasis={'story': 'word_pop'}),
    Recipe('poster', 'Poster', 'One poster card over a moving background: breaking news or a strong quote.',
           _same('poster'), cameras=('still',), transition='cut', look='poster', mood=('urgent', 'serious'),
           animations={'headline': 'words'}, emphasis={'story': 'word_pop'}),
)
RECIPE_BY_ID = {r.id: r for r in RECIPES}
RETIRED_RECIPES = ('breaking', 'hot', 'clean', 'wire', 'pop_art', 'spotlight', 'boxed', 'night_desk', 'explainer', 'pulse',
                   'broadsheet', 'captioned', 'dispatch', 'gentle')
DEFAULT_RECIPE = 'editorial'
LOOK_LAYOUT = {r.look: r.layouts['story'] for r in RECIPES}  # each Reel Studio look and the layout that draws it


def catalog():
    """Everything the studio and the AI can choose from."""
    return dict(parts=[p.public() for p in PARTS], recipes=[r.public() for r in RECIPES])


def literal_values(kind):
    return set(get_args(LITERALS[kind]))
