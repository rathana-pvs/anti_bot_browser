"""Which AI to ask, and with what key. Keys come with each request from the desktop settings and are never stored here.

`base_url`, when set, sends every Gemini call to a gateway that speaks the native Gemini API (such as a
Gemini Key Router) instead of Google; the saved key is then that gateway's client token.
"""
import ipaddress
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, model_validator

from .key_pool import MAX_KEYS, unique

Provider = Literal['gemini']
MODEL_PATTERN = r'gemini-[a-zA-Z0-9.-]{1,80}'
GOOGLE_BASE = 'https://generativelanguage.googleapis.com'
LOOPBACK_NAMES = {'localhost'}


def loopback(host):
    if host in LOOPBACK_NAMES or host.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def checked_base_url(value):
    """A gateway origin (optionally with a path prefix), without a trailing slash; '' means Google itself.
    HTTPS is required, except plain HTTP to this computer for a gateway run locally."""
    value = (value or '').strip().rstrip('/')
    if not value:
        return ''
    try:
        parts = urlsplit(value)
        parts.port  # raises on a malformed port
    except ValueError:
        raise ValueError('Enter the gateway address as https://your-gateway.example') from None
    host = (parts.hostname or '').lower()
    if (not host or parts.username or parts.password or parts.query or parts.fragment
            or parts.scheme not in ('https', 'http') or (parts.scheme == 'http' and not loopback(host))):
        raise ValueError('The gateway address must start with https:// (plain http only for this computer).')
    return value


BaseURL = Annotated[str, Field(default='', max_length=300), AfterValidator(checked_base_url)]


def gemini_url(request, path):
    """The full address for a Gemini API path such as '/v1beta/models/x:generateContent', via the gateway if one is set."""
    return (getattr(request, 'base_url', '') or GOOGLE_BASE) + path


class AIConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Provider = 'gemini'
    api_key: SecretStr = SecretStr('')
    # Every saved key, used in turn when one hits a limit. `api_key` alone still works.
    api_keys: list[SecretStr] = Field(default_factory=list, max_length=MAX_KEYS)
    model: str = Field(max_length=120)
    base_url: BaseURL = ''

    @model_validator(mode='after')
    def gemini_model(self):
        if not re.fullmatch(MODEL_PATTERN, self.model):
            raise ValueError('Choose a Gemini model in Settings.')
        return self

    @property
    def name(self):
        return 'Gemini'

    def keys(self):
        """Every key this request may use, in Settings order, without blanks or repeats."""
        return keys_of(self)


def keys_of(request):
    """The keys a request carries: `api_keys` when given, otherwise its single `api_key`."""
    many = getattr(request, 'api_keys', None) or []
    return unique(many) or unique([getattr(request, 'api_key', '')])
