# Bundled news audio

Four news tracks supplied by the operator, converted from MP3 to PCM16 stereo
WAV at 44.1 kHz:

| File | Source file | Length |
| --- | --- | --- |
| `news_intro-v1.wav` | `audiodollar-news-intro-news-background-477317.mp3` | 16.7 s |
| `daily_news-v1.wav` | `artmylife-daily-news-theme-477171.mp3` | 39.5 s |
| `news_opener-v1.wav` | `audiorezout-news-opener-logo-196213.mp3` | 12.1 s |
| `breaking_intro-v1.wav` | `breakzstudios-breaking-news-intro-logo-2-314321.mp3` | 9.0 s |

Their use is governed by the licence of the site they were downloaded from;
check it before redistributing the app.

Keep the `v1` files stable so saved compositions continue to refer to the same
audio. New music gets a new version. Reels saved with one of the nine earlier
synthesized tracks open with their recipe's music (`RETIRED_PRESETS` in
`audio_presets.py`).
