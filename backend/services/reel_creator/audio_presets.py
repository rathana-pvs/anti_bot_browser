from pathlib import Path

AUDIO_DIR = Path(__file__).parent / 'audio'
PRESETS = {
    'news_intro': {'name': 'News intro', 'description': 'Driving news background with a confident intro.', 'duration': 17},
    'daily_news': {'name': 'Daily news theme', 'description': 'A steady, longer theme for general news.', 'duration': 40},
    'news_opener': {'name': 'News opener', 'description': 'A short logo opener for headlines.', 'duration': 12},
    'breaking_intro': {'name': 'Breaking news intro', 'description': 'A short, urgent breaking-news sting.', 'duration': 9},
}
# Tracks that were bundled before; reels saved with one open with the recipe's music instead.
RETIRED_PRESETS = ('breaking', 'urgent_wire', 'alert_desk', 'live_update', 'developing_story', 'major_headline',
                   'washington_watch', 'headlines', 'politics')


def known_preset(value):
    """The validated music choice; a retired track becomes 'auto'."""
    if value in RETIRED_PRESETS:
        return 'auto'
    if value not in ('auto', 'off', 'custom', *PRESETS):
        raise ValueError('Choose one of the available music options.')
    return value


def preset_path(preset):
    if preset not in PRESETS:
        raise ValueError('Unknown news audio preset.')
    path = AUDIO_DIR / f'{preset}-v1.wav'
    if not path.is_file():
        raise ValueError('Bundled news audio is missing. Install the updated app or repair the runtime.')
    return path
