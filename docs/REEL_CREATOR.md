# Reel Creator

Local news-reel maker in **Studio Center → Reel Creator**. It writes, lays out and
renders on this machine. Only the AI writing step sends content to an online service (Gemini, with
your saved key). Photos, rendering and previews stay on the computer and never publish.

## Simple mode

1. **Paste** a news link or the article text. Optionally choose a look and add photos (up to eight).
   Photos can also be pasted: copy an image in a browser (**Copy image**) and press **Ctrl+V** in Reel
   Studio; nothing needs saving first. In the editor, a pasted photo fills the selected scene when it has
   none, and is otherwise added like chosen photos.
2. **Create reel.** A new reel is one scene: a single headline that tells the whole story, with no end
   card. The first photo is its photo and a second becomes its inset (a Poster's lower photo). The AI
   returns that headline plus two alternatives. Every
   scene must be backed by a verbatim passage of the article; drafts that invent numbers or links are
   rejected and retried once.
3. **Edit** in place: pick **2:3** (the default), **9:16** or **4:5**, swap the hook, edit scene text, reorder or delete
   scenes, change a scene's photo, set a brand name, logo and source line, choose music, and switch
   the progress line. Adding photos or **+ Scene** later writes text for the new scenes from the same
   article, continuing the story rather than repeating it. The phone preview shows the selected scene
   as it will render and updates as you type.
4. **Use as** under the preview picks what the reel becomes:
   - **Photo**: the scene selected in the preview, fully drawn, as a 1080-wide JPEG at its own ratio
     (**4:5** by default, or **9:16**) with no progress bar. No video render is needed. **Use for photo
     post** adds it to the Posts draft as a feed post with the caption and optional first comment;
     **Save photo** exports the JPEG.
   - **Reel**: **Create video** (final 1080 wide) or **Quick preview** (540 wide). A finished video stays
     on screen until you edit the reel. **Use for Reel** sends it to the Posts draft as a Reel for both
     9:16 and 4:5, with the caption and optional first comment. **Save video** exports the MP4.
   - **Live**: the same reel rendered for a broadcast, with no progress bar (a loop would show it restarting).
     It is its own render, so **Create Live video** first. **Use for
     Live** opens Create → Live with the video, the headline as the Live title, the caption, and the
     read-more link as the pinned comment; choose accounts and playback there.
   Choose accounts and post now or schedule from the draft.

The post caption is never written automatically: press **Generate caption** when the reel is ready
(or write your own), and use the refresh icon to rewrite it. Captions and more hooks are separate small
requests: they read the first 4,000 characters of the article, and a caption also reads the reel's current
headlines. Each AI request logs its token counts as `Gemini usage` in the backend log.

A link is read once, when the reel is created. More hooks, captions and added scenes are written
from that saved article text, so the website is not contacted again.

Every finished video also gets a cover image: the complete first frame, saved next to the
MP4 as `reel_<id>.jpg` and used as the video's poster in the studio.

New MP4 exports replace frame zero with a still image sampled at 3 seconds.
Only that single frame changes; frame one onward follows the existing timeline,
with no change to video duration or audio timing. Reels of 3 seconds or less use
their settled first card instead. The same image is saved as the JPEG cover.
Existing exports must be rendered again.

Drafts save automatically. Brand name, logo and source are remembered for new reels.

## Photo credits

A scene with a photo has a **Photo credit** field (for example "Photo: AP" or "Handout", up to 60 characters). It is
drawn small on the photo, right-aligned to the text column so it never sits under the Reels buttons: just above
at the photo's bottom edge on Politics, and at its top edge on Editorial. Scenes without a photo show no credit. In
advanced mode **Photo credit** can be recolored or hidden.

## House styles

**Save style** (next to the label) keeps the reel's look as a named house style: look, label, accent, ratio, photo
motion, progress line, music and advanced styles. It never keeps words, photos, per-scene settings or the brand
(brand, logo and source are remembered separately), and an uploaded music file is not part of it. Pick a house
style from the same menu to apply it to the reel, or as a chip on the first screen: the reel is then written for
that look and styled as saved. The menu shows the style in use, with a button to delete it; reels already made keep
their look. Up to 20 styles, each with its own name.

## Updating a developing story

**Update story** (top of the editor) takes the updated article or its link and rewrites the reel as a **new**
reel, so the one already made, and any video of it, stays as it is. The same number of scenes is written for the
same look; every scene's photo, credit, settings and styles stay in place, and the end card keeps its own. By
default the label becomes **UPDATE** and the date the new article's (or today's). The caption and first comment are
cleared, since they described the earlier version: check the scenes, then generate a new caption. The new
article is read once, like any other.

## Advanced mode

Switch **Simple / Advanced** at the top right once a reel exists (the choice is remembered on this computer).
Advanced mode adds a **Style** panel under the scenes. It edits the same reel: the look still lays out every
scene, keeps text inside the Reels safe area and shrinks it to fit; styles only override what the look draws.
A reel with no styles renders exactly as in simple mode, and AI rewrites change the words but keep the styles.

Advanced mode stays a news-reel tool, not a general video editor: it tunes the newsroom looks rather than
offering a free canvas, timeline, keyframes or extra layers.

Pick **All scenes** or the selected **Scene N**, then an element. You can also **click an element on the phone
preview**: that switches to advanced mode and selects it (brand and logo for all scenes, the rest for the
scene shown). The click targets come from `POST /api/reel-creator/layout?scene=N`, which returns each element's box
as fractions of the frame.

| Element | Font | Size | Color | Background | Entrance | Hide |
| --- | --- | --- | --- | --- | --- | --- |
| Headline, Quote credit | ✓ | 70–130 % of the look's size (on a Poster both lines) | ✓ | a box behind each line | ✓ | ✓ (its room goes to the photo or the other text) |
| Figure / mark (the big figure, quote mark, end-card ? or →) | | | ✓ | | ✓ | ✓ |
| BREAKING NEWS tag | ✓ | | ✓ | fill of the tag or banner | ✓ | ✓ |
| Inset photo (not on Poster) | | | | | ✓ | ✓ |
| Brand, Logo | Brand | | Brand | | ✓ | ✓ |

Entrance is the animation (fade, rise, slide from left, pop, wipe or appear); its timing stays the look's. The first
scene opens fully drawn, so its entrances are not played. A scene's own setting wins over the reel's; **Use the reel style** removes it, and
a scene can show an element the reel hides. Brand and logo are shown for the whole reel and are styled
for all scenes. **Accent** (all scenes) recolors the look's accent.

Per scene: photo motion (zoom in, zoom out or still, instead of the reel's), how it **comes in** (crossfade, slide
or cut), **shade** (0–200 % of the look's darkening where the photo meets the panel, on Politics), a background
color when it has no photo, and its length (auto from reading time, or 2–20 s). **Reset scene style** clears all
of these for the scene.

The document stores styles as `Reel.style` and `Scene.style` (role → overrides; unset fields are left out) and
`Scene.motion`, `transition`, `shade`, `backdrop` and `photo_size` (unset is `null`).

## Goal: engage or read more

Pick the reel's goal before creating it (and change it later; nothing is rewritten until you ask).
The goal steers the hook headline, the scene text and the caption.

| Goal | Aim | Hook and scenes | Caption | First comment |
| --- | --- | --- | --- | --- |
| Engage | people share their own view | a neutral, thought-provoking question or real tension; balanced facts | ends with one genuine open question | none |
| Read more | people open the article | a curiosity gap from a real, specific fact; the explanation is left to the article | short, ends by pointing to the first comment | one line plus the article link |

Captions never contain a link (Facebook reduces reach for outbound links). For **Read more**, **Generate caption**
also writes the first comment, adding the article address when the reel came from a link; with pasted text
you paste the link into the comment box yourself. **Use for post** sends the comment to the posting draft's
first-comment field. The AI is told not to use engagement bait ("like if", "tag a friend").

## Looks

Three looks, each its own composition, not a recolor: **Politics**, **Editorial** and **Breaking card**. They borrow
newsroom conventions (a photo over a text panel; a magazine page with a serif deck; a breaking-news card) without copying
any outlet's branding. The same layout adapts to every ratio (9:16, 4:5 and 2:3): text stays above the area Facebook
covers on Reels (9:16) and uses the extra room on 4:5 and 2:3. Text
runs the full width with the same margin on both sides on every ratio, so on 9:16 the Reels like, comment and share
buttons may sit over the right end of the lower lines.

Every look draws the same red BREAKING NEWS tag above the headline and no other label (the tag can be
restyled or hidden in Style as "BREAKING NEWS tag"; there is no label to type). Every look is headline only: no detail line is drawn (a quote keeps its "— speaker" credit), and the AI writes no
detail. A headline may run to 600 characters. It starts large (about 108–132 px at 1080 wide, depending on the face),
first takes room from the photo (down to about 30 % of the frame in Politics, 32 % in Breaking card, a strip at the
bottom in Editorial) and only then shrinks, to as small as about 40 px.

| Look | For | Layout | Type |
| --- | --- | --- | --- |
| Politics | political news, hard news and analysis | photo on top fading into a solid text panel with the red BREAKING NEWS tag and the headline, segmented progress | Barlow Condensed headline |
| Breaking card | one hard-hitting card, as a still photo post or a short video | photo on top fading into black; a red BREAKING NEWS tag, a red rule beside the text and a long caps headline with up to three red phrases; an optional round or square inset photo in any corner of the photo | Barlow Condensed headline and tag |
| Poster | one poster card, as a short video or a still photo post | a card centred over a moving, blurred, blue-tinted copy of the photo with a light sweep; a red banner with yellow BREAKING NEWS; the photo above, an optional lower photo below, and between them a big yellow caps headline outlined in black: its first sentence large, the rest smaller under a red line | Anton headline and banner |
| Editorial | explainers, features and calm updates (the default) | cream page: the red BREAKING NEWS tag and the headline on top; the photo fills the lower part; Economist-style magazine page | Source Serif Bold headline |

**Poster** is also meant for a single scene. The card sits inside the Reels safe area over a backdrop that keeps
moving (the scene's photo, blurred and tinted blue, drifting under a slow light sweep), so a one-card reel is never a
frozen frame; its music defaults to Alert desk. The headline's first sentence is the big line and the rest is set
smaller under a short red line; a quote scene wears its quotation marks and keeps its "— speaker" credit. Under the
scene, **Lower photo** chooses or pastes a second photo for the part of the card under the text (a second photo given
when writing becomes it); without one, the scene's photo fills the whole card. When Poster is chosen before writing, the
AI writes one card: a punchy 4–12 word first sentence, then 15–45 words of context, with the same quotation and
attribution rules as the Breaking card. The AI never chooses this look by itself.

**Image reels** (Studio → From my images) turn finished images into a reel with no article, no AI and no added text.
Each image is one scene that fills the whole frame, edge to edge, exactly as it is, pushing in very gently (or Still);
the reel takes the ratio closest to the first image's shape (9:16, 2:3 or 4:5) so nothing is cut off, starts without a
progress bar and plays the look's music. Each scene's length is set in the scene list (4 seconds unless changed). The
look picker hides the other looks for an image reel, and Style offers only the logo, brand and photo credit. Images are
shown as supplied: the reel adds nothing to what they say, so check any claim in them before posting.

**Breaking card** is meant for a single scene. When it is chosen before writing, the AI writes one card: a headline
of 40–80 words in several short sentences, keeping every claim's attribution as the article gives it, never
putting words in a named person's mouth that the article does not quote, and ending on a neutral open question for
Engage. The card is all headline: there is no detail line (a quote keeps its "— speaker" credit) and no end card. The
headline can run to 600 characters; it is set as large as the card allows, and a long one takes room from the photo
(down to 32% of the height) before its type shrinks. A second photo given when writing becomes the card's **inset**; under the scene, the small
round button picks or changes the inset, and its shape (circle or square) and corner can be changed or the inset
removed; the clipboard button next to it pastes a copied photo as the inset. Politics and Editorial scenes with a photo
get the same inset row: there the inset sits on the scene's photo (above the panel in Politics, on the lower photo in
Editorial) and moves to the photo's top when a bottom corner has no room. Ctrl+V replaces the selected scene's main
photo and never adds a scene. In a video the first scene
opens finished, so a one-card reel is the still card with the photo slowly pushing in. The AI never chooses this look
by itself. Other looks keep the usual short headlines.

Drafts and house styles saved with a look that has been removed (Breaking, Hot, Clean, Wire, Pop Art) open as
Editorial; their words, photos and settings are kept.

On both looks a scene with no photo (and no background color) shows the page alone, its text moved toward the
middle, instead of an empty photo frame. The source line is left out wherever it would repeat the brand name.

All looks fade scenes into each other, push or pull the photo slowly, animate the logo in with a
periodic shine. Text is English; characters the bundled font lacks are reported instead of drawn as boxes. Without a photo a scene gets a dark background
tinted with the look's accent color. Text is sized to fit its layout; if it cannot, the preview says
which scene is too long. The photo grows when a scene's text is short and shrinks to make room when it is long.
In advanced mode, **Photo size** moves the line between photo and text within the look's range (Politics 40–58% of
the height, Editorial 34–58%); the text shrinks to the room left, and the preview says when even that is not
enough.

A photo that does not suit the frame (for example a tall photo in the Politics photo panel) loses its top and bottom when
cropped. The frame button on a scene shows the **whole photo** instead, over a blurred, darkened copy of itself.

The crop starts on the faces the app found. **Move photo** under the preview lets you drag the photo (or use the
arrow keys) to choose what stays in frame; **Reset** goes back to the app's framing. In advanced mode, **Photo zoom** (100–250%)
crops tighter around that point; the reel's zoom motion still plays on top. Neither applies to the whole-photo
fit, where nothing is cropped.

Photos move slowly by default: zoom in on one scene, out on the next. Choose **Zoom in**, **Zoom out** or
**Still** for the whole reel. The brand name at the top is one line across the full width; it shrinks to fit
and ends with an ellipsis only if it still cannot.

Any character a display face lacks (Greek or Cyrillic, for example) makes that line fall back
to Noto Sans of the same weight.

## Scene types and highlights

Each scene has a type, chosen under its text (the AI picks one when it writes the reel):

| Type | Shows | Notes |
| --- | --- | --- |
| Story | headline and detail | the AI always makes the first scene a story, so its hook can be swapped; a type you choose for it yourself stays |
| Figure | one large number above a short label (the headline) | the figure must appear in the article, in digits or spelled out as the article writes it ("three", "half", "a dozen"); the AI uses at most one. You can type any figure yourself |
| Quote | a large quotation mark, the quoted words, then "— speaker" | the AI only writes a quote when the article itself puts the words in quotation marks and names the speaker; reported speech ("she said the bridge would stay closed") never becomes a quote, and otherwise the scene becomes a story |
| End card | a large ? (a question) or → (pointing at the comment button) above the headline | written from the goal: Engage ends on the open question, Read more says the full story is in the first comment. It stays last; new scenes and photos go before it, and it gets no photo unless you add one. A photo-less end card is the plain page |

**Highlight words**: one to three words of a headline drawn in the look's accent color (up to three such phrases,
separated by `|`, as in `paper straws | a whole forest`) (Editorial, when
the accent is pale, puts them on an accent block instead). The AI picks them from its own headline; you can change
them. Highlight words that are no longer in the headline are not drawn, and the field turns amber.

The figure, quote credit and end card are checked like every other line: no numbers that are not in the article,
and no links.

Scene length follows reading time (3.5–8 seconds); a reel is at most 90 seconds and eight scenes.

### Rewriting one scene

Changing a scene's type keeps its words; the scene then offers **Rewrite for** that type, and every scene of a reel
written from an article has a **Rewrite** button (the sparkles icon). The AI rewrites only that scene, from the same
article and in its current type, knowing the other scenes so it does not repeat them: a Figure gets a number from
the article and a label for it, a Quote the article's quoted words and speaker, an End card a closing line in the
goal's spirit, a Story a new headline (the first scene's is a hook). The photo, credit, timing and styles stay, and
the notice offers **Undo**. When the article has nothing for the type, for example no direct quote, the scene is
left as it is and the message says so. An article with no numbers, in digits or words, cannot give a Figure and one with nothing in
quotation marks cannot give a Quote: picking that type says so on the scene, and a rewrite is refused at once,
without asking the AI. You can still type a figure or quote yourself. A rewrite uses the Gemini key like any other
writing.

## Music

Auto uses the look's own track. You can choose any of the nine bundled tracks (with a play button to
hear them), turn music off, or upload your own MP3, WAV, M4A, Ogg or FLAC file (up to 25 MB and
10 minutes; a short clip loops under the reel).

## Requirements and limits

- FFmpeg/FFprobe with H.264 and AAC, Pillow with RAQM text layout, and the bundled fonts
  (Noto Sans, Anton, Barlow Condensed and Source Serif 4; see `fonts/DISPLAY-FONTS-PROVENANCE.md`).
  If any is missing the screen says so; use **Settings → Setup and repair**.
- Scene previews, quick previews and exports automatically use hardware OpenGL photo
  scaling when available (including NVIDIA). Software OpenGL, missing drivers, or GPU
  errors fall back to Pillow on the CPU. Text layout and overlays remain on the CPU.
  Quick-preview videos and final MP4s use NVIDIA H.264 NVENC after a successful test
  encode; unavailable or failed NVENC falls back to `libx264`. No GPU is required.
  GPU capabilities are checked independently of the OCR runtime. Restart the backend
  after installing drivers or restoring a failed GPU to check acceleration again.
- Images up to 25 MB and 20 megapixels (JPEG, PNG, WebP, AVIF, GIF, BMP, TIFF; still images only).
  Logos must be PNG. Output heights are made even for H.264 (4:5 previews are 540×676). Face detection (if OpenCV is installed) centers the crop on faces locally.
- Rendering is queued and shares the machine's admission control with automation. When
  automation, Live, maintenance or resource pressure needs the machine, a running render
  stops and goes back to the queue, then starts again by itself once the machine is free
  (after ten such restarts it stops and can be retried). Scene previews keep working while
  a video renders. Unfinished renders are verified or marked interrupted after a restart.
- Four news tracks are bundled (they loop under the reel). See `backend/services/reel_creator/audio/README.md`.

## Architecture

- `reel.py` — the reel document (look, ratio, scenes, brand, music) and timing; the only thing stored or rendered.
- `renderer.py` — `Plan(reel, width).frame(t)`; posters and video frames use the same code.
- `service.py` — durable job queue, asset import, FFmpeg supervision, output verification.
- `writer.py` — grounded AI writing; `articles.py` — public-article extraction.
- `store.py` — SQLite journal (`reels`, `assets`, `jobs`, `settings`).

API: `/api/reel-creator/{capabilities,drafts,article,write,assets,poster,layout,photo,photos,brand,house-styles,jobs}`; local
and authenticated like the rest of the desktop API.

The older template-based studio, its drafts and Remotion tooling were removed; existing
drafts and render records from it are not migrated, and already exported videos stay in shared media.
