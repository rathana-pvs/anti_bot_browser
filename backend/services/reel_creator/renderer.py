"""Frame renderer for news reels. Posters and videos come from the same Plan.frame()."""
import math
import re
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .reel import Reel, highlight_spans
from .acceleration import resize_photo
from .typeset import covers, draw_line, font_at, metrics, resolve, runs, text_width, wrap

DESIGN_W = 1080
OPENING_COVER_HOLD = .6  # 18 readable opening frames at 30 fps, inside the first scene
OPENING_COVER_SECONDS = 3.
CROSSFADE = .35      # seconds of background blend between scenes
SCENE_FADE = .25     # seconds text fades out before a scene ends
EXIT = .4            # seconds a composition's text takes to leave with an exit other than fade
HOLD = {'highlight_sweep': .45, 'underline': .5, 'word_pop': .5, 'pulse': 1.0}  # on-screen text motions; drift lasts the scene
CAMERA_WAIT = 1.2    # at most this long the camera holds while a composition's text arrives
DRIFT_ROLES = ('headline', 'detail', 'lead')
DRIFT = 34           # design pixels the text floats over a scene
OVERSCAN = 1.18      # background is rendered larger than the canvas so it can zoom
INK, MUTED = (17, 24, 39), (75, 85, 99)
PANEL = (12, 14, 20)                           # politics text panel
PAPER = (250, 246, 238)                        # editorial page
CARD = (0, 0, 0)                               # breaking card: the photo fades into plain black
LIGHT_PAGE = ('editorial',)                    # looks that sit on a light page: dark type, light progress track
WHITE = (255, 255, 255, 255)
LEFT = 64            # text starts here on every look
STAT_SIZES = (330, 280, 236, 196, 160, 130)  # design px tried for a stat figure, largest first
MARK_SIZES = (210, 176, 148, 124)            # the quote mark and the end card's ? or →
LEAD_GAP = 14
BOX_PAD = 14         # extra room around a line drawn on a box

# Type per look, in design px at 1080 wide: (face, preferred size, smallest size). Headline and detail
# shrink together until the block fits; the smallest sizes stay readable on a phone held at arm's length.
TYPE = {
    'politics': dict(head=('condensed', 148, 40), detail=('regular', 42, 34), label='condensed-semi', head_pitch=1.06),
    'editorial': dict(head=('serif', 124, 38), detail=('serif-italic', 42, 34), label='condensed-semi', head_pitch=1.12),
    'breaking_card': dict(head=('condensed', 132, 40), detail=('regular', 42, 34), label='condensed', head_pitch=1.04),
    # Poster: the first sentence is the big tier; the rest, under a red line, is the smaller one (also the Anton face).
    'poster': dict(head=('display', 132, 40), detail=('display', 92, 34), label='display', head_pitch=1.08),
    'image': dict(head=('display', 132, 40), detail=('display', 92, 34), label='display', head_pitch=1.08),  # draws no text
}
# Breaking card geometry, in design px: the red rule, the text beside it, the BREAKING NEWS tag (every look draws it) and
# how far the tag reaches up into the photo's fade. The inset photo's size: a circle's diameter or a square's side.
CARD_RULE_X, CARD_RULE_W, CARD_LEFT = 40, 8, 76
CARD_TAG_H, CARD_TAG_GAP, CARD_OVERLAP = 76, 24, 44
CARD_PHOTO = .55  # Politics, Editorial and Breaking card: the photo's share of the frame by default, when the headline fits beside it
BREAKING = 'BREAKING NEWS'      # the one label every look draws: a red strap above the headline
BREAKING_RED = (215, 38, 30, 255)
INSET = {'circle': 430, 'square': 340}
# Poster geometry, in design px: the card's width (centred), the text's margin inside it, the banner's height, and the
# share of the card kept as photo under the text (more when a lower photo fills it). Yellow is the poster's type; the backdrop is tinted toward NEWS_BLUE.
POSTER_W, POSTER_PAD, POSTER_BANNER, POSTER_FOOT = 900, 44, 150, .16
POSTER_PHOTO = .24  # the share of the card under the banner kept clear of text, when the text allows
POSTER_BAND = .42   # with two photos: the share of the card under the banner the text may take, when it fits
YELLOW = (255, 214, 10, 255)
GOLD = (255, 190, 50, 255)
NEWS_BLUE = (12, 52, 150)
INSET_RING = 9
# Per-word and per-letter reveal speeds, in seconds.
WORD_STEP, LETTER_STEP = .13, .035
COUNT_FRAMES = 24
NUMBER = re.compile(r'\d[\d,]*(?:\.\d+)?')


def clamp(value, low=0., high=1.):
    return max(low, min(high, value))


def ease_out(p):
    return 1 - (1 - clamp(p)) ** 3


def ease_back(p):
    p = clamp(p)
    return 1 + 2.70158 * (p - 1) ** 3 + 1.70158 * (p - 1) ** 2


def zoom_crop(photo, size, scene):
    """The part of the photo a zoomed-in cover crop keeps, placed like ImageOps.fit's centering; the photo itself at zoom 1."""
    if scene.zoom <= 1:
        return photo
    aspect = size[0] / size[1]
    w, h = (photo.height * aspect, photo.height) if photo.width / photo.height > aspect else (photo.width, photo.width / aspect)
    w, h = w / scene.zoom, h / scene.zoom
    x, y = (photo.width - w) * scene.focal_x, (photo.height - h) * scene.focal_y
    return photo.crop((round(x), round(y), round(x + w), round(y + h)))


def rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


@dataclass
class Element:
    tile: Image.Image            # RGBA
    x: int
    y: int
    start: float = 0
    dur: float = .45
    anim: str = 'fade'           # fade | rise | left | pop | wipe | blink | marquee | none
    fades_out: bool = True       # scene elements fade before the scene ends
    shine: bool = False          # periodic light sweep across the tile
    period: int = 0              # marquee: width of one repeat, in pixels
    role: str = ''               # what advanced-mode styles call this element; '' for backgrounds and rules
    source: tuple = ()           # (text, size, face, left inset) of a text line, for word and letter reveals
    cuts: tuple = ()             # words / typewriter: x positions where each word or letter ends
    frames: tuple = ()           # count_up: the figure's tiles on the way to its final value
    hold: str = ''               # what the text does once it is in: highlight_sweep | underline | word_pop | pulse | drift
    hold_at: float = 0           # when that starts, in scene time
    exit: str = ''               # how it leaves: fade_up | slide_out | wipe_out ('' fades, as always)
    base: int = 0                # baseline offset in the tile, for the underline
    mark: tuple = ()             # (left, right) of the highlighted words in the tile
    alt: object = None           # highlight_sweep: the line before its highlight is swept in
    drift: tuple = (0, 0)        # how far the text floats over the scene, in pixels, from drift_at
    drift_at: float = 0
    rule: bool = False           # a bar beside the text block, which floats with it


class Plan:
    """Layout for one reel at one output width. Built once, then sampled by time."""

    def __init__(self, reel: Reel, width: int, images: dict, logo=None, fps=30, layout=None, cameras=None, motions=None,
                 transitions=None, pace=1.0, emphases=None, exits=None, camera_waits=False, text_drift=False,
                 animate_opening=False):
        """`layout` draws every scene with that layout instead of the look's own (the composition renderer uses it).
        Beyond what a Reel stores: `cameras` {scene: camera}, `motions` {(scene, role): animation}, `transitions`
        {scene: how it replaces the one before} and `pace`, which scales every entrance (under 1 is faster);
        `emphases` {scene: what the text does once it is in}, `exits` {scene: how it leaves}, and `camera_waits`, which holds
        the camera still until the text has arrived, and `text_drift`, which floats every scene's text slowly once it is in;
        `animate_opening` lets the first scene's text arrive like the others' instead of opening finished (the video's
        first frame is still the finished card)."""
        self.reel, self.fps = reel, fps
        self.look = layout or reel.look
        self.cameras, self.motions, self.transitions, self.pace = cameras or {}, motions or {}, transitions or {}, pace
        self.emphases, self.exits, self.camera_waits, self.text_drift = emphases or {}, exits or {}, camera_waits, text_drift
        self.animate_opening = animate_opening
        self.text_ends, self.hold_ends = [], []  # per scene: when its text has arrived, and when its emphasis is done
        self._index = None
        # The next scene's opening background, for transitions; a composition draws that scene with another plan.
        self.background_of = self.background
        self.W = width
        self.s = width / DESIGN_W
        self.DH = reel.design_height
        self.H = reel.size(width)[1]
        portrait = reel.ratio == '9:16'
        # Reels cover the bottom with captions and buttons; a feed video has far less in the way.
        self.inset = 150 if portrait else 70     # top of the logo row
        self.limit = self.DH - (380 if portrait else 100)  # text must end above this line
        self.right = LEFT  # text runs the full width with the same margin on both sides, on every ratio
        self.text_w = DESIGN_W - LEFT - self.right
        self.look_type = self.type = TYPE[self.look]
        self.ink = INK + (255,) if self.look in LIGHT_PAGE else WHITE
        self.images, self.logo_path = images, logo
        self.lengths = reel.scene_lengths()
        self.starts = [sum(self.lengths[:i]) for i in range(len(self.lengths))]
        self.duration = sum(self.lengths)
        self.accent = rgb(reel.accent_color)
        self._bases, self._masks = {}, {}
        self._scene, self._bands, self._backdrops, self._card_shadow = None, {}, {}, {}
        default, self.page = self._frame()
        # Looks with a page or panel size the photo to the text each scene needs.
        self.scene_elements, self.rects, self.photo_sizes, self.text_ys = [], [], [], []
        for index, scene in enumerate(reel.scenes):
            self._index = index
            self._scene_rect, self._lead_plan, self._photo_size, self._text_y = default, None, None, None
            self._scene = self._shown(scene)
            self.type = self._type_for(scene)
            try:
                elements = self._restyle(self._layout(self._scene))
            except ValueError as exc:
                message = str(exc)
                if scene.photo_size is not None and 'too long' in message:
                    message = message.removesuffix('.') + ', or make the photo smaller.'
                raise ValueError(f'Scene {index + 1}: {message}') from None
            self.photo_sizes.append(None if self._photo_size is None else round(clamp(self._photo_size), 3))
            self.text_ys.append(None if self._text_y is None else round(clamp(self._text_y), 3))
            elements += self._restyle(self._credit(scene, elements))
            self._time_holds(index, elements)
            self.scene_elements.append(elements)
            self.rects.append(self._scene_rect)
        self._scene, self.type, self._index = None, self.look_type, None   # the identity row follows the reel's styles only
        self.rect = self.rects[0]
        self.mask = self._mask(self.rect)
        self.global_elements = self._restyle(self._identity())

    def px(self, value):
        return round(value * self.s)

    # ---- advanced-mode styles --------------------------------------------
    def _style(self, role, scene=None):
        """The role's merged style for this scene, or the reel's own while drawing the identity row."""
        scene = scene or self._scene
        return scene.style_for(self.reel.style, role) if scene else self.reel.style.get(role)

    def _hidden(self, role, scene=None):
        style = self._style(role, scene)
        return bool(style and style.hidden)

    def _ink(self, role, default):
        style = self._style(role)
        return rgb(style.color) + (255,) if style and style.color else default

    def _fill(self, role, default=None):
        style = self._style(role)
        return rgb(style.background) + (255,) if style and style.background else default

    def _face(self, role, default):
        style = self._style(role)
        return style.font if style and style.font else default

    def _shown(self, scene):
        """The scene as laid out: hidden headline or detail text gives its room to the rest."""
        update = {}
        if self._hidden('headline', scene):
            update.update(headline='', highlight='')
        if self._hidden('detail', scene):
            update.update(detail='', attribution='')
        return scene.model_copy(update=update) if update else scene

    def _type_for(self, scene):
        """The look's type with this scene's font and size overrides; the smallest sizes stay the look's."""
        kind = dict(self.look_type)
        for key, role in (('head', 'headline'), ('detail', 'detail')):
            style = self._style(role, scene)
            if style and (style.font or style.scale):
                face, preferred, smallest = kind[key]
                kind[key] = (style.font or face, max(smallest, round(preferred * (style.scale or 1))), smallest)
        label = self._style('label', scene)
        kind['label'] = label.font if label and label.font else kind['label']
        return kind

    def _restyle(self, elements):
        """Apply each role's visibility and entrance; the ticker and blinking dots keep their motion."""
        out, follows = [], {}
        for element in elements:
            style = self._style(element.role) if element.role else None
            if style and style.hidden:
                continue
            if style and style.animation and element.anim not in ('marquee', 'blink'):
                element.anim = style.animation
            motion = self.motions.get((self._index, element.role)) if element.role and self._index is not None else None
            if motion and element.anim not in ('marquee', 'blink'):
                self._set_motion(element, motion, follows)
            if self.pace != 1 and element.anim not in ('marquee', 'blink'):
                element.start, element.dur = element.start * self.pace, element.dur * self.pace
            out.append(element)
        return out

    def _set_motion(self, element, motion, follows):
        """A composition's entrance beyond the Reel ones. Lines revealed word by word or letter by letter run one after another."""
        if motion in ('words', 'typewriter') and element.source:
            text, size, face, inset = element.source
            if motion == 'words':
                ends = [m.end() for m in re.finditer(r'\S+', text)]
                step = WORD_STEP
            else:
                ends = [i + 1 for i, c in enumerate(text) if not c.isspace()]
                step = LETTER_STEP
            element.cuts = tuple(inset + math.ceil(text_width(text[:end], size, face)) for end in ends)
            element.start = max(element.start, follows.get(element.role, 0))
            element.dur = max(.45, len(ends) * step)
            follows[element.role] = element.start + element.dur
        elif motion == 'count_up' and element.role == 'lead' and element.source:
            frames = self._counting(*element.source)
            if frames:
                element.frames, element.dur = frames, 1.1
            else:  # not a number this can count: a figure written in words, a score
                motion = 'pop'
        element.anim = motion

    def _counting(self, text, size, face, color, style):
        """The figure's tiles from zero up to its value, each on a canvas the size of the final one."""
        found = NUMBER.findall(text)
        if len(found) != 1:
            return ()
        number = found[0]
        decimals = len(number.split('.')[1]) if '.' in number else 0
        value = float(number.replace(',', ''))
        final, base = self._text(text, size, color, face, **style)
        frames = []
        for k in range(COUNT_FRAMES):
            share = ease_out(k / COUNT_FRAMES)
            shown = f'{value * share:,.{decimals}f}' if ',' in number else f'{value * share:.{decimals}f}'
            tile, _ = self._text(text.replace(number, shown, 1), size, color, face, **style)
            canvas = Image.new('RGBA', final.size)
            canvas.alpha_composite(tile.crop((0, 0, min(tile.width, final.width), min(tile.height, final.height))))
            frames.append(canvas)
        return tuple(frames) + (final,)

    def _time_holds(self, index, elements):
        """Time the scene's emphasis and exit: the emphasis starts once all the text is in, one line after another."""
        texts = [e for e in elements if e.role and e.anim not in ('marquee', 'blink')]
        end = max((e.start + e.dur for e in texts), default=0)
        self.text_ends.append(end)
        rules = [e for e in elements if e.rule]
        emphasis, leave = self.emphases.get(index), self.exits.get(index) or ''
        if emphasis in ('highlight_sweep', 'word_pop') and not any(e.mark for e in texts if e.role == 'headline'):
            emphasis = 'underline'  # nothing highlighted to sweep or pop: underline the headline instead
        if emphasis == 'pulse' and not any(e.role == 'lead' for e in texts):
            emphasis = 'word_pop' if any(e.mark for e in texts if e.role == 'headline') else 'underline'
        at, done = end + .2, end
        heads = [e for e in texts if e.role == 'headline' and len(e.source) == 4]
        last_line = max(heads, key=lambda e: e.y) if heads else None  # an underline goes under the last line only
        camera = self.cameras.get(index) or self.reel.scenes[index].motion
        dx, dy = (-1, 0) if camera == 'pan_right' else (0, -1)  # against the camera's travel; never toward the Reels buttons
        for e in texts:
            e.exit = leave if e.fades_out else ''
            if (emphasis == 'drift' or self.text_drift) and e.role in DRIFT_ROLES:  # with text_drift, under any other emphasis too
                e.drift, e.drift_at = (dx * self.px(DRIFT), dy * self.px(DRIFT)), end
                for bar in rules:
                    bar.drift, bar.drift_at = e.drift, end
            if emphasis == 'drift':
                continue
            if emphasis == 'pulse' and e.role == 'lead':
                e.hold, e.hold_at = 'pulse', at
            elif emphasis in ('highlight_sweep', 'word_pop') and e.role == 'headline' and e.mark:
                e.hold, e.hold_at = emphasis, at
                at += .15
            elif emphasis == 'underline' and e is last_line:
                e.hold, e.hold_at = 'underline', at
            if e.hold in HOLD:
                done = max(done, e.hold_at + HOLD[e.hold])
            if e.alt is not None and e.hold != 'highlight_sweep':
                e.tile, e.alt = e.alt, None  # the swept highlight was not used: keep the plain line
        self.hold_ends.append(done)

    def _credit(self, scene, elements):
        """The photo credit, small and right-aligned to the text column so it stays clear of the Reels buttons.

        Editorial sets it at the photo's top edge, Politics at its bottom edge, where the photo meets the panel.
        """
        if not scene.credit or not scene.image_id or not self._scene_rect[3]:
            return []
        px, look = self.px, self.look
        text, size = self._one_line(scene.credit, 520, 26, 22, 'condensed-semi')
        tile, _ = self._text(text, size, self._ink('credit', (255, 255, 255, 225)), 'condensed-semi')  # always over the photo
        x0, y0, rw, rh, _ = self._scene_rect
        right = min(x0 + rw - px(20), px(DESIGN_W - self.right + 8))
        if look == 'editorial':
            y = y0 + px(10)
        elif look == 'poster':  # under the banner, at the top of the photo
            y = y0 + px((POSTER_BANNER if not self._hidden('label') else 0) + 12)
        else:
            y = y0 + rh - px(12) - tile.height
        y = max(px(self.inset + 110), min(y, px(self.limit) - tile.height))
        return [Element(tile, right - tile.width, y, .4, .5, 'fade', role='credit')]

    def layout(self, index):
        """Where each styled element sits in the scene preview: role boxes as fractions of the frame, smallest last."""
        settled = self.settled(index) - self.starts[index]
        boxes = {}
        for element in self.scene_elements[index] + self.global_elements:
            if not element.role or (index and element.start > settled):
                continue
            x0, y0 = max(0, element.x), max(0, element.y)
            x1, y1 = min(self.W, element.x + element.tile.width), min(self.H, element.y + element.tile.height)
            if element.anim == 'marquee':
                x0, x1 = 0, self.W
            if x1 <= x0 or y1 <= y0:
                continue
            old = boxes.get(element.role)
            boxes[element.role] = (min(x0, old[0]), min(y0, old[1]), max(x1, old[2]), max(y1, old[3])) if old else (x0, y0, x1, y1)
        out = [dict(role=role, x=round(a / self.W, 4), y=round(b / self.H, 4), w=round((c - a) / self.W, 4), h=round((d - b) / self.H, 4))
               for role, (a, b, c, d) in boxes.items()]
        return dict(boxes=sorted(out, key=lambda box: -box['w'] * box['h']), 
                    photo=self._photo_box(index), photo_size=self.photo_sizes[index],
                    text_y=self.text_ys[index])

    def _photo_box(self, index):
        """Where a croppable photo shows, as fractions of the frame, so the app can drag it; None when nothing is cropped."""
        scene, (x0, y0, rw, rh, _) = self.reel.scenes[index], self.rects[index]
        if not scene.image_id or scene.fit == 'blur' or not rw or not rh:
            return None
        width, across, down = self._camera(index, self._settled_local(index))
        # The poster's camera, so the app can draw the photo through the same window while it is dragged:
        # size is the view's share of the overscanned base; x and y, where a pan has taken it.
        view = dict(size=round(width / OVERSCAN, 4), x=None if across is None else round(across, 4), y=None if down is None else round(down, 4))
        return dict(x=round(x0 / self.W, 4), y=round(y0 / self.H, 4), w=round(rw / self.W, 4), h=round(rh / self.H, 4), view=view)

    def _settled_local(self, index):
        """The scene's own clock at its settled time, as the timeline's frame passes it to the background."""
        local = self.settled(index) - self.starts[index]
        if index == 0 and not self.animate_opening:
            length = self.lengths[0]
            local = max(0., local - OPENING_COVER_HOLD) * length / (length - OPENING_COVER_HOLD)
        return local

    @staticmethod
    def _role(role, elements):
        for element in elements:
            element.role = role
        return elements

    # ---- timeline -------------------------------------------------------
    def locate(self, t):
        t = clamp(t, 0, self.duration)
        index = 0
        for i, start in enumerate(self.starts):
            if start <= t:
                index = i
        return index, min(t - self.starts[index], self.lengths[index])

    def settled(self, index):
        """A time when this scene's text has finished animating in."""
        hold = self.hold_ends[index] + .1 if self.hold_ends and self.hold_ends[index] > 1.8 else 1.9
        leaving = EXIT if self.exits.get(index) else SCENE_FADE
        return self.starts[index] + min(hold, self.lengths[index] - leaving - .05)

    def frame(self, t):
        if 0 <= t < 1 / self.fps:
            # Put an actual later video frame into the MP4's opening, not just
            # its separate JPEG poster. Replace only frame zero; keep the rest
            # of the timeline intact. Short reels use their settled first card.
            sample = OPENING_COVER_SECONDS if self.duration > OPENING_COVER_SECONDS else self.settled(0)
            return self._timeline_frame(sample)
        return self._timeline_frame(t)

    def _timeline_frame(self, t):
        index, local = self.locate(t)
        length = self.lengths[index]
        clock = t
        opening = index == 0 and not self.animate_opening
        if opening:
            # Start with the complete first card, hold it briefly, then continue
            # smoothly. Keep the existing scene boundary and total video length.
            local = max(0., local - OPENING_COVER_HOLD) * length / (length - OPENING_COVER_HOLD)
            clock = local
        image = self.background(index, local)
        following = (self.transitions.get(index + 1) or self.reel.scenes[index + 1].transition) if index + 1 < len(self.lengths) else 'cut'
        if following != 'cut' and local > length - CROSSFADE:
            blend = ease_out((local - (length - CROSSFADE)) / CROSSFADE)
            following_image = self.background_of(index + 1, 0)
            if following == 'slide':  # the next photo pushes in from the right
                image.paste(following_image, (round(self.W * (1 - blend)), 0))
            elif following == 'wipe':  # the next photo is uncovered left to right behind an accent edge
                edge = round(self.W * blend)
                if edge:
                    image.paste(following_image.crop((0, 0, edge, self.H)), (0, 0))
                image.paste(self.accent, (max(0, edge - self.px(10)), 0, min(self.W, edge), self.H))
            elif following == 'zoom_through':  # rush into this photo while the next fades up
                k = 1 + .35 * blend
                w, h = round(self.W / k), round(self.H / k)
                left, top = (self.W - w) // 2, (self.H - h) // 2
                image = Image.blend(image.crop((left, top, left + w, top + h)).resize((self.W, self.H), Image.Resampling.BILINEAR), following_image, blend)
            else:
                image = Image.blend(image, following_image, blend)
        for element in self.scene_elements[index]:
            self._draw(image, element, local, local, length, entrance_complete=opening)
        for element in self.global_elements:
            self._draw(image, element, clock, clock, None, entrance_complete=opening)
        if self.reel.show_progress:
            self._progress(image, clock, index, local)
        return image

    # ---- background -----------------------------------------------------
    def _frame(self):
        """Where the photo sits by default: (x, y, w, h, radius) in pixels, and the color around it."""
        px = self.px
        if self.look == 'politics':   # photo on top, text panel below
            rect, page = (0, 0, DESIGN_W, round(self.DH * .52), 0), PANEL
        elif self.look == 'breaking_card':  # photo on top, fading into black
            rect, page = (0, 0, DESIGN_W, round(self.DH * .55), 0), CARD
        elif self.look == 'poster':         # a card filled by the photo, over a moving backdrop
            rect, page = self._poster_card() + (0,), NEWS_BLUE
        elif self.look == 'image':          # each scene's own image, whole; set per scene by _image
            rect, page = (0, 0, 0, 0, 0), NEWS_BLUE
        else:                         # editorial: headline on top, photo across the bottom
            top = round(self.DH * (.46 if self.reel.ratio == '9:16' else .52))
            rect, page = (0, top, DESIGN_W, self.DH - top, 0), PAPER
        return tuple(px(v) for v in rect), page

    def _mask(self, rect):
        if not rect[4] or not rect[2] or not rect[3]:
            return None
        if rect not in self._masks:
            mask = Image.new('L', (rect[2], rect[3]), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, rect[2] - 1, rect[3] - 1), rect[4], fill=255)
            self._masks[rect] = mask
        return self._masks[rect]

    def background(self, index, local):
        scene, rect = self.reel.scenes[index], self.rects[index]
        if self.look == 'image':
            return self._image_background(index, local)
        if not rect[2] or not rect[3]:
            return Image.new('RGB', (self.W, self.H), rgb(scene.backdrop) if scene.backdrop else self.page or PANEL)
        base = self._base(index)
        x0, y0, rw, rh, _ = rect
        x, y, view_w, view_h = self._view(index, local, base.width, base.height)
        photo = resize_photo(base, (rw, rh), (x, y, x + view_w, y + view_h))
        canvas = self._poster_page(index, local) if self.look == 'poster' else Image.new('RGB', (self.W, self.H), self.page)
        canvas.paste(photo, (x0, y0), self._mask(rect))
        return canvas

    def _camera(self, index, local):
        """The camera at this moment: the view's width as a multiple of the photo's box, and the base fraction
        a pan has travelled to across (x) or down (y), or None where the view follows the focal point."""
        scene = self.reel.scenes[index]
        progress = clamp(local / self.lengths[index])
        if self.camera_waits and self.text_ends:
            progress = self._after_text(index, local)
        camera = self.cameras.get(index)
        motion = scene.motion or self.reel.motion
        if camera in ('pan_left', 'pan_right', 'pan_up'):
            push = 1  # the closest steady view, so there is room to travel
        elif camera == 'push_face':
            push = 1.6 * ease_out(progress)  # a deeper push toward the face
        elif motion == 'none':
            push = .5
        else:  # simple zoom: in, out, or alternating by scene
            push = 1 - progress if motion == 'zoom_out' or (motion == 'auto' and index % 2) else progress
        width = 1.14 - .12 * push
        travel = ease_out(progress) if camera in ('pan_left', 'pan_right', 'pan_up') else 0
        # A pan travels across all the spare photo there is.
        across = 1 - travel if camera == 'pan_left' else travel if camera == 'pan_right' else None
        down = 1 - travel if camera == 'pan_up' else None
        return width, across, down

    def _view(self, index, local, base_w, base_h):
        """The part of the overscanned base the frame shows at this moment, in base pixels."""
        scene, rw, rh = self.reel.scenes[index], self.rects[index][2], self.rects[index][3]
        width, across, down = self._camera(index, local)
        view_w = rw * width
        view_h = view_w * rh / rw
        fx, fy = (.5, .5) if scene.fit == 'blur' and scene.image_id else (scene.focal_x, scene.focal_y)
        x = (base_w - view_w) * across if across is not None else clamp(fx * base_w - view_w / 2, 0, base_w - view_w)
        y = (base_h - view_h) * down if down is not None else clamp(fy * base_h - view_h / 2, 0, base_h - view_h)
        return x, y, view_w, view_h

    def _base(self, index):
        if index in self._bases:
            return self._bases[index]
        scene, rw, rh = self.reel.scenes[index], self.rects[index][2], self.rects[index][3]
        size = (round(rw * OVERSCAN), round(rh * OVERSCAN))
        path = self.images.get(scene.image_id) if scene.image_id else None
        if path:
            with Image.open(path) as source:
                photo = source.convert('RGB')
            if scene.fit == 'blur':
                base = self._blur_fill(photo, size)
            else:
                base = ImageOps.fit(zoom_crop(photo, size, scene), size, Image.Resampling.LANCZOS, centering=(scene.focal_x, scene.focal_y))
        elif scene.backdrop:
            base = Image.new('RGB', size, rgb(scene.backdrop))
        else:
            base = self._plain_background(size)
        shade = 1 if scene.shade is None else scene.shade
        base = self._poster_shade(base, index, shade) if self.look == 'poster' else self._scrim(base, shade)
        if len(self._bases) >= 3:  # long reels would otherwise hold every scene in memory
            self._bases.pop(next(iter(self._bases)))
        self._bases[index] = base
        return base

    def _blur_fill(self, photo, size):
        """The whole photo, uncropped, over a soft enlarged copy of itself."""
        w, h = size
        small = ImageOps.fit(photo, (max(1, w // 10), max(1, h // 10)), Image.Resampling.BILINEAR)
        backdrop = small.filter(ImageFilter.GaussianBlur(3)).resize(size, Image.Resampling.BICUBIC)
        backdrop = Image.blend(backdrop, Image.new('RGB', size, (0, 0, 0)), .35)
        # Sized to the frame at full zoom-in, so no edge of the photo is lost while it moves.
        front = ImageOps.contain(photo, (round(w / OVERSCAN), round(h / OVERSCAN)), Image.Resampling.LANCZOS)
        x = (w - front.width) // 2
        center = h * .5
        y = round(clamp(center - front.height / 2, 0, h - front.height))
        shadow = Image.new('L', size, 0)
        spread = max(2, round(w * .02))
        ImageDraw.Draw(shadow).rectangle((x - spread, y - spread // 2, x + front.width + spread, y + front.height + spread * 2), fill=150)
        shadow = shadow.filter(ImageFilter.GaussianBlur(spread))
        backdrop = Image.composite(Image.new('RGB', size, (0, 0, 0)), backdrop, shadow)
        backdrop.paste(front, (x, y))
        return backdrop

    def _plain_background(self, size):
        column = Image.new('RGB', (1, size[1]))
        column.putdata([(round(14 - 9 * y / size[1]), round(22 - 14 * y / size[1]), round(38 - 24 * y / size[1]))
                        for y in range(size[1])])
        base = column.resize(size)
        glow = Image.new('L', size, 0)
        ImageDraw.Draw(glow).ellipse((size[0] * .1, -size[1] * .08, size[0] * .9, size[1] * .32), fill=70)
        glow = glow.filter(ImageFilter.GaussianBlur(size[0] * .12))
        return Image.composite(Image.new('RGB', size, self.accent), base, glow)

    def _scrim(self, base, shade=1):
        """Politics' photo melts into its text panel; `shade` scales it. Editorial's photo sits under the text and needs none."""
        # (bottom fade start, end, strength), (top shade reach, strength), as shares of the photo's height. The bottom
        # reaches full color only at the photo's edge, so most of the picture stays clear; the top keeps just enough
        # shade for the logo and progress bar to read over a bright sky.
        spec = {'politics': ((.76, 1.0, 1.0), (.2, .32), PANEL),
                'breaking_card': ((.7, 1.0, 1.0), (.16, .22), CARD)}.get(self.look)
        if not spec or not shade:
            return base
        (start, end, strength), (reach, top_strength), color = spec
        strength, top_strength = min(1, strength * shade), min(1, top_strength * shade)
        height = base.height
        bottom = Image.new('L', (1, height))
        bottom.putdata([round(255 * strength * clamp((y / height - start) / (end - start))) for y in range(height)])
        top = Image.new('L', (1, height))
        top.putdata([round(255 * top_strength * clamp(1 - y / (height * reach))) for y in range(height)])
        mask = ImageChops.lighter(bottom, top).resize(base.size)
        return Image.composite(Image.new('RGB', base.size, color), base, mask)

    # ---- element drawing ------------------------------------------------
    def _after_text(self, index, local):
        """The camera's progress when it holds while the text arrives, then sets off gently and keeps a steady pace."""
        length = self.lengths[index]
        wait = min(self.text_ends[index], CAMERA_WAIT, length * .35)
        p = clamp((local - wait) / (length - wait))
        ramp = .25  # speeds up over the first quarter, so the move never starts with a jolt
        return (p * p / (2 * ramp) if p < ramp else p - ramp / 2) / (1 - ramp / 2)

    def _draw(self, image, element, local, clock, scene_length, entrance_complete=False):
        if not entrance_complete and local < element.start:
            return
        p = 1 if entrance_complete or not element.dur else (local - element.start) / element.dur
        tile, x, y, alpha = element.tile, element.x, element.y, 1.
        if element.alt is not None:
            tile = self._swept(element, local)
        match element.anim:
            case 'fade':
                alpha = ease_out(p)
            case 'rise':
                alpha, y = ease_out(p), y + round((1 - ease_out(p)) * self.px(36))
            case 'left':
                x -= round((1 - ease_out(p)) * (x + tile.width))
            case 'pop':
                k = .45 + .55 * ease_back(p)
                size = (max(1, round(tile.width * k)), max(1, round(tile.height * k)))
                x, y = x + (tile.width - size[0]) // 2, y + (tile.height - size[1]) // 2
                tile, alpha = tile.resize(size, Image.Resampling.BILINEAR), clamp(p * 4)
            case 'wipe':
                width = round(tile.width * ease_out(p))
                if width < 1:
                    return
                tile = tile.crop((0, 0, width, tile.height))
            case 'punch_in':  # arrives large and settles, with a little overshoot
                k = 1 + .38 * (1 - ease_back(p)) if p < 1 else 1
                size = (max(1, round(tile.width * k)), max(1, round(tile.height * k)))
                x, y = x + (tile.width - size[0]) // 2, y + (tile.height - size[1]) // 2
                tile, alpha = tile.resize(size, Image.Resampling.BILINEAR), clamp(p * 3)
            case 'words' | 'typewriter' if element.cuts and p < 1:
                tile = self._revealed(tile, element.cuts, p, element.anim == 'words')
                if tile is None:
                    return
            case 'count_up' if element.frames:
                tile, alpha = element.frames[min(len(element.frames) - 1, round(clamp(p) * (len(element.frames) - 1)))], clamp(p * 4)
            case 'marquee':
                x -= round((clock * self.px(110)) % element.period)
            case 'blink':
                alpha = .3 + .7 * (.5 + .5 * math.sin(2 * math.pi * 1.3 * clock))
        underline = None
        if element.drift != (0, 0) and p >= 1 and local > element.drift_at:
            span = max(.1, (scene_length or local + 1) - element.drift_at)
            q = clamp((local - element.drift_at) / span)
            q = q * q * (3 - 2 * q)  # sets off and settles gently
            x, y = x + round(element.drift[0] * q), y + round(element.drift[1] * q)
        if element.hold and p >= 1 and local >= element.hold_at:
            tile, x, y, underline = self._held(element, tile, x, y, local, scene_length)
        if scene_length is not None and element.fades_out:
            if element.exit:
                r = clamp((scene_length - local) / EXIT)
                if r < 1:
                    q = 1 - r
                    if element.exit == 'fade_up':
                        alpha, y = alpha * ease_out(r), y - round(ease_out(q) * self.px(48))
                    elif element.exit == 'slide_out':
                        x -= round(q * q * (x + tile.width))
                    elif element.exit == 'wipe_out':  # the line is cleared from the left
                        cut = round(tile.width * ease_out(q))
                        if cut >= tile.width:
                            return
                        tile, x = tile.crop((cut, 0, tile.width, tile.height)), x + cut
                        underline = None
            else:
                alpha *= clamp((scene_length - local) / SCENE_FADE)
        if alpha <= 0:
            return
        if underline:  # (left, top, width, thickness) from the tile's corner, so it travels with the text
            left, top, width, thick = underline
            self._underline(image, (x + left, y + top, x + left + width, y + top + thick), alpha)
        if element.shine and (phase := (clock % 5) / .8) < 1:
            tile = self._shine(tile, phase)
        if alpha < 1:
            tile = tile.copy()
            tile.putalpha(tile.getchannel('A').point([round(i * alpha) for i in range(256)]))
        image.paste(tile, (x, y), tile)

    @staticmethod
    def _revealed(tile, cuts, p, fade_newest):
        """The line up to the current word or letter; with words, the newest one fades in."""
        q = clamp(p) * len(cuts)
        done = int(q)
        shown = Image.new('RGBA', tile.size)
        if done:
            shown.paste(tile.crop((0, 0, cuts[done - 1], tile.height)), (0, 0))
        if fade_newest and done < len(cuts):
            left = cuts[done - 1] if done else 0
            piece = tile.crop((left, 0, cuts[done], tile.height))
            piece.putalpha(piece.getchannel('A').point([round(i * (q - done)) for i in range(256)]))
            shown.alpha_composite(piece, (left, 0))
        return shown if done or fade_newest else None

    def _swept(self, element, local):
        """highlight_sweep: the plain line, with the highlight's marker swept in left to right once the text is in."""
        q = clamp((local - element.hold_at) / HOLD['highlight_sweep']) if element.hold_at else 0
        if q <= 0:
            return element.alt
        if q >= 1:
            return element.tile
        pad = self.px(12)
        left, right = element.mark[0] - pad, element.mark[1] + pad
        cut = max(0, round(left + (right - left) * ease_out(q)))
        tile = element.alt.copy()
        tile.paste(element.tile.crop((0, 0, cut, tile.height)), (0, 0))
        return tile

    def _held(self, element, tile, x, y, local, scene_length):
        """What the text does once it is in. Returns the tile, where it goes, and an underline to draw (or None)."""
        hold = element.hold
        q = clamp((local - element.hold_at) / HOLD[hold])
        if hold == 'underline':
            text, size, face, inset = element.source
            width = round(text_width(text, size, face) * ease_out(q))
            return tile, x, y, (inset, element.base + self.px(14), width, max(2, self.px(8))) if width > 0 else None
        if hold == 'pulse':  # two gentle beats
            k = 1 + .08 * abs(math.sin(2 * math.pi * q)) if q < 1 else 1
            return (*self._scaled(tile, x, y, k), None)
        if hold == 'word_pop' and 0 < q < 1:
            k = 1 + .12 * math.sin(math.pi * q)
            pad = self.px(11) if element.alt is not None or self._marker() else self.px(3)  # a marker box reaches past the letters
            left, right = max(0, element.mark[0] - pad), min(tile.width, element.mark[1] + pad)
            word = tile.crop((left, 0, right, tile.height))
            big, bx, by = self._scaled(word, left, 0, k)
            out = Image.new('RGBA', (tile.width + 2 * pad * 2, tile.height + 2 * pad * 2))
            out.alpha_composite(tile, (2 * pad, 2 * pad))
            clear = Image.new('RGBA', word.size)
            out.paste(clear, (left + 2 * pad, 2 * pad))  # the word itself is drawn larger on top
            out.alpha_composite(big, (bx + 2 * pad, by + 2 * pad))
            return out, x - 2 * pad, y - 2 * pad, None
        return tile, x, y, None

    @staticmethod
    def _scaled(tile, x, y, k):
        size = (max(1, round(tile.width * k)), max(1, round(tile.height * k)))
        return tile.resize(size, Image.Resampling.BILINEAR), x + (tile.width - size[0]) // 2, y + (tile.height - size[1]) // 2

    def _underline(self, image, box, alpha):
        draw = ImageDraw.Draw(image, 'RGBA')
        draw.rounded_rectangle(box, max(1, self.px(4)), fill=self.accent + (round(255 * alpha),))

    @staticmethod
    def _shine(tile, phase):
        band = Image.new('L', tile.size, 0)
        w, h = tile.size
        left = -.35 * w + phase * 1.7 * w
        ImageDraw.Draw(band).polygon([(left, 0), (left + .28 * w, 0), (left + .28 * w - .3 * h, h), (left - .3 * h, h)], fill=150)
        light = Image.new('RGBA', tile.size, (255, 255, 255, 255))
        light.putalpha(ImageChops.multiply(band, tile.getchannel('A')))
        return Image.alpha_composite(tile, light)

    def _progress(self, image, t, index, local):
        draw = ImageDraw.Draw(image, 'RGBA')
        accent, light = self.accent + (255,), self.look in LIGHT_PAGE
        if self.look == 'politics':  # segmented: one bar per scene
            count, gap, height = len(self.lengths), self.px(8), max(3, self.px(7))
            y = self.px(46 if self.reel.ratio == '9:16' else 22)
            width = (self.W - 2 * self.px(40) - gap * (count - 1)) / count
            for i in range(count):
                x0 = self.px(40) + i * (width + gap)
                draw.rounded_rectangle((x0, y, x0 + width, y + height), height // 2, fill=(255, 255, 255, 80))
                fill = 1 if i < index else clamp(local / self.lengths[i]) if i == index else 0
                if fill > 0:
                    draw.rounded_rectangle((x0, y, x0 + max(height, width * fill), y + height), height // 2,
                                           fill=WHITE if self.look == 'politics' else accent)
        else:  # one continuous line
            height = max(4, self.px(12))
            draw.rectangle((0, 0, self.W, height), fill=(0, 0, 0, 40 if light else 120))
            draw.rectangle((0, 0, round(self.W * clamp(t / self.duration)), height), fill=accent)

    # ---- tiles ----------------------------------------------------------
    def _text(self, text, size, color, face=True, stroke=0, shadow=True, spacing=0, mark=None, box=None, marker=None):
        """One line of text as a transparent tile; returns (tile, baseline offset).

        mark is a (start, end) span drawn in the accent color, or on an accent marker where color alone would not read.
        box is drawn behind the letters (advanced mode); callers shift the tile left by BOX_PAD so the text stays put.
        """
        if box:
            tile, base = self._text(text, size, color, face, stroke, False, spacing, mark, marker=marker)
            inset, cap = self.px(BOX_PAD), -font_at(max(1, round(size)), resolve(text, face)).getbbox('H', anchor='ls')[1]
            boxed = Image.new('RGBA', (tile.width + 2 * inset, tile.height))
            # Cap height to just under the baseline, so stacked lines do not cover each other's letters.
            ImageDraw.Draw(boxed).rounded_rectangle((self.px(4), max(0, base - cap - self.px(8)), boxed.width - 1 - self.px(4),
                                                     min(boxed.height - 1, base + self.px(14))), self.px(10), fill=box)
            boxed.alpha_composite(tile, (inset, 0))
            return boxed, base
        pad = self.px(8) + stroke
        size = max(1, round(size))
        face = resolve(text, face)
        ascent, descent = metrics(size, face)
        width = math.ceil(text_width(text, size, face)) + spacing * len(text) + 2 * pad
        base = pad + ascent
        tile = Image.new('RGBA', (width, base + descent + pad + self.px(3)))
        draw = ImageDraw.Draw(tile)
        if spacing and text.isascii():
            x = pad
            for char in text:
                if shadow:
                    draw_line(draw, (x, base + self.px(3)), char, size, (0, 0, 0, 130), face)
                x += draw_line(draw, (x, base), char, size, color, face) + spacing
            return tile, base
        if shadow and not stroke:
            draw_line(draw, (pad, base + self.px(3)), text, size, (0, 0, 0, 130), face)
        elif shadow:  # outlined poster type also casts a hard drop shadow
            draw_line(draw, (pad + self.px(3), base + self.px(5)), text, size, (0, 0, 0, 170), face, stroke_width=stroke, stroke_fill=(0, 0, 0, 170))
        if not mark:
            draw_line(draw, (pad, base), text, size, color, face, stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
            return tile, base
        accent = self.accent + (255,)
        marker = self._marker() if marker is None else marker
        for left, right, marked in self._segments(text, mark):
            piece = text[left:right]
            if not piece.strip():
                continue
            x = pad + text_width(text[:left], size, face)
            if marked and marker:
                cap = -font_at(size, face).getbbox('H', anchor='ls')[1]
                pad_x = self.px(10)
                draw.rounded_rectangle((x - pad_x, base - cap - self.px(10), x + text_width(piece, size, face) + pad_x,
                                        base + self.px(12)), self.px(6), fill=accent)
            fill = (self._ink_on(self.accent) if marker else accent) if marked else color
            draw_line(draw, (x, base), piece, size, fill, face, stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
        return tile, base

    @staticmethod
    def _segments(text, mark):
        """(start, end, highlighted) pieces of a line, for one (start, end) span or a list of them."""
        spans = [mark] if isinstance(mark[0], int) else sorted(mark)
        out, at = [], 0
        for start, end in spans:
            if start > at:
                out.append((at, start, False))
            out.append((start, end, True))
            at = end
        if at < len(text):
            out.append((at, len(text), False))
        return out

    def _marker(self):
        """Light pages set highlights on an accent block when the accent is too pale to read as type."""
        r, g, b = self.accent
        return (self.look in LIGHT_PAGE and .2126 * r + .7152 * g + .0722 * b > 150)

    def _box(self, size, color, radius=0):
        size = (max(1, size[0]), max(1, size[1]))  # a hairline at a small preview width still draws one pixel
        tile = Image.new('RGBA', size)
        ImageDraw.Draw(tile).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius, fill=color)
        return tile

    def _stack(self, lines, size, color, x, top, start, step=.12, face=True, pitch=1.3, anim='rise', marks=None, role='', **style):
        """Left-aligned lines from `top` (line-box top). Returns elements and the y below the last line.

        With a role, its advanced-mode color and line box apply.
        """
        elements, step_px = [], round(size * pitch)
        color, box = (self._ink(role, color), self._fill(role)) if role else (color, None)
        if box:
            style = {**style, 'box': box}
        sweep = self._index is not None and self.emphases.get(self._index) == 'highlight_sweep'
        for k, line in enumerate(lines):
            mark = marks[k] if marks else None
            tile, base = self._text(line, size, color, face, mark=mark, **({**style, 'marker': True} if sweep and mark else style))
            baseline = top + k * step_px + round(size * 1.0)
            left = x - self.px(8) - style.get('stroke', 0) - (self.px(BOX_PAD) if box else 0)
            inset = self.px(8) + style.get('stroke', 0) + (self.px(BOX_PAD) if box else 0)
            sized, resolved = max(1, round(size)), resolve(line, face)
            first, last = (mark[0][0], mark[-1][1]) if mark else (0, 0)  # word pop and the sweep cover every highlight on the line
            span = (inset + round(text_width(line[:first], sized, resolved)), inset + round(text_width(line[:last], sized, resolved))) if mark else ()
            alt = self._text(line, size, color, face, **style)[0] if sweep and mark else None
            elements.append(Element(tile, left, baseline - base, start + k * step, .45, anim, role=role,
                                    source=(line, sized, resolved, inset), base=base, mark=span, alt=alt))
        return elements, top + len(lines) * step_px

    def _lead(self, x, y, start, centered=False, **style):
        """The scene's large figure, quote mark or end-card sign, as planned by _fit. Returns (element, height)."""
        mark, face, size, height, rise = self._lead_plan
        color = self._ink('lead', self.accent + (255,))
        tile, base = self._text(mark, size, color, face, **style)
        left = (self.px(DESIGN_W - self.right + LEFT) - tile.width) // 2 if centered else x - self.px(8) - style.get('stroke', 0)
        return Element(tile, left, y - (base - rise), start, .5, 'pop', role='lead', source=(mark, size, face, color, style)), height

    def _headline(self, lines, size, color, x, top, start, **style):
        """The scene's lead (figure or mark) if it has one, then the headline with its highlighted words."""
        out = []
        if self._lead_plan:
            element, height = self._lead(x, top, max(0, start - .1), **{key: value for key, value in style.items() if key in ('stroke', 'shadow')})
            out.append(element)
            top += height + (self.px(LEAD_GAP) if lines else 0)
        elements, bottom = self._stack(lines, size, color, x, top, start, face=self.type['head'][0],
                                       pitch=self.type['head_pitch'], marks=self._highlights(lines), role='headline', **style)
        return out + elements, bottom

    def _details(self, lines, size, color, x, top, start, step=.1, pitch=1.38):
        return self._stack(lines, size, color, x, top, start, step=step, face=self.type['detail'][0],
                           pitch=pitch, anim='fade', role='detail', shadow=False)

    # ---- looks ----------------------------------------------------------
    def _layout(self, scene):
        return getattr(self, '_' + self.look)(scene)

    def _fit(self, headline, detail, width, avail, head=None, detail_type=None, det_pitch=1.38, gap=16, lead=True, max_head_lines=5,
             max_detail_lines=4):
        """Largest type, headline and detail shrinking together, whose block fits `avail` design px.

        head/detail_type are (face, preferred, smallest) design sizes, by default the look's own. With `lead`,
        the scene's large figure or mark sits above the headline and is counted in the block; it shrinks first.
        Returns pixel-space (head_lines, head_size, detail_lines, detail_size, height); sizes are 0 for absent text.
        """
        px = self.px
        (hface, h0, h1), (dface, d0, d1) = head or self.type['head'], detail_type or self.type['detail']
        if self._fill('headline') or self._fill('detail'):  # a line box reaches BOX_PAD past the letters on each side
            width -= 2 * BOX_PAD
        mark = self._scene.lead if lead and not self._hidden('lead') else ''
        if not headline and not detail and not mark:
            return [], 0, [], 0, 0
        runs(headline, 10, hface)  # a character no font has is its own error, not 'too long'
        runs(detail, 10, dface)
        steps = max(1, (max(h0 - h1, d0 - d1) + 1) // 2)
        sizes = STAT_SIZES if self._scene.kind == 'stat' else MARK_SIZES
        for lead_size in (sizes if mark else (0,)):
            plan = self._lead_plan_for(mark, lead_size, width) if mark else None
            if mark and not plan:
                continue
            lead_h = plan[3] + (px(LEAD_GAP) if headline or detail else 0) if plan else 0
            for k in range(steps + 1):
                size, detail_size = round(h0 - (h0 - h1) * k / steps), round(d0 - (d0 - d1) * k / steps)
                try:
                    hl = wrap(headline, px(size), px(width), max_head_lines, hface) if headline else []
                    dl = wrap(detail, px(detail_size), px(width), max_detail_lines, dface) if detail else []
                except ValueError:
                    continue
                height = lead_h + (len(hl) * round(px(size) * self.type['head_pitch'])
                                   + ((px(gap) if hl else 0) + len(dl) * round(px(detail_size) * det_pitch) if dl else 0))
                if height <= px(avail):
                    if lead:
                        self._lead_plan = plan
                    return hl, px(size), dl, px(detail_size), height
        if mark and not any(self._lead_plan_for(mark, size, width) for size in sizes):
            raise ValueError('the figure is too wide. Shorten it.')
        raise ValueError('the text is too long for this layout. Shorten it.')

    def _lead_plan_for(self, mark, size, width):
        """(text, face, pixel size, glyph height, glyph top above the baseline) if the mark fits `width` design px."""
        head = self.type['head'][0]
        face = 'serif' if mark == '“' else head if self._scene.kind == 'stat' else head if covers(mark, head) else 'serif'
        face = resolve(mark, face)
        if text_width(mark, self.px(size), face) > self.px(width):
            return None
        _, top, _, bottom = font_at(self.px(size), face).getbbox(mark, anchor='ls')
        return mark, face, self.px(size), bottom - top, -top

    def _highlights(self, lines):
        """Per line, the (start, end) spans of the scene's highlighted phrases on it, or None."""
        spans = highlight_spans(' '.join(lines), self._scene.highlight)
        marks, offset = [], 0
        for line in lines:
            here = [(max(a, offset) - offset, min(b, offset + len(line)) - offset) for a, b in spans]
            marks.append([(a, b) for a, b in here if a < b] or None)
            offset += len(line) + 1
        return marks

    def _label(self, text, size, fg, bg, radius, height, pad, face=None):
        """A filled label (strap) holding one line of text."""
        tile, base = self._text(text, size, fg, face or self.type['label'], shadow=False)
        box = self._box((tile.width + 2 * self.px(pad) - 2 * self.px(8), self.px(height)), bg, self.px(radius))
        # Center the letters, not the font's line box: caps sit on the baseline.
        box.alpha_composite(tile, (self.px(pad) - self.px(8), (box.height + round(size * .7)) // 2 - base))
        return box

    @property
    def _has_tag(self):
        return not self._hidden('label')

    def _breaking_tag(self, x, y):
        """The red BREAKING NEWS strap, the same on every look, in its advanced-mode colors and font."""
        fill = self._fill('label', BREAKING_RED)
        ink = self._ink('label', self._ink_on(fill[:3]) if fill is not BREAKING_RED else WHITE)
        tile = self._label(BREAKING, self.px(52), ink, fill, 0, CARD_TAG_H, 22, face=self._face('label', 'condensed'))
        return Element(tile, x, y, 0, .45, 'wipe', role='label')

    def _bare(self, scene):
        """A scene with no photo on a page look: the page itself, rather than an empty photo frame."""
        return not scene.image_id and (scene.kind == 'end' or not scene.backdrop)

    def _ink_on(self, color):
        r, g, b = color
        return (12, 12, 12, 255) if .2126 * r + .7152 * g + .0722 * b > 150 else WHITE

    def _usual_photo(self, scene, chosen, usual, fallback, fit):
        """Fit the text beside the photo: the size set for the scene; else the photo at CARD_PHOTO of the frame (`usual`,
        the line between photo and text in design px); else, when the headline is too long for the rest even at its
        smallest readable size, the photo sized to the text (`fallback`). `fit(line, set)` fits the text for a line.
        Returns the fitted text and the chosen line (None = sized to the text)."""
        if chosen is not None or self._bare(scene):
            return *fit(chosen if chosen is not None else fallback, chosen is not None), chosen
        try:
            return *fit(usual, True), usual
        except ValueError:
            return *fit(fallback, False), None

    def _chosen_split(self, scene, smallest, largest):
        """Where the scene's own photo size puts the line between photo and text, in design px; None = the look decides."""
        if scene.photo_size is None or self._bare(scene):
            return None
        return round(smallest + scene.photo_size * (largest - smallest))

    @staticmethod
    def _credit_line(scene):
        """The only line drawn under a headline: a quote's speaker. Every look is headline only."""
        return '— ' + scene.attribution if scene.kind == 'quote' and scene.attribution else ''

    def _politics(self, scene):
        """Photo on top, a solid text panel below: the BREAKING NEWS tag and the headline, as large as the room allows.
        No detail line: the headline is the scene (a quote keeps its credit). The photo takes what the text leaves."""
        px = self.px
        header = 48 + (CARD_TAG_H + CARD_TAG_GAP if self._has_tag else 0)  # the panel's top margin and the tag
        low, high = round(self.DH * .30), round(self.DH * .66)  # a long headline may take most of the frame
        chosen = self._chosen_split(scene, low, high)
        limit = self.limit - 16  # large letters reach below their line pitch
        fit = lambda split, set_: self._fit(scene.headline, self._credit_line(scene), self.text_w,
                                            limit - split - header - (24 if set_ else 0), det_pitch=1.4, gap=24, max_head_lines=16)
        hl, hs, dl, ds, block, chosen = self._usual_photo(scene, chosen, round(self.DH * CARD_PHOTO), low, fit)
        if not block:
            return []
        if self._bare(scene):  # no photo: the panel is the whole frame and the text sits in the middle of it
            split = max(self.inset + 100, round((self.inset + 100 + limit - header - block / self.s) / 2))
            self._scene_rect = (0, 0, self.W, 0, 0)
        else:
            split = chosen or max(low, min(high, round(limit - header - block / self.s - 24)))
            self._scene_rect = (0, 0, self.W, px(split), 0)
            self._photo_size = (split - low) / (high - low)
        top = split + header
        out = [self._breaking_tag(px(LEFT), px(split + 48))] if self._has_tag else []
        lines, y = self._headline(hl, hs, WHITE, px(LEFT), px(top), .3, step=.2, shadow=False)
        out += lines
        if dl:
            details, y = self._details(dl, ds, (226, 230, 236, 255), px(LEFT), y + px(24), .5 + len(hl) * .2, step=.15, pitch=1.4)
            out += details
        self._add_inset(scene, out, self._below_identity, split - 30)  # on the photo, above the panel
        return out

    def _breaking_card(self, scene):
        """Photo on top fading into black; below it a red tag, a red rule beside the text, and a long caps headline with
        red key words, as large as the room allows. No detail line: the headline is the card (a quote keeps its credit).
        An inset photo (circle or square) sits over the main one. The photo takes what the text leaves."""
        px, accent = self.px, self.accent + (255,)
        right = 44
        width = DESIGN_W - CARD_LEFT - right
        header = CARD_TAG_H + CARD_TAG_GAP if self._has_tag else 0
        low, high = round(self.DH * .32), round(self.DH * .64)  # a long headline may take most of the card
        chosen = self._chosen_split(scene, low, high)
        limit = self.limit - 24  # large caps reach below their line pitch; keep the last line's tails inside the safe area
        fit = lambda split, _: self._fit(scene.headline.upper(), self._credit_line(scene), width,
                                         limit - split + CARD_OVERLAP - header, det_pitch=1.36, gap=22, max_head_lines=16)
        hl, hs, dl, ds, block, chosen = self._usual_photo(scene, chosen, round(self.DH * CARD_PHOTO), low, fit)
        if not block:
            return []
        if self._bare(scene):  # no photo: black from top to bottom, the text in the middle of what is free
            top = max(self.inset + 140, round((self.inset + 140 + limit - header - block / self.s) / 2))
            split = top + CARD_OVERLAP
            self._scene_rect = (0, 0, self.W, 0, 0)
        else:
            split = chosen or max(low, min(high, round(limit - header - block / self.s + CARD_OVERLAP)))
            self._scene_rect = (0, 0, self.W, px(split), 0)
            self._photo_size = (split - low) / (high - low)
            top = split - CARD_OVERLAP
        out = []
        y = px(top)
        if header:
            out.append(self._breaking_tag(px(CARD_LEFT), y))
            y += px(header)
        lines, y = self._headline(hl, hs, WHITE, px(CARD_LEFT), y, .25, step=.18, shadow=False)
        follows = {}
        for element in lines:
            if element.role == 'headline' and element.source:
                self._set_motion(element, 'words', follows)  # the card builds word by word as it is read
        out += lines
        if dl:
            details, y = self._details(dl, ds, (214, 218, 224, 255), px(CARD_LEFT), y + px(22), follows.get('headline', .5), pitch=1.36)
            out += details
        bottom = max(e.y + e.tile.height - px(10) for e in out)
        out.insert(0, Element(self._box((px(CARD_RULE_W), bottom - px(top)), accent), px(CARD_RULE_X), px(top), 0, .45, 'wipe', rule=True))
        self._add_inset(scene, out, self._below_identity, top - 30)  # above the tag
        return out

    @property
    def _below_identity(self):
        """The first free line under the logo and brand row, in design px."""
        identity = bool(self.reel.brand) or (self.logo_path and not self._hidden('logo'))
        return self.inset + (104 + 34 if identity else 10)

    def _add_inset(self, scene, out, upper, lower, left=44, right=DESIGN_W - 44):
        """Every look: the scene's inset photo over its main photo, between `upper` and `lower` and `left` and `right` design px."""
        if scene.inset and not self._hidden('inset') and (self.look in ('breaking_card', 'poster') or not self._bare(scene)):
            inset = self._inset(scene.inset, upper, lower, left, right)
            if inset:
                out.append(inset)

    def _inset(self, inset, upper, lower, left=44, right=DESIGN_W - 44):
        """The inset photo, ringed in white, at its corner of the main photo; None when its file is gone."""
        path = self.images.get(inset.image_id)
        if not path:
            return None
        px = self.px
        size = min(INSET[inset.shape], max(200, lower - upper))
        y = lower - size if inset.position.startswith('bottom') and lower - size >= upper else upper
        x = left if inset.position.endswith('left') else right - size
        side, ring = px(size), max(2, px(INSET_RING))
        with Image.open(path) as source:
            photo = ImageOps.fit(source.convert('RGB'), (side - 2 * ring, side - 2 * ring), Image.Resampling.LANCZOS,
                                 centering=(inset.focal_x, inset.focal_y))
        pad = px(18)  # room for the shadow
        tile = Image.new('RGBA', (side + 2 * pad, side + 2 * pad))
        k = 4  # shapes are drawn large and scaled down, so the round edge is smooth
        shape = Image.new('L', (side * k, side * k), 0)
        draw = ImageDraw.Draw(shape)
        inner = Image.new('L', (side * k, side * k), 0)
        if inset.shape == 'circle':
            draw.ellipse((0, 0, side * k - 1, side * k - 1), fill=255)
            ImageDraw.Draw(inner).ellipse((ring * k, ring * k, (side - ring) * k - 1, (side - ring) * k - 1), fill=255)
        else:
            draw.rectangle((0, 0, side * k - 1, side * k - 1), fill=255)
            ImageDraw.Draw(inner).rectangle((ring * k, ring * k, (side - ring) * k - 1, (side - ring) * k - 1), fill=255)
        shape = shape.resize((side, side), Image.Resampling.LANCZOS)
        inner = inner.resize((side, side), Image.Resampling.LANCZOS).crop((ring, ring, side - ring, side - ring))
        shadow = Image.new('L', tile.size, 0)
        shadow.paste(shape.point(lambda v: v * 150 // 255), (pad, pad + px(6)))
        tile.putalpha(shadow.filter(ImageFilter.GaussianBlur(px(10))))
        ringed = Image.new('RGBA', (side, side), (255, 255, 255, 255))
        ringed.putalpha(shape)
        tile.alpha_composite(ringed, (pad, pad))
        face = photo.convert('RGBA')
        face.putalpha(inner)
        tile.alpha_composite(face, (pad + ring, pad + ring))
        return Element(tile, px(x) - pad, px(y) - pad, .15, .5, 'pop', role='inset')

    def _one_line(self, text, width, pref, floor, face=True):
        """One line at the largest size that fits `width` design px; shortened with an ellipsis if even the smallest cannot."""
        for size in range(pref, floor - 1, -2):
            if text_width(text, self.px(size), face) <= self.px(width):
                return text, self.px(size)
        size, shown = self.px(floor), text
        while len(shown) > 1 and text_width(shown.rstrip() + '…', size, face) > self.px(width):
            shown = shown[:-1]
        return shown.rstrip() + '…', size

    def _editorial(self, scene):
        """Magazine page: the BREAKING NEWS tag and the headline on top, as large as the room allows (a quote keeps its
        credit under a hairline); the photo fills the rest."""
        px = self.px
        logo = self.logo_path and not self._hidden('logo')
        brand = self.reel.brand and not self._hidden('brand')
        top = self.inset + (104 + 28 if logo else 44 + 28 if brand else 0)  # just below the logo and brand row
        text_top = top + (CARD_TAG_H + CARD_TAG_GAP + 4 if self._has_tag else 0)
        low, high = round(self.DH * .42), round(self.DH * .74)  # a long headline may push the photo down to a strip
        chosen = self._chosen_split(scene, high, low)        # the photo is below the text: a bigger photo starts higher
        fit = lambda photo_top, _: self._fit(scene.headline, self._credit_line(scene), self.text_w,
                                             self.limit - 16 - text_top if self._bare(scene) else photo_top - 56 - text_top,
                                             det_pitch=1.4, gap=46, max_head_lines=16)
        hl, hs, dl, ds, block, chosen = self._usual_photo(scene, chosen, round(self.DH * (1 - CARD_PHOTO)), high, fit)
        if not block:
            return []
        bare = self._bare(scene)
        if bare:  # no photo: the page alone, the text block moved to the middle of it
            shift = max(0, round((self.limit - text_top - block / self.s) / 2) - 40)
            top, text_top, photo_top = top + shift, text_top + shift, self.DH
        else:
            photo_top = chosen or max(low, min(high, round(text_top + block / self.s + 56)))
            self._photo_size = (high - photo_top) / (high - low)
        # A bare page has no photo strip at all; rounding must not leave a sliver for the camera to crop.
        self._scene_rect = (0, px(photo_top), self.W, 0 if bare else self.H - px(photo_top), 0)
        out = [self._breaking_tag(px(LEFT), px(top))] if self._has_tag else []
        lines, y = self._headline(hl, hs, INK + (255,), px(LEFT), px(text_top), .2, shadow=False)
        out += lines
        if dl:
            out.append(Element(self._box((px(self.text_w), px(2)), (17, 24, 39, 70)), px(LEFT), y + px(16), .3 + len(hl) * .1, .5, 'wipe', role='detail'))
            details, y = self._details(dl, ds, MUTED + (255,), px(LEFT), y + px(36), .4 + len(hl) * .1, pitch=1.4)
            out += details
        if not bare:  # on the photo below the text, above what Reels covers when the strip is tall enough
            self._add_inset(scene, out, photo_top + 30, min(self.DH - 20, max(self.limit, photo_top + 260)))
        return out

    # ---- poster ---------------------------------------------------------
    def _poster_card(self):
        """The card, in design px: (x, y, w, h). Centred, below the logo and brand row, clear of what Reels covers."""
        top = self._below_identity
        bottom = self.DH - (190 if self.reel.ratio == '9:16' else 50)
        return (DESIGN_W - POSTER_W) // 2, top, POSTER_W, bottom - top

    @staticmethod
    def _poster_tiers(headline):
        """The big first sentence and the smaller rest; one tier when the text has one sentence or a short opening."""
        match = re.match(r'(.+?[.!?][”"’]?)\s+(\S.*)$', headline.strip(), re.S)
        if not match or len(match.group(1)) < 12 or len(match.group(1)) > .7 * len(headline):
            return headline.strip(), ''
        return match.group(1), match.group(2)

    def _poster(self, scene):
        """A poster card over a moving backdrop: a red banner with yellow BREAKING NEWS, the photo filling the card, and the
        headline in big yellow caps, centred, outlined in black: its first sentence large, the rest smaller under a red line.
        A quote wears its quotation marks and keeps its credit. The text sits low, keeping the photo above it; a lower photo
        fills the card under it. No inset: the poster is two photos at most."""
        px = self.px
        cx, cy, cw, ch = self._poster_card()
        banner = POSTER_BANNER if not self._hidden('label') else 0
        width = cw - 2 * POSTER_PAD
        lower = self.images.get(scene.lower_image_id) if scene.lower_image_id else None
        upper = cy + banner + 36
        # With a lower photo the card under the banner is split into two photos of the same height, and the text sits
        # centred on the line between them; without one, the photo fills the card and the text sits low.
        mid = cy + banner + (ch - banner) // 2
        bottom = min(cy + ch - (60 if lower else round(ch * POSTER_FOOT)), self.limit - 16)
        photo_h = mid - cy if lower else ch
        self._scene_rect = (px(cx), px(cy), px(cw), px(photo_h), 0)
        big, small = self._poster_tiers(scene.headline.upper())
        if scene.kind == 'quote':  # the marks are part of the poster's quote; no big mark above it
            big, small = ('“' + big, small + '”') if small else ('“' + big + '”', '')
        credit = '— ' + scene.attribution.upper() if scene.kind == 'quote' and scene.attribution else ''
        room = bottom - upper - (70 if credit else 0)
        # The headline's Size (advanced mode) scales both tiers; enlarged text may use the whole card under the banner.
        style = self._style('headline')
        scale = style.scale if style and style.scale else 1
        face, d0, d1 = self.look_type['detail']
        fit = dict(det_pitch=1.1, gap=54, lead=scene.kind in ('stat', 'end'), max_head_lines=10, max_detail_lines=16,
                   detail_type=(face, max(d1, round(d0 * scale)), d1))
        try:  # keep the top of the photo (the faces) clear; only a very long or enlarged headline may climb into it
            if scale > 1:
                raise ValueError
            # With two photos the text keeps to a middle band, so as much of each photo shows above it as below it.
            band = round((ch - banner) * POSTER_BAND) - (70 if credit else 0) if lower else room - round(ch * POSTER_PHOTO)
            hl, hs, dl, ds, block = self._fit(big, small, width, min(room, band), **fit)
        except ValueError:
            hl, hs, dl, ds, block = self._fit(big, small, width, room, **fit)
        out = []
        if banner:
            out.append(self._poster_banner(px(cx), px(cy), px(cw)))
        if not block:
            if lower:
                out.insert(0, self._poster_lower(lower, px(cx), px(mid), px(cw), px(cy + ch) - px(mid), px(0)))
            return out
        height = round(block / self.s) + (70 if credit else 0)
        # Text position (its own setting, so a photo size saved under another look cannot move it): 0 top, 1 lowest.
        span = max(0, bottom - height - upper)
        if lower:
            top = max(upper, min(round(mid - height / 2), bottom - height))
        else:
            top = bottom - height
        if scene.text_y is not None:
            top = upper + round(scene.text_y * span)
        self._text_y = (top - upper) / span if span else None
        if lower:
            # Both photos darken the same way toward the line between them: the top one from above the text, the lower one
            # until below it. The text reads, no seam shows, and each photo shows as much of itself.
            reach = min(max(mid - top, top + height - mid, 60) + 40, mid - cy - banner, cy + ch - mid)
            self._bands[self._index] = None  # shaded below by an exact mirror of the lower photo's fade, not on the photo itself
            out.insert(0, self._poster_lower(lower, px(cx), px(mid), px(cw), px(cy + ch) - px(mid), px(reach)))
            out.insert(1, self._poster_fade(px(cx), px(mid) - px(reach), px(cw), px(reach)))
        else:
            self._bands[self._index] = ((top - 40 - cy) / photo_h, (top + height + 30 - cy) / photo_h)
        stroke = max(2, px(6))
        if self._lead_plan:
            element, height = self._lead(px(LEFT), px(top), 0, centered=True, stroke=stroke)
            out.append(element)
            top += round(height / self.s) + LEAD_GAP
        follows = {}
        lines, y = self._stack(hl, hs, YELLOW, px(cx + POSTER_PAD), px(top), .25, step=.18, face=self.type['head'][0],
                               pitch=self.type['head_pitch'], marks=self._poster_marks(hl, scene), role='headline', stroke=stroke, shadow=True)
        if dl:
            rule_w = round(width * .72)
            out.append(Element(self._box((px(rule_w), max(2, px(6))), BREAKING_RED), px(cx + (cw - rule_w) // 2), y + px(18), .2, .45, 'wipe'))
            more, y = self._stack(dl, ds, YELLOW, px(cx + POSTER_PAD), y + px(54), .5, step=.18, face=self.type['detail'][0],
                                  pitch=1.1, marks=self._poster_marks(dl, scene), role='headline', stroke=stroke, shadow=True)
            lines += more
        center = px(cx + cw / 2)
        for element in lines:
            element.x = center - element.tile.width // 2
            if element.source:
                self._set_motion(element, 'words', follows)  # the poster builds word by word as it is read
        out += lines
        if credit:
            text, size = self._one_line(credit, width, 52, 34, 'condensed')
            tile, base = self._text(text, size, self._ink('detail', WHITE), 'condensed', stroke=max(1, px(3)), shadow=False)
            out.append(Element(tile, center - tile.width // 2, y + px(16), follows.get('headline', .5), .45, 'fade', role='detail'))
        return out

    def _poster_lower(self, path, x, y, width, height, reach):
        """The poster's lower photo: cropped to its half of the card and darkened for `reach` px below the line between the
        photos, mirroring how the top photo darkens above it."""
        with Image.open(path) as source:
            photo = ImageOps.fit(source.convert('RGB'), (max(1, width), max(1, height)), Image.Resampling.LANCZOS, centering=(.5, .45))
        alpha = Image.new('L', (1, height))
        alpha.putdata([round(255 * (1 - self._seam_dark(k, reach))) for k in range(height)])
        tile = Image.composite(photo, Image.new('RGB', photo.size, (0, 0, 0)), alpha.resize((width, height))).convert('RGBA')
        return Element(tile, x, y, 0, .4, 'fade', fades_out=False)

    def _poster_marks(self, lines, scene):
        """Highlighted phrases on each line of one tier, wherever they fall."""
        spans = highlight_spans(' '.join(lines), scene.highlight)
        marks, offset = [], 0
        for line in lines:
            here = [(max(a, offset) - offset, min(b, offset + len(line)) - offset) for a, b in spans]
            marks.append([(a, b) for a, b in here if a < b] or None)
            offset += len(line) + 1
        return marks

    def _poster_banner(self, x, y, width):
        """The red banner across the card's top, gold-edged, with BREAKING NEWS in yellow."""
        px, height = self.px, self.px(POSTER_BANNER)
        fill = self._fill('label', BREAKING_RED)
        tile = Image.new('RGBA', (width, height))
        column = Image.new('RGBA', (1, height))
        r, g, b, _ = fill
        column.putdata([(min(255, round(r * (1.12 - .45 * k / height))), round(g * (1.12 - .45 * k / height)),
                         round(b * (1.12 - .45 * k / height)), 255) for k in range(height)])
        tile.alpha_composite(column.resize((width, height)))
        edge = max(2, px(5))
        draw = ImageDraw.Draw(tile)
        draw.rectangle((0, 0, width, max(1, px(4))), fill=GOLD)
        draw.rectangle((0, height - edge, width, height), fill=GOLD)
        glow = Image.new('RGBA', (width, height))  # the gold edge glows into the red
        ImageDraw.Draw(glow).rectangle((0, height - edge - px(10), width, height), fill=GOLD[:3] + (120,))
        tile.alpha_composite(glow.filter(ImageFilter.GaussianBlur(px(8))))
        face = self._face('label', 'display')
        text, size = self._one_line(BREAKING, POSTER_W - 70, 130, 40, face)
        words, base = self._text(text, size, self._ink('label', YELLOW), face, stroke=max(1, px(4)), shadow=True)
        tile.alpha_composite(words, ((width - words.width) // 2, (height - edge + round(size * .72)) // 2 - base))
        return Element(tile, x, y, 0, .4, 'fade', fades_out=False, role='label')

    def _poster_fade(self, x, y, width, height):
        """Black over the bottom of the top photo, darkest at the line between the photos: the lower photo's fade, mirrored."""
        alpha = Image.new('L', (1, height))
        alpha.putdata([round(255 * self._seam_dark(height - k, height)) for k in range(height)])
        tile = Image.new('RGBA', (width, height), (0, 0, 0, 255))
        tile.putalpha(alpha.resize((width, height)))
        return Element(tile, x, y, 0, .4, 'fade', fades_out=False)

    def _seam_dark(self, distance, reach):
        """How dark a poster photo is `distance` px from the line between the two photos: darkest at the line, easing to the
        text's shade, then clearing over the last part of `reach`."""
        fade = max(1, round(reach * .35))
        if distance >= reach:
            return 0
        if distance > reach - fade:
            return .62 * (reach - distance) / fade
        return .62 + .36 * clamp(1 - distance / max(1, reach - fade)) ** 2

    def _poster_shade(self, base, index, shade):
        """The photo darkens behind the text band and a little below it, so yellow type reads anywhere."""
        band = self._bands.get(index, (.45, .84))
        if not shade or band is None:
            return base
        top, bottom = band
        height = base.height
        ramp = []
        for k in range(height):
            f = k / height
            if f < top - .12:
                v = 0
            elif f < top:
                v = .62 * (f - top + .12) / .12
            elif f < bottom:
                v = .62 + (.3 * clamp((f - top) / max(.01, 1 - top)) if bottom > 1 else 0)  # darkest at a seam below
            else:
                v = .62 - .3 * clamp((f - bottom) / .15)
            ramp.append(round(255 * min(1, v * shade)))
        mask = Image.new('L', (1, height))
        mask.putdata(ramp)
        return Image.composite(Image.new('RGB', base.size, (0, 0, 0)), base, mask.resize(base.size))

    def _poster_page(self, index, local):
        """The moving backdrop behind the card: the scene's photo, blurred and tinted blue, drifting under a slow light sweep."""
        if index not in self._backdrops:
            scene, size = self.reel.scenes[index], (round(self.W * 1.3), round(self.H * 1.3))
            path = self.images.get(scene.image_id) if scene.image_id else None
            if path:
                with Image.open(path) as source:
                    small = ImageOps.fit(source.convert('RGB'), (max(1, size[0] // 12), max(1, size[1] // 12)), Image.Resampling.BILINEAR)
            else:
                small = self._plain_background((max(1, size[0] // 12), max(1, size[1] // 12)))
            small = small.filter(ImageFilter.GaussianBlur(2))
            tinted = Image.blend(ImageOps.grayscale(small).convert('RGB'), Image.new('RGB', small.size, NEWS_BLUE), .55)
            tinted = ImageChops.screen(tinted, Image.new('RGB', small.size, (10, 30, 90)))
            if len(self._backdrops) >= 2:
                self._backdrops.pop(next(iter(self._backdrops)))
            self._backdrops[index] = tinted.resize(size, Image.Resampling.BICUBIC)
        back = self._backdrops[index]
        p = clamp(local / self.lengths[index])
        spare_x, spare_y = back.width - self.W, back.height - self.H
        zoom = 1 - .08 * p                                   # a slow push, drifting sideways and up
        view_w, view_h = self.W * zoom, self.H * zoom
        x0 = spare_x * (.15 + .7 * p) + (self.W - view_w) / 2
        y0 = spare_y * (.6 - .3 * p) + (self.H - view_h) / 2
        canvas = back.resize((self.W, self.H), Image.Resampling.BILINEAR, box=(x0, y0, x0 + view_w, y0 + view_h))
        sweep = Image.new('L', (self.W, self.H), 0)          # a soft band of light crossing the backdrop
        band_x = round((-.4 + 1.8 * ((local / 4.0) % 1)) * self.W)
        ImageDraw.Draw(sweep).polygon([(band_x, 0), (band_x + self.W * .18, 0), (band_x - self.W * .12, self.H),
                                        (band_x - self.W * .3, self.H)], fill=70)
        sweep = sweep.filter(ImageFilter.GaussianBlur(self.px(40)))
        canvas = Image.composite(Image.new('RGB', canvas.size, (200, 220, 255)), canvas, sweep)
        x, y, w, h = (self.px(v) for v in self._poster_card())
        if (x, y, w, h) not in self._card_shadow:
            shadow = Image.new('L', (self.W, self.H), 0)
            ImageDraw.Draw(shadow).rectangle((x - self.px(6), y, x + w + self.px(6), y + h + self.px(22)), fill=170)
            self._card_shadow[(x, y, w, h)] = shadow.filter(ImageFilter.GaussianBlur(self.px(24)))
        return Image.composite(Image.new('RGB', canvas.size, (0, 0, 0)), canvas, self._card_shadow[(x, y, w, h)])

    # ---- image reel -----------------------------------------------------
    def _image(self, scene):
        """A finished image filling the whole frame, edge to edge, with no text. Pick the reel's ratio to match the image so
        nothing is cropped (the app does this when a reel is made from images)."""
        self._scene_rect = (0, 0, self.W, self.H, 0) if scene.image_id and self.images.get(scene.image_id) else (0, 0, 0, 0, 0)
        return []

    def _image_background(self, index, local):
        """The scene's finished image, whole: it fills the frame and is never cut, because such images carry their own
        text to the edges. When its shape differs from the frame, its edge rows or columns are stretched into the gap
        so it still fills with no backdrop. Pushes in very slowly inside a small margin; dark without an image."""
        scene = self.reel.scenes[index]
        path = self.images.get(scene.image_id) if scene.image_id else None
        if not path:
            return Image.new('RGB', (self.W, self.H), rgb(scene.backdrop) if scene.backdrop else (10, 12, 18))
        if index not in self._bases:
            with Image.open(path) as source:
                self._bases[index] = self._image_page(ImageOps.exif_transpose(source).convert('RGB'), scene)
            if len(self._bases) > 3:
                self._bases.pop(next(iter(self._bases)))
        base = self._bases[index]
        motion = scene.motion or self.reel.motion
        p = ease_out(clamp(local / self.lengths[index]))
        zoom = 1.0 if motion == 'none' else 1.012 - .012 * p if motion == 'zoom_out' or (motion == 'auto' and index % 2) else 1 + .012 * p
        view_w, view_h = base.width / zoom, base.height / zoom
        x0, y0 = (base.width - view_w) / 2, (base.height - view_h) / 2
        return base.resize((self.W, self.H), Image.Resampling.BILINEAR, box=(x0, y0, x0 + view_w, y0 + view_h))

    IMAGE_MARGIN = .012  # the push-in reaches into this border, so the image itself stays whole

    def _image_page(self, image, scene):
        """The frame-shaped page for an image reel: the image inside a thin border the push-in uses, cut by at most a
        sliver when its shape is close to the frame's, otherwise shown whole with its edge rows or columns stretched."""
        W, H = self.W, self.H
        inner = round(W / (1 + 2 * self.IMAGE_MARGIN)), round(H / (1 + 2 * self.IMAGE_MARGIN))
        scale = max(inner[0] / image.width, inner[1] / image.height)
        if image.width * scale > inner[0] * 1.03 or image.height * scale > inner[1] * 1.03:
            scale = min(inner[0] / image.width, inner[1] / image.height)  # covering would cut text: show it whole
        size = max(1, round(image.width * scale)), max(1, round(image.height * scale))
        photo = image.resize(size, Image.Resampling.LANCZOS)
        if size[1] > H:  # taller than the page: keep the focal part
            top = round((size[1] - H) * scene.focal_y)
            photo, size = photo.crop((0, top, size[0], top + H)), (size[0], H)
        page = Image.new('RGB', (W, H))
        x, y = (W - size[0]) // 2, (H - size[1]) // 2
        page.paste(photo, (x, y))
        def smear(edge, size):  # an edge row or column, softened along its length so details do not streak
            soft = edge.resize((max(1, edge.width // 24), 1) if edge.height == 1 else (1, max(1, edge.height // 24)), Image.Resampling.BOX)
            return soft.resize(size, Image.Resampling.BILINEAR)
        if y > 0:  # stretch the edge rows into the bands above and below
            page.paste(smear(photo.crop((0, 0, size[0], 1)), (size[0], y)), (x, 0))
            page.paste(smear(photo.crop((0, size[1] - 1, size[0], size[1])), (size[0], H - y - size[1])), (x, y + size[1]))
        if x > 0:
            page.paste(smear(page.crop((x, 0, x + 1, H)), (x, H)), (0, 0))
            page.paste(smear(page.crop((x + size[0] - 1, 0, x + size[0], H)), (W - x - size[0], H)), (x + size[0], 0))
        return page

    def _identity(self):
        """Logo and brand name: present for the whole reel."""
        px, out, x = self.px, [], 56
        right = DESIGN_W - 56
        if self.logo_path and not self._hidden('logo'):
            with Image.open(self.logo_path) as raw:
                logo = ImageOps.contain(raw.convert('RGBA'), (px(104), px(104)), Image.Resampling.LANCZOS)
            out.append(Element(logo, px(x), px(self.inset), 0, .7, 'pop', fades_out=False, shine=True, role='logo'))
            x += 104 + 22
        if self.reel.brand:  # the whole width that is left, on a single line
            face = self._face('brand', 'condensed')
            text, size = self._one_line(self.reel.brand, right - x, 56, 30, face)
            tile, base = self._text(text, size, self._ink('brand', self.ink), face, shadow=self.look not in LIGHT_PAGE)
            middle = px(self.inset) + (px(104) if self.logo_path and not self._hidden('logo') else px(44)) // 2
            out.append(Element(tile, px(x - 8), middle + round(size * .36) - base, .15, .5, 'rise', fades_out=False, role='brand'))
        return out
