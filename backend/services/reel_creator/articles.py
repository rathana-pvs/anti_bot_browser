"""Extract public article HTML without browser sessions or internal-network access."""
import ipaddress
import re
import socket
import time
import zlib
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
import lxml.etree
import lxml.html
import trafilatura

MAX_HTML = 3 * 1024 * 1024
MAX_TEXT = 120_000


def public_url(value):
    try:
        parts = urlsplit(value.strip())
        if (parts.scheme not in ('http', 'https') or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.port not in (None, 443 if parts.scheme == 'https' else 80)
                or any(c in parts.hostname for c in ('%', '\\', ' ', '\n', '\r'))):
            raise ValueError()
        url = httpx.URL(urlunsplit((parts.scheme, parts.netloc, parts.path or '/', parts.query, '')))
        return url
    except (ValueError, httpx.InvalidURL):
        raise ValueError('Use a public HTTP/HTTPS article URL without login details or a custom port.') from None


def public_addresses(host, port):
    try:
        entries = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError('The article website could not be found. Check the URL or paste its text.') from None
    addresses = list(dict.fromkeys(entry[4][0] for entry in entries))
    if not addresses:
        raise ValueError('The article website has no reachable address.')
    for value in addresses:
        ip = ipaddress.ip_address(value)
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError('Only public article websites are supported. Local/private network URLs are blocked.')
    return addresses


def download_article(url, client_factory=httpx.Client, resolver=public_addresses,
                     types=('text/html', 'application/xhtml+xml'), limit=MAX_HTML):
    url = public_url(url)
    started = time.monotonic()
    # Connections use the validated IP itself. Host and TLS SNI retain the
    # article hostname, so a second DNS lookup cannot rebind to an internal IP.
    try:
        with client_factory(timeout=httpx.Timeout(12, connect=8), trust_env=False, follow_redirects=False) as client:
            for _ in range(6):
                address = resolver(url.host, url.port or (443 if url.scheme == 'https' else 80))[0]
                target = url.copy_with(host=address)
                headers = {'Host': url.host, 'Accept': ','.join(types),
                           'Accept-Encoding': 'gzip, deflate', 'User-Agent': 'ReelCreator/1.0 (article text reader)'}
                with client.stream('GET', target, headers=headers, extensions={'sni_hostname': url.host}) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get('location')
                        if not location:
                            raise ValueError('The article redirected without a destination. Paste its text instead.')
                        url = public_url(urljoin(str(url), location))
                        if time.monotonic() - started > 35:
                            raise ValueError('The article website took too long. Paste the article text instead.')
                        continue
                    if response.status_code != 200:
                        raise ValueError('The website blocked or could not provide the article. Paste the full text instead.')
                    content_type = response.headers.get('content-type', '').split(';')[0].lower()
                    if content_type not in types:
                        raise ValueError('This URL does not return an HTML article. Paste the text instead.')
                    encoding = response.headers.get('content-encoding', 'identity').lower()
                    if encoding not in ('identity', 'gzip', 'deflate'):
                        raise ValueError('This website returned an unsupported compressed response. Paste its text instead.')
                    decoder = zlib.decompressobj(31 if encoding == 'gzip' else 15) if encoding != 'identity' else None
                    data = bytearray()
                    received = 0
                    for chunk in response.iter_raw(64 * 1024):
                        received += len(chunk)
                        data.extend(decoder.decompress(chunk, limit - len(data) + 1) if decoder else chunk)
                        if len(data) > limit or received > limit or time.monotonic() - started > 35:
                            raise ValueError('The article page is too large or slow. Paste the article text instead.')
                    if decoder and (not decoder.eof or decoder.unused_data):
                        raise ValueError('The compressed article page was incomplete. Paste its text instead.')
                    return bytes(data), str(url)
        raise ValueError('The article redirected too many times. Paste its text instead.')
    except (httpx.HTTPError, zlib.error):
        raise ValueError('The article could not be downloaded securely. Check the URL or paste its text.') from None


ENDS_SENTENCE = ('.', '!', '?', ':', ';', '"', '”', '’', "'", ')', ']')
SPLIT_GAP = 0.5  # a recall pass may add at most half as much text again before it is distrusted


def _bare(html, final_url, precision):
    document = trafilatura.bare_extraction(html, url=final_url, include_comments=False,
                                          include_tables=False, include_links=False,
                                          favor_precision=precision, deduplicate=True, with_metadata=True)
    return document.as_dict() if document else None


def _words(line):
    return ' '.join(line.lower().replace('…', ' ').split())


CONTINUES = ',;:.)”’'
SENTENCE_BREAK = re.compile(r'(?<=[.!?])\s+|(?<=[.!?][”"’])\s+')


def tidy_text(text, title=''):
    """Undo layouts that cut sentences across paragraphs and repeat teasers.

    Some sites end a paragraph mid-sentence (to fit an ad between halves) and add
    headings that are just a later sentence cut off with an ellipsis.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and title and _words(lines[0]) == _words(title):
        lines = lines[1:]
    joined = []
    for line in lines:
        previous = joined[-1] if joined else ''
        open_end = previous and not previous.endswith(ENDS_SENTENCE) and not previous.endswith('…')
        # A paragraph never starts with a comma or closing quote; a long paragraph
        # that stops without punctuation is a cut sentence, not a heading.
        if previous and (line[0] in CONTINUES or (open_end and (line[0].islower() or len(previous) > 60))):
            joined[-1] = previous + ('' if line[0] in CONTINUES else ' ') + line
        else:
            joined.append(line)
    out = []
    for i, line in enumerate(joined):
        if line.endswith(('…', '...')):
            stem = _words(line.rstrip('.…'))
            rest = ' '.join(_words(other) for j, other in enumerate(joined) if j != i)
            if len(stem) >= 20 and stem in rest:
                continue  # teaser heading that repeats text found elsewhere
        sentences = SENTENCE_BREAK.split(line, maxsplit=1)
        if out and len(sentences) > 1 and out[-1].endswith(sentences[0]):
            line = sentences[1]  # first sentence repeats the end of the previous paragraph
        out.append(line)
    return '\n'.join(out)


IMAGE_TYPES = ('image/jpeg', 'image/png', 'image/webp', 'image/avif', 'image/gif', 'image/bmp', 'image/tiff')
MAX_IMAGE = 15 * 1024 * 1024
SMALL_IMAGE = 300  # narrower than this is an icon, avatar or ad, not the story's photo
NOT_PHOTO = ('logo', 'avatar', 'icon', 'emoji', 'gravatar', 'sprite', 'pixel', 'spinner', 'placeholder', 'banner-ad')


def _largest_from_srcset(value):
    best, best_width = '', 0
    for part in (value or '').split(','):
        bits = part.split()
        if len(bits) == 2 and bits[1].endswith('w') and bits[1][:-1].isdigit() and int(bits[1][:-1]) > best_width:
            best, best_width = bits[0], int(bits[1][:-1])
    return best


def lead_image(html, base_url, meta_image=''):
    """The story's own photo: the page's share image, else its featured image, else the first large photo in the article."""
    try:
        tree = lxml.html.fromstring(html)
    except (ValueError, lxml.etree.ParserError):
        tree = None
    candidates = [meta_image]
    if tree is not None:
        candidates += tree.xpath('//meta[@property="og:image" or @name="og:image" or @name="twitter:image"'
                                 ' or @property="twitter:image"]/@content')
        candidates += tree.xpath('//link[@rel="image_src"]/@href')
        featured = tree.xpath('//img[contains(concat(" ", @class, " "), " wp-post-image ")]'
                              ' | //*[contains(@class, "featured-image") or contains(@class, "post-thumbnail")]//img')
        inline = tree.xpath('//article//img | //main//img')
        for img in featured + inline:
            width = img.get('width', '')
            if width.isdigit() and int(width) < SMALL_IMAGE:
                continue
            source = (_largest_from_srcset(img.get('srcset')) or img.get('data-src') or img.get('data-lazy-src')
                      or img.get('src') or '')
            if not any(word in (source + ' ' + img.get('class', '')).lower() for word in NOT_PHOTO):
                candidates.append(source)
    for value in candidates:
        value = (value or '').strip()
        if not value or value.startswith('data:'):
            continue
        absolute = urljoin(base_url, value)
        try:
            return str(public_url(absolute))
        except ValueError:
            continue
    return ''


def download_image(url, downloader=download_article):
    """The lead photo's bytes, fetched like the article itself (public addresses only, size-limited)."""
    return downloader(url, types=IMAGE_TYPES, limit=MAX_IMAGE)


def extract_article(url, downloader=download_article):
    html, final_url = downloader(url)
    try:
        document = _bare(html, final_url, True)
        # The precision pass sometimes drops a styled paragraph (often the lede).
        # A recall pass that keeps that text without adding much else is preferred.
        fuller = _bare(html, final_url, False)
        short, full = ((document or {}).get('text') or ''), ((fuller or {}).get('text') or '')
        if len(short) < len(full) <= max(len(short), 100) * (1 + SPLIT_GAP):
            document = fuller
    except Exception:
        raise ValueError('The article text could not be extracted. Paste the full text instead.') from None
    text = tidy_text(((document or {}).get('text') or '').strip(), (document or {}).get('title') or '')
    if len(text) < 100:
        raise ValueError('Not enough article text was available. The page may require JavaScript or a subscription. Paste the full text instead.')
    if len(text) > MAX_TEXT:
        raise ValueError('This article is too long. Paste the relevant article text (up to 120,000 characters).')
    return dict(url=final_url, title=str(document.get('title') or '')[:300], text=text,
                publisher=str(document.get('sitename') or urlsplit(final_url).hostname or '')[:100],
                published_date=str(document.get('date') or '')[:40], characters=len(text),
                image_url=lead_image(html, final_url, str(document.get('image') or ''))[:2048])
