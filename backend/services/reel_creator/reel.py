"""The reel document: a list of scenes plus a look. Simple mode fills it in; advanced mode adds styles over the look."""
import re
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from .audio_presets import known_preset

# Defaults per look; users may override the tag and accent only.
LOOKS = {
    'politics': dict(name='Politics', tag='BREAKING NEWS', accent='#e8c07a', music='daily_news'),
    'editorial': dict(name='Editorial', tag='BREAKING NEWS', accent='#d7261e', music='news_intro'),
    'breaking_card': dict(name='Breaking card', tag='BREAKING NEWS', accent='#d7261e', music='breaking_intro'),
    'poster': dict(name='Poster', tag='BREAKING NEWS', accent='#ffffff', music='news_opener'),
    # Finished images made into a reel as they are: no text, no AI. Not offered in the look picker.
    'image': dict(name='Image', tag='', accent='#ffffff', music='news_opener'),
}
MAX_SCENES = 8
RATIOS = {'9:16': 1920, '4:5': 1350, '2:3': 1620}  # design height at a 1080 design width
MAX_SECONDS = 90
REEL_SECONDS = (10., 15.)  # what a reel of auto-timed scenes lasts: long enough to read, short enough to finish
MIN_SCENE_SECONDS = 3.5
Look = Literal['politics', 'editorial', 'breaking_card', 'poster', 'image']
TextLook = Literal['politics', 'editorial', 'breaking_card', 'poster']  # the looks with text: what the AI may choose
TEXT_LOOKS = get_args(TextLook)
DEFAULT_LOOK = 'editorial'  # what a reel saved with a look that no longer exists opens as
RETIRED_LOOKS = ('breaking', 'hot', 'clean', 'wire', 'pop_art')
Motion = Literal['auto', 'zoom_in', 'zoom_out', 'none']  # auto alternates push-in and pull-out by scene
Ratio = Literal['9:16', '4:5', '2:3']
SceneKind = Literal['story', 'stat', 'quote', 'end']
# Advanced mode: elements a look draws, by role. A style overrides the look for one role; unset fields keep the look's.
Role = Literal['headline', 'detail', 'lead', 'label', 'credit', 'brand', 'logo', 'ticker', 'inset']
Face = Literal['bold', 'regular', 'display', 'condensed', 'condensed-semi', 'serif', 'serif-italic']
Anim = Literal['fade', 'rise', 'left', 'pop', 'wipe', 'none']
Transition = Literal['fade', 'cut', 'slide']
HEX = r'#[a-f0-9]{6}'


def retired_look(value, drop=()):
    """A saved reel or house style with its look renamed or removed, and any fields that went with it dropped."""
    if not isinstance(value, dict):
        return value
    value = {k: v for k, v in value.items() if k not in drop}
    if value.get('look') == 'story':  # drafts saved before the rename
        value['look'] = 'politics'
    elif value.get('look') in RETIRED_LOOKS:
        value['look'] = DEFAULT_LOOK
    return value


def hex_color(value):
    if value is not None and not re.fullmatch(HEX, value.lower()):
        raise ValueError('Choose a six-digit color')
    return value.lower() if value else None


HEADLINE_MAX = 600   # a breaking card's headline is the whole card, as long as fits; other looks fit far less and say so
HIGHLIGHT_MAX = 80   # up to three phrases, separated by |


def highlight_phrases(highlight):
    """The phrases of a highlight: several may be given, separated by |."""
    return [p for p in (' '.join(part.split()) for part in highlight.split('|')) if p]


def highlight_spans(text, highlight):
    """(start, end) of each highlighted phrase found in `text` (spacing collapsed), in order and never overlapping."""
    spans = sorted(filter(None, (highlight_span(text, phrase) for phrase in highlight_phrases(highlight))))
    out = []
    for span in spans:
        if not out or span[0] >= out[-1][1]:
            out.append(span)
    return out


def highlight_span(text, phrase):
    """(start, end) of `phrase` as whole words in `text` with its spacing collapsed, ignoring case; or None."""
    text, phrase = ' '.join(text.split()), ' '.join(phrase.split())
    if not phrase:
        return None
    match = re.search(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', text, re.IGNORECASE)
    return match.span() if match else None


class ElementStyle(BaseModel):
    """One role's overrides. None keeps the look's own value, so an empty style draws exactly the simple-mode reel."""
    model_config = ConfigDict(extra='forbid')
    font: Face | None = None
    scale: float | None = Field(default=None, ge=.7, le=1.3, allow_inf_nan=False)  # times the look's preferred size; text still shrinks to fit
    color: str | None = None
    background: str | None = None  # a box behind each line of text, or the fill of a label or ticker
    animation: Anim | None = None
    hidden: bool | None = None

    @model_validator(mode='before')
    @classmethod
    def retired_timing(cls, value):
        """Entrance delay and length were dropped: news reels keep the look's timing. Older drafts still open."""
        return {k: v for k, v in value.items() if k not in ('delay', 'duration')} if isinstance(value, dict) else value

    @field_validator('color', 'background')
    @classmethod
    def color_value(cls, value):
        return hex_color(value)

    def over(self, base):
        """This style laid over `base`: set fields win."""
        return base.model_copy(update=self.model_dump(exclude_none=True)) if base else self


Styles = dict[Role, ElementStyle]


def compact(styles):
    """Only the fields a style sets: an unset field must not read as an override when merged in the app."""
    return {role: style.model_dump(exclude_none=True) for role, style in styles.items()}


class Inset(BaseModel):
    """A second, smaller photo over the main one: the person the story is about, or a detail it turns on."""
    model_config = ConfigDict(extra='forbid')
    image_id: str
    shape: Literal['circle', 'square'] = 'circle'
    position: Literal['top_right', 'top_left', 'bottom_right', 'bottom_left'] = 'top_right'
    focal_x: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    focal_y: float = Field(default=.4, ge=0, le=1, allow_inf_nan=False)

    @field_validator('image_id')
    @classmethod
    def asset_id(cls, value):
        if not re.fullmatch(r'[a-f0-9]{32}', value):
            raise ValueError('Invalid asset ID')
        return value


class Scene(BaseModel):
    model_config = ConfigDict(extra='forbid')
    headline: str = Field(default='', max_length=HEADLINE_MAX)
    detail: str = Field(default='', max_length=160)
    image_id: str | None = None
    focal_x: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    focal_y: float = Field(default=.4, ge=0, le=1, allow_inf_nan=False)
    seconds: float | None = Field(default=None, ge=2, le=20, allow_inf_nan=False)  # None = timed by reading length
    fit: Literal['cover', 'blur'] = 'cover'  # blur: the whole photo over a blurred copy of itself, nothing cropped away
    zoom: float = Field(default=1, ge=1, le=2.5, allow_inf_nan=False)  # times the cover crop's magnification; cover fit only
    # story: headline and detail. stat: a big figure above a short label (the headline). quote: the headline
    # is the speaker's words, credited to `attribution`. end: the closing card (a question, or where the full story is).
    kind: SceneKind = 'story'
    stat: str = Field(default='', max_length=24)
    attribution: str = Field(default='', max_length=60)
    highlight: str = Field(default='', max_length=HIGHLIGHT_MAX)  # words of the headline drawn in the accent color; phrases split by |
    credit: str = Field(default='', max_length=60)  # who took or supplied the photo, e.g. 'Photo: AP'; drawn only with a photo
    # Advanced mode. Unset values follow the reel and the look.
    style: Styles = Field(default_factory=dict)  # this scene only; laid over the reel's styles
    motion: Literal['zoom_in', 'zoom_out', 'none'] | None = None
    transition: Transition | None = None  # how this scene replaces the one before it; None = crossfade
    shade: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)  # times the look's darkening behind text
    backdrop: str | None = None  # color behind a scene with no photo; None = the accent-tinted dark gradient
    # How big the photo is against the text, 0 = the look's smallest photo, 1 = its largest; None = as big as the
    # text leaves room for.
    photo_size: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    text_y: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)  # Poster: 0 highest, 1 lowest
    # The operator locked this scene: the AI director leaves it as it is. Never drawn.
    locked: bool | None = None
    inset: Inset | None = None  # a second, smaller photo over the main one
    lower_image_id: str | None = None  # Poster: the photo under the text (the scene's own photo is above it)

    @model_validator(mode='before')
    @classmethod
    def retired_fields(cls, value):
        """The text position went with the looks whose text floated over the photo; older drafts may still carry it."""
        return {k: v for k, v in value.items() if k != 'text_position'} if isinstance(value, dict) else value

    @field_validator('backdrop')
    @classmethod
    def backdrop_color(cls, value):
        return hex_color(value)

    @field_serializer('style')
    def compact_style(self, value):
        return compact(value)

    def style_for(self, reel_styles, role):
        """The merged style of one role here, or None when neither the reel nor this scene sets one."""
        base, own = reel_styles.get(role), self.style.get(role)
        return own.over(base) if own else base

    @field_validator('headline', 'detail')
    @classmethod
    def clean_text(cls, value):
        if any(ord(c) < 32 and c != '\n' for c in value):
            raise ValueError('Unsupported control character')
        return value.strip()

    @field_validator('stat', 'attribution', 'highlight', 'credit')
    @classmethod
    def clean_line(cls, value):
        if any(ord(c) < 32 for c in value):
            raise ValueError('Unsupported control character')
        return ' '.join(value.split())

    @field_validator('highlight')
    @classmethod
    def few_phrases(cls, value):
        if len(highlight_phrases(value)) > 3:
            raise ValueError('Highlight up to three phrases.')
        return ' | '.join(highlight_phrases(value)) if '|' in value else value

    @property
    def lead(self):
        """The large element above the headline, or '' for a plain story scene."""
        if self.kind == 'stat':
            return self.stat
        if self.kind == 'quote':
            return '“'
        if self.kind == 'end':
            return '?' if self.headline.rstrip().endswith('?') else '→'  # the comment button sits to the right
        return ''

    @property
    def detail_text(self):
        """A quote is credited on the detail line, before any further detail."""
        credit = '— ' + self.attribution if self.kind == 'quote' and self.attribution else ''
        return '\n'.join(filter(None, [credit, self.detail]))

    @field_validator('image_id', 'lower_image_id')
    @classmethod
    def asset_id(cls, value):
        if value is not None and not re.fullmatch(r'[a-f0-9]{32}', value):
            raise ValueError('Invalid asset ID')
        return value

    def length(self):
        """Seconds on screen: enough time to read, within a comfortable range."""
        if self.seconds is not None:
            return self.seconds
        words = len(self.headline.split()) + len(self.detail.split()) + len(self.attribution.split()) * (self.kind == 'quote') + (self.kind == 'stat' and bool(self.stat))
        return round(min(8.0, max(3.5, 2.6 + .3 * words)), 1)


def fit_lengths(scenes):
    """Each scene's seconds. Scenes timed by reading are stretched or shortened together so the reel lasts
    REEL_SECONDS; scenes given their own length keep it, and no scene drops below a readable MIN_SCENE_SECONDS."""
    lengths = [scene.length() for scene in scenes]
    auto = [i for i, scene in enumerate(scenes) if scene.seconds is None]
    if not auto:
        return lengths
    fixed = sum(lengths) - sum(lengths[i] for i in auto)
    reading = sum(lengths[i] for i in auto)
    low, high = REEL_SECONDS
    target = min(max(fixed + reading, low), high) - fixed
    if target <= 0 or abs(target - reading) < .05:
        return lengths
    scale = target / reading
    for i in auto:
        lengths[i] = round(min(20., max(MIN_SCENE_SECONDS, lengths[i] * scale)), 1)
    # Rounding each scene can leave the total a tenth off; the last auto scene takes the difference.
    drift = round(fixed + target - sum(lengths), 1)
    if drift and MIN_SCENE_SECONDS <= lengths[auto[-1]] + drift <= 20 and all(
            lengths[i] > MIN_SCENE_SECONDS for i in auto):
        lengths[auto[-1]] = round(lengths[auto[-1]] + drift, 1)
    return lengths


class Reel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: Literal[4] = 4
    look: Look = DEFAULT_LOOK
    tag: str | None = Field(default=None, max_length=24)  # None = the look's own label; '' hides it
    accent: str | None = None  # None = the look's own color
    scenes: list[Scene] = Field(default_factory=lambda: [Scene()], min_length=1, max_length=MAX_SCENES)
    brand: str = Field(default='', max_length=48)
    logo_id: str | None = None
    source: str = Field(default='', max_length=90)
    dateline: str = Field(default='', max_length=32)  # shown by Editorial
    ratio: Ratio = '2:3'
    motion: Motion = 'auto'
    show_progress: bool = True
    music: str = 'auto'  # auto = the look's own track | off | a bundled track id | custom
    music_id: str | None = None  # the uploaded audio asset when music is 'custom'
    style: Styles = Field(default_factory=dict)  # advanced mode: every scene, unless a scene sets its own

    @field_serializer('style')
    def compact_style(self, value):
        return compact(value)

    @field_validator('logo_id', 'music_id')
    @classmethod
    def asset_id(cls, value):
        return Scene.asset_id(value)

    @model_validator(mode='before')
    @classmethod
    def retired(cls, value):
        """Drafts saved with a look that was removed open as Editorial; the old Breaking LIVE badge is dropped."""
        return retired_look(value, drop=('live',))

    @field_validator('music')
    @classmethod
    def known_music(cls, value):
        return known_preset(value)

    @field_validator('accent')
    @classmethod
    def color(cls, value):
        if value is not None and not re.fullmatch(r'#[a-fA-F0-9]{6}', value):
            raise ValueError('Choose a six-digit accent color')
        return value.lower() if value else value

    @field_validator('tag', 'brand', 'source', 'dateline')
    @classmethod
    def clean_text(cls, value):
        if value is None:
            return value
        if any(ord(c) < 32 for c in value):
            raise ValueError('Unsupported control character')
        return value.strip()

    @model_validator(mode='after')
    def within_limit(self):
        if (self.music == 'custom') != (self.music_id is not None):
            raise ValueError('Choose a music file, or pick one of the built-in tracks.')
        if self.duration > MAX_SECONDS:
            raise ValueError(f'A reel can run up to {MAX_SECONDS} seconds. Remove a scene or shorten the text.')
        return self

    @property
    def duration(self):
        return round(sum(self.scene_lengths()), 1)

    def scene_lengths(self):
        return fit_lengths(self.scenes)

    @property
    def tag_text(self):
        return LOOKS[self.look]['tag'] if self.tag is None else self.tag

    @property
    def accent_color(self):
        return self.accent or LOOKS[self.look]['accent']

    @property
    def music_preset(self):
        """Bundled track id, or None for silence or an uploaded file."""
        if self.music == 'auto':
            return LOOKS[self.look]['music']
        return None if self.music in ('off', 'custom') else self.music

    @property
    def design_height(self):
        return RATIOS[self.ratio]

    def size(self, width):
        """Pixel size at this width; H.264 needs an even height."""
        return width, round(self.design_height * width / 1080 / 2) * 2

    def image_ids(self):
        """Every photo the reel draws: the scenes' own first (in order), then their insets."""
        return ([s.image_id for s in self.scenes if s.image_id] + [s.inset.image_id for s in self.scenes if s.inset]
                + [s.lower_image_id for s in self.scenes if s.lower_image_id])


HOUSE_STYLE_FIELDS = ('look', 'tag', 'accent', 'ratio', 'motion', 'show_progress', 'music', 'style')
MAX_HOUSE_STYLES = 20


class HouseStyle(BaseModel):
    """A newsroom's saved look: how its reels look, never what they say. Brand and logo are remembered separately."""
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-f0-9]{32}$')
    name: str = Field(min_length=1, max_length=40)
    look: Look = DEFAULT_LOOK
    tag: str | None = Field(default=None, max_length=24)
    accent: str | None = None
    ratio: Ratio = '2:3'
    motion: Motion = 'auto'
    show_progress: bool = True
    music: str = 'auto'
    style: Styles = Field(default_factory=dict)

    @model_validator(mode='before')
    @classmethod
    def retired(cls, value):
        return retired_look(value)

    @field_validator('name')
    @classmethod
    def clean_name(cls, value):
        if any(ord(c) < 32 for c in value) or not value.strip():
            raise ValueError('Give the house style a name.')
        return ' '.join(value.split())

    @field_serializer('style')
    def compact_style(self, value):
        return compact(value)

    @model_validator(mode='after')
    def valid_as_a_reel(self):
        if self.music == 'custom':
            raise ValueError('An uploaded music file cannot be part of a house style. Pick a built-in track.')
        reel = Reel.model_validate(self.model_dump(include=set(HOUSE_STYLE_FIELDS)))  # the same rules as a reel
        self.tag, self.accent = reel.tag, reel.accent
        return self


class DraftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=0)
    reel: Reel
    caption: str = Field(default='', max_length=8000)
    goal: Literal['engage', 'readmore'] = 'engage'
    comment: str = Field(default='', max_length=2000)  # first comment: the article link for read-more reels
    hooks: list[str] = Field(default_factory=list, max_length=4)
    source_text: str = Field(default='', max_length=120000)
    source_url: str = Field(default='', max_length=2048)
    source_title: str = Field(default='', max_length=300)  # kept so later writing reuses the article without fetching it again
    source_publisher: str = Field(default='', max_length=100)


class RenderInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(pattern=r'^[a-f0-9-]{32,36}$')
    reel: Reel
    kind: Literal['final', 'preview'] = 'final'
    caption: str = Field(default='', max_length=8000)
