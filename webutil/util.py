"""Misc web-related utilities."""
import base64
import calendar
import collections
from collections.abc import Iterator, Mapping
import contextlib
from datetime import datetime, timedelta, timezone
import functools
from email.message import EmailMessage
import http.client
import humanize
import inspect
import logging
import mimetypes
import numbers
import os
import re
from smtplib import SMTP
import socket
import ssl
import string
import sys
import threading
import traceback
import urllib.error, urllib.parse, urllib.request
from urllib.parse import urljoin, urlparse
import zlib

from cachetools import cached, TTLCache
from domain2idna import domain2idna
from flask import abort, has_request_context, request
from markupsafe import escape, Markup
import requests
from requests_hardened import Config, HTTPSession, ip_filter
from requests_hardened.ip_filter import get_ip_address, InvalidIPAddress
from requests_hardened.ip_filter_adapter import IPFilterAdapter
from werkzeug.datastructures import Headers
import werkzeug.exceptions

from .appengine_info import DEBUG, TESTING, LOCAL_SERVER, PROD

try:
  import mf2util
except ImportError:
  mf2util = None

try:
  import ujson
  json = ujson
except ImportError:
  ujson = None
  import json

# These are used in interpret_http_exception() and is_connection_failure(). They
# use dependencies that we may or may not have, so degrade gracefully if they're
# not available.
try:
  import googleapiclient
  import googleapiclient.errors
except ImportError:
  googleapiclient = None

try:
  from oauth2client.client import AccessTokenRefreshError
except ImportError:
  AccessTokenRefreshError = None

try:
  from oauthlib.oauth2.rfc6749.errors import OAuth2Error
except ImportError:
  OAuth2Error = None

try:
  import requests_oauth2client
except ImportError:
  requests_oauth2client = None

try:
  import urllib3
except ImportError:
  try:
    from requests.packages import urllib3
  except ImportError:
    urllib3 = None

try:
  import webob
  from webob import exc
  # webob doesn't know about HTTP 429 for rate limiting. Tell it.
  try:
    webob.util.status_reasons[429] = 'Rate limited'  # webob <= 0.9
  except AttributeError:
    webob.status_reasons[429] = 'Rate limited'  # webob >= 1.1.1
except ImportError:
  exc = None

try:
  import websockets
  import websockets.sync.client
  from websockets.exceptions import (
    ConnectionClosedError,
    InvalidHandshake,
    InvalidStatus,
    InvalidStatusCode,
    ProtocolError,
  )
except ImportError:
  websockets = None

# Used in parse_html() and friends.
try:
  import bs4
except ImportError:
  bs4 = None

try:
  import mf2py
except ImportError:
  mf2py = None

try:
  import grpc
except ImportError:
  grpc = None

try:
  import prawcore
except ImportError:
  prawcore = None

try:
  import tumblpy
except ImportError:
  tumblpy = None

try:
  import tweepy
except ImportError:
  tweepy = None

logger = logging.getLogger(__name__)
grpc_logger = logging.getLogger('webutil.grpc')

user_agent = 'webutil (https://github.com/snarfed/webutil)'
"""Set with :func:`set_user_agent`."""

EPOCH = datetime.fromtimestamp(0, timezone.utc)
EPOCH_ISO = EPOCH.isoformat()
# from https://stackoverflow.com/a/53140944/186123
ISO8601_DURATION_RE = re.compile(
  r'P(?!$)(\d+Y)?(\d+M)?(\d+W)?(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+S)?)?')

HTTP_TIMEOUT = 15  # seconds
"""Default HTTP request timeout, used in :func:`requests_get` etc."""
socket.setdefaulttimeout(HTTP_TIMEOUT)
# monkey-patch socket.getdefaulttimeout() because it often gets reset, e.g. by
# socket.setblocking() and maybe other operations.
# http://stackoverflow.com/a/8465202/186123
socket.getdefaulttimeout = lambda: HTTP_TIMEOUT

MAX_HTTP_RESPONSE_SIZE = 2000000  # 2MB
"""Average HTML size as of 2015-10-15 is 56K, so this is generous and conservative.
Raised from 1MB to 2MB on 2023-07-07.

* http://www.sitepoint.com/average-page-weight-increases-15-2014/
* http://httparchive.org/interesting.php#bytesperpage
"""
HTTP_RESPONSE_TOO_BIG_STATUS_CODE = 422  # Unprocessable Entity

SSL_CONTEXT = ssl.create_default_context(cafile=requests.utils.DEFAULT_CA_BUNDLE_PATH)
"""Shared SSL context for outbound HTTPS requests. Optimization to avoid re-parsing certifi CA bundle. See :class:`SharedSSLContextAdapter`."""

HTTP_CACHE = 'webutil.http_cache'
"""WSGI environ key that :func:`requests_fn`'s request-local response cache is
stored under. Dies with the request, so it never needs to be cleared, but tests
that make multiple logical requests inside a single request context can pop it
from ``request.environ`` to simulate the boundary.
"""

FOLLOW_REDIRECTS_CACHE_TIME = 60 * 60 * 24  # 1d expiration
follow_redirects_cache = TTLCache(1000, FOLLOW_REDIRECTS_CACHE_TIME)
follow_redirects_cache_lock = threading.RLock()

# https://en.wikipedia.org/wiki/Top-level_domain#Reserved_domains
# Currently used in granary.source.Source.original_post_discovery, not here.
RESERVED_TLDS = {
  'corp',
  'example',
  'internal',
  'invalid',
  'onion',
  'test',
}
LOCAL_TLDS = {
  'local',
  'localhost',
}

def now(tz=timezone.utc):
  """Alias, allows unit tests to mock the function."""
  return datetime.now(tz=tz)

beautifulsoup_parser = None
"""Global config, string parser for BeautifulSoup to use, e.g. 'lxml'.
May be set at runtime.
https://www.crummy.com/software/BeautifulSoup/bs4/doc/#installing-a-parser
"""

PUNCT = string.punctuation.replace('-', '').replace('.', '') + '＠'
SCHEME_RE = re.compile(r'\b(?:[a-z]{3,9}:/{1,3})')
HOST_RE = re.compile(r'(?:[^\s%s])+(?::\d{2,6})?' % PUNCT)
# TODO: unify with bridgy_fed.common.DOMAIN_RE?
DOMAIN_RE = re.compile(r'(?<![@＠])(?:[^\s.%s:﹕：]+\.)+[a-z]{2,}(?::\d{2,6})?' % PUNCT)
PATH_QUERY_RE = re.compile(r'(?:(?:/[\w/.\-_~.;:%?@$#&()=+]*)|\b)')
URL_RE = re.compile(
  # scheme required
  SCHEME_RE.pattern + HOST_RE.pattern + PATH_QUERY_RE.pattern,
  re.UNICODE | re.IGNORECASE)
LINK_RE = re.compile(
  # scheme optional
  SCHEME_RE.pattern + '?' + DOMAIN_RE.pattern + PATH_QUERY_RE.pattern,
  re.UNICODE | re.IGNORECASE)
r"""Regexps for domains, hostnames, and URLs.

Based on kylewm's from redwind:

* https://github.com/snarfed/bridgy/issues/209#issuecomment-47583528
* https://github.com/kylewm/redwind/blob/863989d48b97a85a1c1a92c6d79753d2fbb70775/redwind/util.py#L39

I used to use a more complicated regexp based on
https://github.com/silas/huck/blob/master/huck/utils.py#L59 , but i kept
finding new input strings that would make it hang the regexp engine.

More complicated alternatives:

* http://stackoverflow.com/questions/720113#comment23297770_2102648
* https://daringfireball.net/2010/07/improved_regex_for_matching_urls

List of TLDs:
https://en.wikipedia.org/wiki/List_of_Internet_top-level_domains#ICANN-era_generic_top-level_domains

Allows emoji and other unicode chars in all domain labels *except* TLDs.
TODO: support IDN TLDs:

* https://en.wikipedia.org/wiki/Top-level_domain#Internationalized_country_code_TLDs
* https://www.iana.org/domains/root/db

TODO: fix bug in :attr:`LINK_RE` that makes it miss emoji domain links without
scheme, eg ``☕⊙.ws``. bug is that the ``\b`` at the beginning of
:attr:`SCHEME_RE` doesn't apply to emoji, since they're not word-constituent
characters, and that the ``?`` added in :attr:`LINK_RE` only applies to the
parenthesized group in :attr:`SCHEME_RE`, not the ``\b``. I tried changing
``\b`` to ``'(?:^|[\s%s])' % PUNCT``, but that broke other things.
"""

PRETTY_LINK_TITLE_MAX_LEN = 1000

# https://microformats.org/wiki/metaformats
# (<meta> tag attribute, value, microformats2 property)
METAFORMAT_TO_MF2 = [
    # in priority order, descending
    # OGP
    ('property', 'article:published_time', 'published'),
    ('property', 'article:modified_time', 'updated'),
    ('property', 'og:audio', 'audio'),
    ('property', 'og:description', 'summary'),
    ('property', 'og:image', 'photo'),
    ('property', 'og:title', 'name'),
    ('property', 'og:video', 'video'),
    # handled in parse_metaformats manually since it's only for h-cards
    # ('property', 'article:author', 'url'),
    # Twitter
    ('name', 'twitter:title', 'name'),
    ('name', 'twitter:description', 'summary'),
    ('name', 'twitter:image', 'photo'),
    # HTML standard meta names
    # https://developer.mozilla.org/en-US/docs/Web/HTML/Element/meta/name
    ('name', 'description', 'summary'),
]
METAFORMAT_URL_PROPERTIES = {
    'article:author',
    'og:audio',
    'og:image',
    'og:video',
    'twitter:image',
}

# Translation table for common invisible Unicode characters. Pass this to str.translate()
# to remove these characters from strings.
#
# An alternative would be to use unicodedata to identify control and separator
# characters: Cc (control), Cf (format), Zs (space separators), Zl (line separators),
# Zp (paragraph separators).
#
#   unicodedata.category(char).startswith(('C', 'Z'))
INVISIBLE_CHARS = {
  i: None for i in
  list(range(0x007F, 0x00A0))      # control chars (note that 0x00A0 is NBSP)
  + list(range(0x200b, 0x200F+1))  # zero-width, LTR, RTL
  + list(range(0x2028, 0x202F))    # line/paragraph separators
  + [0xfeff]                       # Zero width no-break space (BOM)
}

REDACT_KEYS = frozenset((
  'access_token',
  'access_token_secret',
  'accessjwt',
  'authorization',
  'client_assertion',
  'client_secret',
  'code',
  'code_verifier',
  'consumer_secret',
  'cookie',
  'dpop',
  'id_token',
  'oauth_token_secret',
  'oauth_verifier',
  'password',
  'plc_code',
  'refresh_token',
  'refreshjwt',
  'secret',
  'set-cookie',
  'token',
))
"""Lower case dict keys whose values :func:`redact` redacts."""


class Struct(object):
  """A generic class that initializes its attributes from constructor kwargs."""
  def __init__(self, **kwargs):
    vars(self).update(**kwargs)


class CacheDict(dict):
  """A dict that also implements memcache's ``get_multi`` and ``set_multi`` methods.

  Useful as a simple in memory replacement for App Engine's memcache API for
  e.g. :meth:`granary.Source.get_activities_response`.
  """
  def get_multi(self, keys):
    keys = set(keys)
    return {k: v for k, v in list(self.items()) if k in keys}

  def set(self, key, val, **kwargs):
    self[key] = val

  def set_multi(self, updates, **kwargs):
    super(CacheDict, self).update(updates)


def to_xml(value):
  """Renders a dict (usually from JSON) as an XML snippet."""
  if isinstance(value, dict):
    if not value:
      return ''
    elems = []
    for key, vals in sorted(value.items()):
      if not isinstance(vals, (list, tuple)):
        vals = [vals]
      elems.extend(f'<{key}>{to_xml(val)}</{key}>' for val in vals)
    return '\n' + '\n'.join(elems) + '\n'
  else:
    if value is None:
      value = ''
    return str(value)


def trim_nulls(value, ignore=(), keep_empty_values_in=()):
  """Recursively removes dict and list elements with None or empty values.

  Args:
    value (dict or list)
    ignore (sequence): optional, keys that may have None/empty values.
      Transitive: ignored keys' *entire contents* are ignored and allowed to
      have nulls, all the way down!
    keep_empty_values_in (sequence of str): optional, keys to not trim null values
      inside. Unlike ``ignore``, these keys are still removed if their values
      themselves are null.
  """
  NULLS = (None, {}, [], (), '', set(), frozenset())
  kwargs = {'ignore': ignore, 'keep_empty_values_in': keep_empty_values_in}

  if isinstance(value, dict):
    trimmed = {k: (v if k in ignore or k in keep_empty_values_in
                   else trim_nulls(v, **kwargs))
               for k, v in value.items()}
    return {k: v for k, v in trimmed.items() if k in ignore or v not in NULLS}
  elif (isinstance(value, (tuple, list, set, frozenset, Iterator)) or
        inspect.isgenerator(value)):
    trimmed = [trim_nulls(v, **kwargs) for v in value]
    ret = (v for v in trimmed if v not in NULLS)
    if isinstance(value, Iterator) or inspect.isgenerator(value):
      return ret
    else:
      return type(value)(list(ret))
  else:
    return value


def uniquify(input):
  """Returns a list with duplicate items removed.

  Like ``list(set(...))``, but preserves order.
  """
  if not input:
    return []
  return list(collections.OrderedDict([x, 0] for x in input).keys())


def get_list(obj, key):
  """Returns a value from a dict as a list.

  If the value is a list or tuple, it's converted to a list. If it's something
  else, it's returned as a single-element list. If the key doesn't exist,
  returns ``[]``.
  """
  val = obj.get(key, [])
  return (list(val) if isinstance(val, (list, tuple, set))
          else [val] if val
          else [])


def pop_list(obj, key):
  """Like :func:`get_list`, but also removes the item."""
  val = get_list(obj, key)
  obj.pop(key, None)
  return val


def add(seq, val):
    """Appends ``val`` to ``seq`` if seq doesn't already contain it.

    Useful for treating repeated ndb properties like sets instead of lists.

    Returns:
      True if val was added to seq, ie it wasn't already in seq, False otherwise
    """
    if val not in seq:
        seq.append(val)
        return True

    return False


def remove(seq, val):
    """Removes ``val`` from ``seq`` if seq contains it.

    Useful for treating repeated ndb properties like sets instead of lists.
    """
    if val in seq:
        seq.remove(val)


def overlaps(val, ranges):
  """Returns True if val overlaps any range in ranges, False otherwise.

  Args:
    val (range)
    ranges (sequence of range)

  Returns:
    bool:
  """
  for r in ranges:
    assert r.step == 1, r
    if val.start < r.stop and val.stop > r.start:
      return True

  return False


def encode(obj, encoding='utf-8'):
  """Character encodes all unicode strings in a collection, recursively.

  Args:
    obj (list, tuple, dict, set, or primitive)
    encoding (str): character encoding

  Returns:
    sequence or dict: obj with all unicode strings encoded
  """
  if isinstance(obj, str):
    return obj.encode(encoding)
  elif isinstance(obj, tuple):
    return tuple(encode(v, encoding) for v in obj)
  elif isinstance(obj, list):
    return [encode(v, encoding) for v in obj]
  elif isinstance(obj, set):
    return {encode(v, encoding) for v in obj}
  elif isinstance(obj, dict):
    return {encode(k, encoding): encode(v, encoding) for k, v in obj.items()}
  else:
    return obj


def get_first(obj, key, default=None):
  """Returns the first element of a dict value.

  If the value is a list or tuple, returns the first value. If it's something
  else, returns the value itself. If the key doesn't exist, returns None.
  """
  val = obj.get(key)
  if not val:
    return default
  return val[0] if isinstance(val, (list, tuple)) else val


def get_url(val, key=None):
  """Returns ``val['url']`` if ``val`` is a dict, otherwise ``val``.

  If key is not None, looks in ``val[key]`` instead of ``val``.
  """
  if key is not None:
    val = get_first(val, key)
  return get_first(val, 'url') if isinstance(val, dict) else val


def get_urls(obj, key, inner_key=None):
  """Returns ``elem['url']`` if dict, otherwise ``elem``, for each elem in ``obj[key]``.

  If ``inner_key`` is provided, the returned values are ``elem[inner_key]['url']``.
  """
  return dedupe_urls(get_url(elem, key=inner_key) for elem in get_list(obj, key))


def tag_uri(domain, name, year=None):
  """Returns a tag URI string for the given domain and name.

  Example return value: ``tag:twitter.com,2012:snarfed_org/172417043893731329``

  Background on tag URIs: http://taguri.org/
  """
  year = f',{year}' if year else ''
  return f'tag:{domain}{year}:{name}'


_TAG_URI_RE = re.compile(r'tag:([^,]+)(?:,\d+)?:(.+)')

def parse_tag_uri(uri):
  """Returns the domain and name in a tag URI string.

  Inverse of :func:`tag_uri`.

  Returns:
    (str domain, str name) tuple, or None if the tag URI couldn't be parsed
  """
  match = _TAG_URI_RE.fullmatch(uri)
  return match.groups() if match else None


def parse_acct_uri(uri, hosts=None):
  """Parses acct: URIs of the form acct:user@example.com .

  Background: http://hueniverse.com/2009/08/making-the-case-for-a-new-acct-uri-scheme/

  Args:
    uri (str)
    hosts (sequence of str): allowed hosts, usually domains. None means allow all

  Returns:
    (str, str) tuple: (username, host)

  Raises: ValueError if the uri is invalid or the host isn't allowed.
  """
  parsed = urlparse(uri)
  if parsed.scheme and parsed.scheme != 'acct':
    raise ValueError(f'Acct URI {uri} has unsupported scheme: {parsed.scheme}')

  try:
    username, host = parsed.path.strip('@').split('@')
    assert host
  except (ValueError, AssertionError):
    raise ValueError(f'Bad acct URI: {uri}')

  if hosts is not None and host not in hosts:
    raise ValueError(f'Acct URI {uri} has unsupported host {host}; expected {hosts!r}.')

  return username, host


def favicon_for_url(url):
  return f'http://{urlparse(url).netloc}/favicon.ico'


def domain_from_link(url, minimize=True):
  """Extracts and returns the meaningful domain from a URL.

  Args:
    url (string)
    minimize (bool): if true, strips ``www.``, ``mobile.``, and ``m.`` subdomains from
      the beginning of the domain

  Returns:
    str: optional, ``None`` if url is ``None`` or blank
  """
  if not url:
    return None

  try:
    parsed = urlparse(url)
    if not parsed.hostname and '//' not in url:
      parsed = urlparse('http://' + url)
  except ValueError:
    return None

  domain = parsed.hostname
  if domain and minimize:
    for subdomain in ('www.', 'mobile.', 'm.'):
      domain = domain.removeprefix(subdomain)

  if domain and HOST_RE.fullmatch(domain):
    return domain

  return None


def domain_or_parent_in(input, domains):
  """Returns True if an input domain or its parent is in a set of domains.

  Examples:

  * ``foo``, ``[]`` => False
  * ``foo``, ``[foo]`` => True
  * ``foo.bar.com``, ``[bar.com]`` => True
  * ``foobar.com``, ``[bar.com]`` => False
  * ``foo.bar.com``, ``[.bar.com]`` => True
  * ``foo.bar.com``, ``[fux.bar.com]`` => False
  * ``bar.com``, ``[fux.bar.com]`` => False

  Args:
    input (str): domain or URL
    domains (sequence of str): domain

  Returns:
    bool
  """
  if isinstance(domains, str):
    raise ValueError(f'Expected domains to be sequence, got {domains.__class__}')
  elif not input or not domains:
    return False

  if is_web(input, websocket=True) and (domain := domain_from_link(input)):
    input = domain

  if input in domains:
    return True

  for domain in domains:
    if not domain.startswith('.'):
      domain = '.' + domain
    if input.endswith(domain):
      return True

  return False


def update_scheme(url, request):
  """Returns a modified URL with the scheme upgraded to https if the
  request uses https.

  Useful for converting URLs to https if and only if the current request itself
  is being served over https.

  Args:
    url (str)
    request (:class:`flask.Request` or :class:`webob.Request`)

  Returns:
    str: URL
  """
  if request.scheme == 'https':
    return urllib.parse.urlunparse((request.scheme,) + urlparse(url)[1:])
  return url


def schemeless(url, slashes=True):
  """Strips the scheme (e.g. ``https:``) from a URL.

  Args:
    url (str)
    slashes (bool): if False, also strips leading slashes and trailing slash,
      e.g. ``http://example.com/`` becomes ``example.com``

  Returns:
    str: URL
  """
  url = urllib.parse.urlunparse(('',) + urlparse(url)[1:])
  if not slashes:
    url = url.strip('/')
  return url


def is_homepage(url):
  """Returns True if the URL is a web homepage, ie has no path and no fragment.

  Args:
    url (str)

  Returns:
    bool
  """
  parsed = urlparse(url)
  return (bool(parsed.netloc) and parsed.path.strip('/') == ''
          and not parsed.query and not parsed.fragment)


def content_type(resp):
  """Returns a response's media type, without parameters, lower case.

  For example, returns ``text/html`` for ``Content-Type: Text/HTML; charset=utf-8``.

  Related but not the same:

  * :func:`werkzeug.http.parse_options_header`
  * :attr:`werkzeug.wrappers.Response.mimetype`
  * :func:`requests.utils._parse_content_type_header`
  * :meth:`email.message.Message.get_content_type`

  Args:
    resp (requests.Response)

  Returns:
    str: or None if the response has no ``Content-Type``
  """
  if type := resp.headers.get('Content-Type'):
    return type.split(';')[0].strip().lower()


def fragmentless(url):
  """Strips the fragment (e.g. '#foo') from a URL.

  Args:
    url (str)

  Returns:
    str: URL
  """
  return urllib.parse.urlunparse(urlparse(url)[:5] + ('',))


def clean_url(url):
  """Removes transient query params (e.g. ``utm_*``) from a URL.

  The ``utm_*`` (Urchin Tracking Metrics?) params come from Google Analytics.
  https://support.google.com/analytics/answer/1033867

  The ``source=rss-...`` params are on all links in Medium's RSS feeds.

  Args:
    url (str)

  Returns:
    str: the cleaned url, or ``None`` if it can't be parsed
  """
  if not url:
    return url

  utm_params = set(('utm_campaign', 'utm_content', 'utm_medium', 'utm_source',
                    'utm_term'))
  try:
    parts = list(urlparse(url))
  except (AttributeError, TypeError, ValueError):
    return None

  params = [(name, value) for name, value in urllib.parse.parse_qsl(parts[4])
            if name not in utm_params
            and not (name == 'source' and value.startswith('rss-'))]
  parts[4] = urllib.parse.urlencode(params)
  return urllib.parse.urlunparse(parts)


def quote_path(url):
  """Quotes (URL-encodes) just the path part of a URL.

  Args:
    url (str)

  Returns:
    str: the quoted url, or ``None`` if it can't be parsed
  """
  try:
    parts = list(urlparse(url))
  except (AttributeError, TypeError, ValueError):
    return None

  parts[2] = urllib.parse.quote(parts[2])
  return urllib.parse.urlunparse(parts)


def base_url(url):
  """Returns the base of a given URL.

  For example, returns ``http://site/posts/`` for ``http://site/posts/123``.

  Args:
    url (str)
  """
  return urljoin(url, 'x')[:-1] if url else None


def is_web(url, websocket=False):
  """Returns True if the argument is an http or https URL, False otherwise.

  Args:
    websocket (bool): if True, also return True for ws and wss URLs.
  """
  if not (isinstance(url, str)
          and (url.startswith(('http://', 'https://'))
               or (websocket and url.startswith(('ws://', 'wss://'))))):
    return False

  try:
    if not urlparse(url).netloc:
      return False
  except ValueError:
    return False

  return True


def is_url(url):
  """Returns True if the argument is a URL, False otherwise.

  Very dumb, just checks for scheme, host/netloc, and no whitespace.
  """
  try:
    if re.search(r'\s', url):
      return False
    parsed = urlparse(url)
    return bool((parsed.scheme and parsed.netloc) or parsed.scheme == 'acct')
  except BaseException:
    return False


def extract_links(text):
  """Returns a list of unique string URLs in the given text.

  URLs in the returned list are in the order they first appear in the text.
  """
  if not text:
    return []

  return uniquify(tokenize_links(text, skip_html_links=False, require_scheme=True)[0])


def tokenize_links(text, skip_bare_cc_tlds=False, skip_html_links=True,
                   require_scheme=False):
  """Splits text into link and non-link text.

  Args:
    text (str): to linkify
    skip_bare_cc_tlds (bool): whether to skip links of the form
      ``[domain].[2-letter TLD]`` with no schema and no path
    skip_html_links (bool): whether to skip links in HTML ``<a>`` tags
      (both href and text)
    require_scheme (bool): whether to require scheme (eg ``http://``)

  Returns:
    (sequence of str, sequence of str) tuple: list of links and list of non-link
    text. Roughly equivalent to the output of :func:`re.findall` and
    :func:`re.split`, with some post-processing.
  """
  regexp = URL_RE if require_scheme else LINK_RE
  links = regexp.findall(text)
  splits = regexp.split(text)

  for ii in range(len(links)):
    # trim trailing punctuation from links
    link = links[ii]
    jj = len(link) - 1
    while (jj >= 0 and link[jj] in '.!?,;:)'
           # allow 1 () pair
           and (link[jj] != ')' or '(' not in link)):
      jj -= 1

    links[ii] = link[:jj + 1]
    splits[ii + 1] = link[jj + 1:] + splits[ii + 1]

    link = links[ii]

    # avoid double linking by looking at preceeding 2 chars
    if ((skip_html_links and (splits[ii].strip().endswith('="')
                              or splits[ii].strip().endswith("='")
                              or splits[ii + 1].strip().startswith('</a')))
        # skip domains with 2-letter TLDs and no schema or path
        or (skip_bare_cc_tlds and re.fullmatch(r'[^\s%s]+\.[a-z]{2}' % PUNCT, link))):
      # collapse link into before text
      splits[ii] = splits[ii] + links[ii]
      links[ii] = None
      continue

  # clean up the output by collapsing removed links
  ii = len(links) - 1
  while ii >= 0:
    if links[ii] is None:
      splits[ii] = splits[ii] + splits[ii + 1]
      del links[ii]
      del splits[ii + 1]
    ii -= 1

  return links, splits


def linkify(text, pretty=False, skip_bare_cc_tlds=False, **kwargs):
  """Converts plain text to HTML with links for URLs.

  For example: ``linkify('Hello <b> http://tornadoweb.org!')`` would return
  ``Hello &lt;b&gt; <a href="http://tornadoweb.org">http://tornadoweb.org</a>!``

  Args:
    text (str): plain text, not HTML. The non-link parts are HTML-escaped.
    pretty (bool): if True, uses :func:`pretty_link()` for link text
    skip_bare_cc_tlds (bool): whether to skip links of the form
      ``[domain].[2-letter TLD]`` with no schema and no path

  Returns:
    markupsafe.Markup: HTML
  """
  assert not isinstance(text, Markup), 'linkify takes plain text, not HTML'

  links, splits = tokenize_links(text, skip_bare_cc_tlds, skip_html_links=False)

  result = []
  for split, url in zip(splits, links):
    href = url
    if not href.startswith('http://') and not href.startswith('https://'):
      href = 'http://' + href

    if pretty:
      link = pretty_link(href, **kwargs)
    else:
      link = Markup('<a href="{href}">{url}</a>').format(href=href, url=url)
    result += [escape(split), link]

  result.append(escape(splits[-1]))
  return Markup('').join(result)


def pretty_link(url, text=None, text_prefix=None, keep_host=True,
                glyphicon=None, attrs=None, new_tab=False, max_length=None):
  """Renders a pretty, short HTML link to a URL.

  If text is not provided, the link text is the URL without the leading
  ``http(s)://[www.]``, ellipsized at the end if necessary. URL escape characters
  and UTF-8 are decoded.

  The default maximum length follow's Twitter's rules: full domain plus 15
  characters of path (including leading slash).

  * https://dev.twitter.com/docs/tco-link-wrapper/faq
  * https://dev.twitter.com/docs/counting-characters

  Args:
    url (str)
    text (str): optional
    text_prefix (str or markupsafe.Markup): optional, added to beginning of
      text. HTML-escaped unless it's :class:`markupsafe.Markup`
    keep_host (bool): if False, remove the host from the link text
    glyphicon (str): glyphicon to render after the link text, if provided.
      Details: http://glyphicons.com/
    attrs (dict): attributes => values to include in the a tag. optional
    new_tab (bool): include ``target="_blank"`` if True
    max_length (int): max link text length in characters. ellipsized beyond this.

  Returns:
    markupsafe.Markup: HTML snippet with ``<a>`` tag, or just the link text if
    ``url`` isn't ``http`` or ``https``
  """
  title = None
  if text:
    if max_length is None:
      max_length = 30
  else:
    # use shortened version of URL as link text
    parsed = urlparse(url)
    text = url.removeprefix(parsed.scheme + '://')
    host_len = len(parsed.netloc)
    if (keep_host and not parsed.params and not parsed.query and not parsed.fragment):
      text = text.strip('/')  # drop trailing slash
    elif not keep_host:
      text = text[host_len + 1:]
      host_len = 0
    if text.startswith('www.'):
      text = text[4:]
      host_len -= 4
    if max_length is None:
      max_length = host_len + 15
    try:
      text = urllib.parse.unquote_plus(str(text))
    except ValueError:
      pass

  full_text = text
  if max_length and len(text) > max_length:
    text = text[:max_length] + '...'
    title = full_text
    if len(title) > PRETTY_LINK_TITLE_MAX_LEN:
      title = title[:PRETTY_LINK_TITLE_MAX_LEN] + '...'

  link_text = escape(text)
  if text_prefix:
    link_text = Markup('{prefix} {text}').format(prefix=text_prefix, text=link_text)
  if glyphicon is not None:
    link_text += Markup(' <span class="glyphicon glyphicon-{}"></span>').format(glyphicon)

  if not is_web(url):
    return link_text

  return Markup('<a {title}{attrs}{target}href="{href}">{text}</a>').format(
    title=Markup('title="{}" ').format(title) if title else '',
    attrs=Markup('').join(Markup('{attr}="{val}" ').format(attr=attr, val=val)
                          for attr, val in (attrs or {}).items()),
    target=Markup('target="_blank" ') if new_tab else '',
    # not using urllib.parse.quote because it quotes a ton of chars we
    # want to pass through, including most unicode chars
    href=url.replace('<', '%3C').replace('>', '%3E'),
    text=link_text)


TIMEZONE_OFFSET_RE = re.compile(r'[+-]\d{2}:?\d{2}$')

def parse_iso8601(val):
  """Parses an ISO 8601 or RFC 3339 date/time string and returns a datetime.

  Time zone designator is optional. If present, the returned datetime will be
  time zone aware.

  Just a minimal wrapper around :meth:`datetime.datetime.fromisoformat` that strips
  whitespace first.

  Args:
    val (str): ISO 8601 or RFC 3339, e.g. ``2012-07-23T05:54:49+00:00``

  Returns:
    :class:`datetime.datetime`
  """
  assert val
  return datetime.fromisoformat(val.strip())


def parse_iso8601_duration(input):
  """Parses an ISO 8601 duration.

  Note: converts months to 30 days each. ISO 8601 doesn't seem to define the
  number of days in a month. Background: https://stackoverflow.com/a/29458514/186123

  Args:
    input (str): ISO 8601 duration, e.g. ``P3Y6M4DT12H30M5S``

  https://en.wikipedia.org/wiki/ISO_8601#Durations

  Returns:
    :class:`datetime.timedelta`: ...or None if input cannot be parsed as an ISO
    8601 duration
  """
  if not isinstance(input, str):
    return None

  match = ISO8601_DURATION_RE.fullmatch(input.strip())
  if not match:
    return None

  def g(i):
    val = match.group(i)
    return int(val[:-1]) if val else 0

  return timedelta(weeks=g(3),
                   days=365 * g(1) + 30 * g(2) + g(4),
                   hours=g(6), minutes=g(7), seconds=g(8))


def to_iso8601_duration(input):
  """Converts a timedelta to an ISO 8601 duration.

  Returns a fairly strict format: ``PnMTnS``. Fractional seconds are silently
  dropped.

  Args:
    input (:class:`datetime.timedelta`)

  https://en.wikipedia.org/wiki/ISO_8601#Durations

  Returns:
    str: ISO 8601 duration, e.g. ``P3DT4S``

  Raises: :class:`TypeError` if delta is not a :class:`datetime.timedelta`
  """
  if not isinstance(input, timedelta):
    raise TypeError(f'Expected timedelta, got {input.__class__}')

  return f'P{input.days}DT{input.seconds}S'


def maybe_iso8601_to_rfc3339(input):
  """Tries to convert an ISO 8601 date/time string to RFC 3339.

  The formats are similar, but not identical, eg. RFC 3339 includes a colon in
  the timezone offset at the end (``+0000`` instead of ``+00:00``), but ISO 8601
  doesn't.

  If the input can't be parsed as ISO 8601, it's silently returned, unchanged!

  http://www.rfc-editor.org/rfc/rfc3339.txt
  """
  try:
    return parse_iso8601(input).isoformat('T')
  except (AssertionError, AttributeError, ValueError, TypeError):
    return input


def maybe_timestamp_to_rfc3339(input):
  """Tries to convert a string or int UNIX timestamp to RFC 3339.

  Assumes UNIX timestamps are always UTC. (They're generally supposed to be.)
  """
  try:
    dt = datetime.fromtimestamp(float(input), tz=timezone.utc)
    return dt.isoformat('T', 'milliseconds' if dt.microsecond else 'seconds')
  except (ValueError, TypeError):
    return input


def maybe_timestamp_to_iso8601(input):
  """Tries to convert a string or int UNIX timestamp to ISO 8601.

  Assumes UNIX timestamps are always UTC. (They're generally supposed to be.)
  """
  ret = maybe_timestamp_to_rfc3339(input)
  return ret if ret == input else ret.replace('+00:00', 'Z')


def to_utc_timestamp(input):
  """Converts a datetime to a float POSIX timestamp (seconds since epoch)."""
  if not input:
    return None

  if input.tzinfo:
    input = input.astimezone(timezone.utc)

  timetuple = list(input.timetuple())
  # timetuple() usually strips microsecond
  timetuple[5] += input.microsecond / 1000000
  return calendar.timegm(timetuple)


def as_utc(input):
  """Converts a timezone-aware datetime to a naive UTC datetime.

  If input is timezone-naive, it's returned as is.

  Doesn't support DST!
  """
  if not input.tzinfo:
    return input

  utc = input - input.tzinfo.utcoffset(None)
  return utc.replace(tzinfo=None)


def naturaltime(val, when=None, **kwargs):
  """Wrapper for humanize.naturaltime that handles timezone-aware datetimes.

  ...since humanize currently doesn't. :(
  https://github.com/python-humanize/humanize/issues/17
  """
  val = val.replace(tzinfo=None)
  if when is not None:
    when = when.replace(tzinfo=None)
  return humanize.naturaltime(val, when=when, **kwargs)


def humanize_number(num, noun):
    """Generates a string for a number of objects in a human-friendly form.

    Eg ``12k widgets``, ``2M fluffs``, ``1 foo``.

    Args:
      num (int)
      noun (str)

    Returns:
      str:
    """
    # hacky, uses humanize's file size function and then tweaks it
    # https://humanize.readthedocs.io/en/latest/filesize/
    number = humanize.naturalsize(num, format='%.3g')\
                     .upper().removesuffix('BYTES').removesuffix('BYTE')\
                     .rstrip('B').replace(' ', '').replace('G', 'B')
    if num != 1:
        noun += 's'

    return f'{number} {noun}'


def ellipsize(str, words=14, chars=140):
  """Truncates and ellipsizes str if it's longer than words or chars.

  Words are simply tokenized on whitespace, nothing smart.
  """
  split = str.split()
  if len(split) <= words and len(str) <= chars:
    return str
  return ' '.join(split[:words])[:chars - 3] + '...'


def add_query_params(url, params):
  """Adds new query parameters to a URL. Encodes as UTF-8 and URL-safe.

  Args:
    url (str): URL or :class:`urllib.request.Request`. May already have query
      parameters.
    params (dict or list of (str key, str value) tuples): Keys may repeat.

  Returns:
    str: URL
  """
  is_request = isinstance(url, urllib.request.Request)
  if is_request:
    req = url
    url = req.get_full_url()

  if isinstance(params, dict):
    params = list(params.items())

  # convert to list so we can modify later
  parsed = list(urlparse(url))
  # query params are in index 4
  params = [(k, str(v).encode('utf-8')) for k, v in params]
  parsed[4] += ('&' if parsed[4] else '') + urllib.parse.urlencode(params)
  updated = urllib.parse.urlunparse(parsed)

  if is_request:
    return urllib.request.Request(updated, data=req.data, headers=req.headers)
  else:
    return updated


def remove_query_param(url, param):
  """Removes query parameter(s) from a URL. Decodes URL escapes and UTF-8.

  If the query parameter is not present in the URL, the URL is returned
  unchanged, and the returned value is None.

  If the query parameter is present multiple times, *only the last value is
  returned*.

  Args:
    url (str): URL
    param (str): name of query parameter to remove

  Returns:
    (str, str) tuple: (URL without the given param, param value)
  """
  # convert to list so we can modify later
  parsed = list(urlparse(url))

  # query params are in index 4
  removed = None
  rest = []
  for name, val in urllib.parse.parse_qsl(parsed[4], keep_blank_values=True):
    if name == param:
      removed = val
    else:
      rest.append((name, val))

  parsed[4] = urllib.parse.urlencode(rest)
  url = urllib.parse.urlunparse(parsed)
  return url, removed


def normalize_url(url, trailing_slash=True):
  """Normalizes a URL by converting its hostname to lower case.

  Args:
    urls (str)
    trailing_slash (bool): whether to add trailing slash if it's missing

  Returns:
    str: normalized URL
  """
  parsed = urllib.parse.urlsplit(url)

  path = parsed.path
  if trailing_slash and not path:
    path = '/'

  return parsed._replace(netloc=parsed.netloc.lower(), path=path).geturl()


def dedupe_urls(urls, key=None, trailing_slash=True):
  """Normalizes and de-dupes http(s) URLs.

  Converts domain to lower case, optionally adds trailing slash when path is
  empty, and ignores scheme (http vs https), preferring https. Preserves order.
  Removes Nones and blank strings.

  Domains are case insensitive, even modern domains with Unicode/punycode
  characters:

  * http://unicode.org/faq/idn.html#6
  * https://tools.ietf.org/html/rfc4343#section-5

  As examples, http://foo/ and https://FOO are considered duplicates, but
  http://foo/bar and http://foo/bar/ aren't.

  Background: https://en.wikipedia.org/wiki/URL_normalization

  Args:
    urls (sequence of str): URLs or dict objects with ``url`` keys
    key (str): optional, inner key to be dereferenced in a dict object before
      looking for the ``url`` key
    trailing_slash (bool): whether to add trailing slash if it's missing

  Returns:
    sequence of str: URLs
  """
  seen = set()
  result = []

  for obj in urls:
    url = get_url(obj, key=key)
    if not url:
      continue

    url = normalize_url(url, trailing_slash=trailing_slash)
    norm = urllib.parse.urlsplit(url)

    if norm.scheme == 'http' and norm._replace(scheme='https').geturl() in result:
      continue
    elif norm.scheme == 'https':
      try:
        result.remove(norm._replace(scheme='http').geturl())
      except ValueError:
        pass

    url = urllib.parse.urlunsplit(norm)
    if url not in seen:
      seen.add(url)
      if isinstance(obj, dict):
        val = obj if key is None else get_first(obj, key)
        val['url'] = url
      else:
        obj = url
      result.append(obj)

  return result


def encode_oauth_state(obj):
  """The state parameter is passed to various source authorization
  endpoints and returned in a callback. This encodes a JSON object
  so that it can be safely included as a query string parameter.

  Args:
    obj (dict): JSON-serializable

  Returns:
    str
  """
  if not isinstance(obj, dict):
    raise TypeError(f'Expected dict, got {obj.__class__}')

  logger.debug(f'encoding state {obj!r}')
  return urllib.parse.quote_plus(
    json_dumps(trim_nulls(obj), separators=(',', ':'), sort_keys=True))


def decode_oauth_state(state):
  """Decodes a state parameter encoded by :meth:`encode_state_parameter`.

  Args:
    state (str): JSON-serialized dict, or None

  Returns:
    dict
  """
  if not isinstance(state, str) and state is not None:
    raise TypeError(f'Expected str, got {state.__class__}')

  logger.debug(f'decoding state {state!r}', )
  try:
    obj = json_loads(urllib.parse.unquote_plus(state)) if state else {}
  except ValueError:
    logger.error(f'Invalid value for state parameter: {state}', stack_info=True)
    abort(400, f'Invalid value for state parameter: {state}')

  if not isinstance(obj, dict):
    logger.error(f'got a non-dict state parameter {state}')
    return {}

  return obj


def generate_secret():
  """Generates a URL-safe random secret string.

  Uses App Engine's ``os.urandom()``, which is designed to be cryptographically
  secure: http://code.google.com/p/googleappengine/issues/detail?id=1055

  Args:
    bytes (int): length of string to generate

  Returns:
    str
  """
  return base64.urlsafe_b64encode(os.urandom(16))


def redact(val):
  """Redacts secrets, for logging. Does nothing outside prod.

  If ``val`` is a dict, other mapping, or HTTP headers, returns a dict copy
  with the values of :const:`REDACT_KEYS` redacted, case-insensitive,
  recursively, including inside lists. Otherwise, redacts ``val`` itself.

  Args:
    val: dict, other mapping, :class:`werkzeug.datastructures.Headers`, str,
      or other value

  Returns:
    dict or str: ``'<redacted>'``, a redacted dict, or ``val`` unchanged if
    it's falsy or we're not in prod, ie in tests or a local server
  """
  if not PROD or not val:
    return val

  def _redact(obj):
    if isinstance(obj, (Mapping, Headers)):
      return {
        k: ('<redacted>' if isinstance(k, str) and k.strip().lower() in REDACT_KEYS
            else _redact(v))
        for k, v in obj.items()
      }
    elif isinstance(obj, (list, tuple)):
      return [_redact(elem) for elem in obj]

    return obj

  if isinstance(val, (Mapping, Headers)):
    return _redact(val)

  return '<redacted>'


def is_int(arg):
  """Returns True if arg can be converted to an integer, False otherwise."""
  try:
    as_int = int(arg)
    return as_int == arg if isinstance(arg, numbers.Number) else True
  except (ValueError, TypeError):
    return False


def is_float(arg):
  """Returns True if arg can be converted to a float, False otherwise."""
  try:
    as_float = float(arg)
    return as_float == arg if isinstance(arg, numbers.Number) else True
  except (ValueError, TypeError):
    return False


def is_base64(arg):
  """Returns True if arg is a base64 encoded string, False otherwise."""
  return isinstance(arg, str) and re.fullmatch('[a-zA-Z0-9_=-]*', arg)


def sniff_json_or_form_encoded(value):
  """Detects whether value is JSON or form-encoded, parses and returns it.

  Args:
    value (str)

  Returns:
    dict or list or str: dict if form-encoded, dict or list if JSON, otherwise None
  """
  def maybe_parse_json():
    try:
      return json_loads(value)
    except json.JSONDecodeError:
      return None

  if not value:
    return {}
  elif value[0] in ('{', '['):
    return maybe_parse_json()
  elif '=' in value:
    return {k: v[0] if len(v) == 1 else v
            for k, v in urllib.parse.parse_qs(value).items()}
  else:
    return maybe_parse_json()


def interpret_http_exception(exception):
  """Extracts the status code and response from different HTTP exception types.

  Args:
    exception (Exception): an HTTP request exception. Supported types:

      * :class:`googleapiclient.errors.HttpError`
      * :class:`webob.exc.WSGIHTTPException`
      * :class:`gdata.client.RequestError`
      * :class:`oauth2client.client.AccessTokenRefreshError`
      * :class:`requests.HTTPError`
      * :class:`urllib.error.HTTPError`
      * :class:`urllib.error.URLError`
      * :class:`werkzeug.exceptions.HTTPException`

  Returns:
    (str status code or ``None``, str response body or ``None``)
  """
  e = exception
  code = body = None

  if exc and isinstance(e, exc.WSGIHTTPException):
    code = e.code
    body = e.plain_body({})

  elif isinstance(e, werkzeug.exceptions.HTTPException):
    code = e.code
    body = e.get_description()

  elif isinstance(e, urllib.error.HTTPError):
    code = e.code
    try:
      body = e.read() or e.body
      if body:
        # store a copy inside the exception because e.fp.seek(0) to reset isn't
        # always available.
        e.body = body
        body = body.decode('utf-8')
    except (AttributeError, KeyError):
      if not body:
        body = str(e.reason)

    # yes, flickr returns 400s when they're down. kinda ridiculous. fix that.
    if (code == '418' or
        (code == '400' and
         'Sorry, the Flickr API service is not currently available' in body)):
      code = '504'

  elif isinstance(e, urllib.error.URLError):
    body = str(e.reason)

  elif InvalidIPAddress and isinstance(e, InvalidIPAddress):
    code = '400'
    body = ''

  elif (isinstance(e, requests.HTTPError) or
        (prawcore and isinstance(e, prawcore.exceptions.ResponseException))):
    code = e.response.status_code
    # TODO: this (and same below) can raise if the body was already read:
    # 'RuntimeError: The content for this response was already consumed'
    # https://console.cloud.google.com/errors/detail/CKuWp8f18s3g0gE;time=P30D?project=brid-gy
    body = e.response.text

  elif tumblpy and isinstance(e, tumblpy.TumblpyError):
    code = e.error_code
    body = e.msg

  elif tweepy and isinstance(e, tweepy.HTTPException):
    code = '429' if isinstance(e, tweepy.TooManyRequests) else '400'
    body = e.response.text

  elif googleapiclient and isinstance(e, googleapiclient.errors.HttpError):
    code = e.resp.status
    body = e.content.decode() or e.resp.reason

  elif ((AccessTokenRefreshError and isinstance(e, AccessTokenRefreshError)) or
        (prawcore and isinstance(e, prawcore.exceptions.OAuthException))):
    body = str(e)
    if body.startswith('invalid_grant'):
      code = '401'
    elif body.startswith('internal_failure'):
      code = '502'

  elif OAuth2Error and isinstance(e, OAuth2Error):
    code = e.status_code
    body = str(e)

  elif (requests_oauth2client
        and isinstance(e, requests_oauth2client.OAuth2Error)):
    code = ('401' if isinstance(e, requests_oauth2client.InvalidGrant)
            else e.response.status_code)
    body = e.response.text

  elif websockets and isinstance(e, InvalidStatus):
    code = str(e.response.status_code)
    body = e.response.body.decode()

  elif websockets and isinstance(e, InvalidStatusCode):
    code = str(e.status_code)
    body = ''

  elif websockets and isinstance(e, ConnectionClosedError):
    code = '502'
    body = str(e)

  # hack to interpret gdata.client.RequestError since gdata isn't a dependency
  elif e.__class__.__name__ == 'RequestError':
    code = getattr(e, 'status')
    body = getattr(e, 'body')
  elif e.__class__.__name__ == 'Unauthorized':
    code = '401'
    body = ''

  if code:
    code = str(code)
  orig_code = code
  if code or body:
    logger.warning(f'Error {code}, response body: {body!r}')

  if isinstance(body, bytes):
    # good faith effort to decode as UTF-8 or ASCII
    try:
      body = body.decode()
    except:
      pass

  # silo-specific error_types that should disable the source.
  #
  # instagram
  if body and ('OAuthAccessTokenException' in body or      # revoked access
               'APIRequiresAuthenticationError' in body):  # account deleted
    code = '401'

  # Sharkey
  if body and 'AUTHENTICATION_FAILED' in body:
    code = '401'

  # facebook and others
  # https://developers.facebook.com/docs/graph-api/using-graph-api/#errors
  body_json = None
  error = {}
  if body:
    try:
      body_json = json_loads(body)
      error = body_json if isinstance(body_json, str) else body_json.get('error', {})
      if not isinstance(error, dict):
        error = {'message': repr(error)}
    except BaseException:
      pass

  # twitter, discourse activitypub
  # https://dev.twitter.com/overview/api/response-codes
  if not error and body_json and isinstance(body_json, dict):
    errors = body_json.get('errors')
    if errors and isinstance(errors, list):
      error = errors[0] if isinstance(errors[0], dict) else {'message': errors[0]}

  type = error.get('type')
  message = error.get('message')
  if not isinstance(message, str):
    message = repr(message)
  err_code = error.get('code')
  err_subcode = error.get('error_subcode')
  if ((type == 'OAuthException' and
       # have to use message, not error code, since some error codes are for
       # both auth and non-auth errors, e.g. we've gotten code 100 for both
       # "This authorization code has expired." and "Too many IDs. ..."
       ('token provided is invalid.' in message or
        'authorization code has expired.' in message or
        'the user is not a confirmed user.' in message or
        'user must be an administrator of the page' in message or
        'user is enrolled in a blocking, logged-in checkpoint' in message or
        'access token belongs to a Page that has been deleted.' in message or
        # this one below comes with HTTP 400, but actually seems to be transient.
        # 'Cannot call API on behalf of this user' in message or
        'Permissions error' == message
      )) or
      (type == 'FacebookApiException' and 'Permissions error' in message) or
      # https://developers.facebook.com/docs/graph-api/using-graph-api#errorcodes
      # https://developers.facebook.com/docs/graph-api/using-graph-api#errorsubcodes
      (err_code in (102, 190) and err_subcode in (458, 459, 460, 463, 467, 490)) or
      (err_code == 326 and 'this account is temporarily locked' in message)
    ):
    code = '401'

  if error.get('is_transient'):
    if code == '401':
      code = orig_code if orig_code != '401' else '402'
    else:
      code = '503'

  if (code == '400' and type == 'OAuthException' and
      ('Page request limit reached' in message or
       'Page request limited reached' in message)):
    code = '429'

  # upstream errors and connection failures become 502s and 504s, respectively
  if code == '500':
    code = '502'
  elif (is_connection_failure(e)
        # websockets exceptions. InvalidHandshake is a connection failure, but
        # these are subclasses of InvalidHandshake and are HTTP-level errors)
        and not (websockets and isinstance(e, (InvalidStatus, InvalidStatusCode)))):
    code = '504'
    if not body:
      body = str(e)

  if orig_code != code:
    logger.info(f'Converting code {orig_code} to {code}')

  return code, body


@contextlib.contextmanager
def ignore_http_4xx_error():
  try:
    yield
  except BaseException as e:
    code, _ = interpret_http_exception(e)
    if not (code and int(code) // 100 == 4):
      raise


def is_connection_failure(exception):
  """Returns True if the given exception is a network connection failure.

  ...False otherwise.
  """
  types = [
      ConnectionError,
      http.client.ImproperConnectionState,
      http.client.IncompleteRead,
      http.client.NotConnected,
      socket.gaierror,
      socket.herror,
      TimeoutError,
      zlib.error,
      ssl.SSLError,
      requests.exceptions.ChunkedEncodingError,
      requests.exceptions.ContentDecodingError,
      requests.ConnectionError,
      requests.Timeout,
      requests.TooManyRedirects,
  ]
  if prawcore:
    types += [
      prawcore.exceptions.RequestException,
    ]

  if urllib3:
    types += [
      urllib3.exceptions.HTTPError,
      urllib3.exceptions.ReadTimeoutError,
    ]

  if websockets:
    types += [
      InvalidHandshake,
      ProtocolError,
    ]

  msg = str(exception)
  if (isinstance(exception, tuple(types)) or
      (isinstance(exception, urllib.error.URLError) and
       isinstance(exception.reason, socket.error)) or
      (isinstance(exception, http.client.HTTPException) and
       'Deadline exceeded' in msg) or
      # these are tweepy.TweepError wrapping NewConnectionError
      'Connection closed unexpectedly' in msg or
      'Max retries exceeded' in msg
     ):
    logger.info(f'Connection failure: {exception}', stack_info=False)
    return True

  return False


def is_temporary_failure(exception):
  """Returns True if an HTTP request failed without a real answer from the server.

  ...ie a connection failure, timeout, or HTTP 429 or 5xx. False otherwise.

  Args:
    exception (Exception): raised by :func:`requests_get` etc, with or without
      ``gateway=True``, or by :meth:`requests.Response.raise_for_status`. A
      :class:`werkzeug.exceptions.BadGateway` without a ``requests_response`` is
      assumed to be a connection failure from ``gateway=True``.

  Returns:
    bool:
  """
  # requests_fn with gateway=True converts all HTTP errors to 502, so look at the
  # original response
  for attr in 'requests_response', 'response':
    if (resp := getattr(exception, attr, None)) is not None:
      return resp.status_code == 429 or resp.status_code // 100 == 5

  return (isinstance(exception, werkzeug.exceptions.BadGateway)
          or is_connection_failure(exception))


class FileLimiter(object):
  """A file object wrapper that reads up to a limit and then reports EOF.

  From http://stackoverflow.com/a/29838711/186123 . Thanks SO!
  """
  def __init__(self, file_obj, read_limit):
    self.read_limit = read_limit
    self.amount_seen = 0
    self.file_obj = file_obj
    self.ateof = False

    # So that requests doesn't try to chunk an upload but will instead stream it
    self.len = read_limit

  def read(self, amount=-1):
    if self.amount_seen >= self.read_limit:
      return b''

    remaining = self.read_limit - self.amount_seen
    to_read = remaining if amount < 0 else min(amount, remaining)
    data = self.file_obj.read(to_read)

    self.amount_seen += len(data)
    if (len(data) < to_read) or (to_read and not data):
      self.ateof = True
    return data


def read(filename):
  """Returns the contents of filename, or None if it doesn't exist."""
  if os.path.exists(filename):
    with open(filename, encoding='utf-8') as f:
      return f.read().strip()


def load_file_lines(file):
  """Reads lines from a file and returns them as a set.

  Leading and trailing whitespace is trimmed. Blank lines and lines beginning
  with ``#`` (ie comments) are ignored.

  Args:
    file (str or file): either a string filename or a file object or other iterable
      that returns lines

  Returns:
    set of str:
  """
  def _load(stream):
    items = set()

    for line in stream:
      val = re.sub(r'\s+#.+$', '', line).strip()
      if val and not val.startswith('#'):
        items.add(val)

    return items

  if isinstance(file, str):
    if os.path.exists(file):
      with open(file) as f:
        return _load(f)
    return set()
  else:
    return _load(file)


def json_loads(*args, **kwargs):
  """Wrapper around :func:`json.loads` that centralizes our JSON handling."""
  return json.loads(*args, **kwargs)


def json_dumps(*args, **kwargs):
  """Wrapper around :func:`json.dumps` that centralizes our JSON handling."""
  if ujson:
    kwargs.setdefault('escape_forward_slashes', False)

  return json.dumps(*args, **kwargs)


def set_user_agent(val):
  """Sets the user agent for :func:`urlopen`, :func:`requests_fn`, :func:`websocket_connect`, :data:`session`.

  Args:
    val (str)
  """
  global user_agent
  user_agent = val
  session.headers['User-Agent'] = val


def urlopen(url_or_req, *args, **kwargs):
  """Wraps :func:`urllib.request.urlopen` and logs the HTTP method and URL.

  Use :func:`set_user_agent` to change the ``User-Agent`` header to be sent.

  Warning: this function's SSRF protection is incomplete! Don't use it for
  untrusted URLs. Use :func:`requests_get` etc instead. Specifically:

  * Only the initial URL's hostname is checked. ``urllib`` follows redirects
    without checking them, so a redirect to a private IP isn't blocked.
  * :func:`check_ssrf` resolves the hostname separately, then ``urllib``
    resolves it again to connect, so DNS rebinding can change the IP between
    the check and the connection.
  * :func:`check_ssrf` caches its result per hostname forever, so a hostname
    that passes once is never checked again, even if its DNS changes.

  https://github.com/snarfed/webutil/issues/11
  """
  data = kwargs.get('data')
  if isinstance(data, str):
    kwargs['data'] = data.encode()

  if url_or_req.__class__.__name__ == 'Request':
    req = url_or_req
    if data is None:
      data = req.data
      if isinstance(data, str):
        req.data = data.encode()
    url = req.get_full_url()
  else:
    url = url_or_req
    req = urllib.request.Request(url)

  if not req.has_header('User-Agent'):
    global user_agent
    req.add_header('User-Agent', user_agent)

  method = 'GET' if data is None else 'POST'
  logger.info(f'urlopen {method} {url} {_prune(kwargs)}')
  kwargs.setdefault('timeout', HTTP_TIMEOUT)
  check_ssrf(urlparse(url).hostname)
  return urllib.request.urlopen(req, *args, **kwargs)


@contextlib.contextmanager
def websocket_connect(uri, **kwargs):
  """Wraps :func:`websockets.sync.client.connect` with SSRF protection.

  Use :func:`set_user_agent` to change the ``User-Agent`` header to be sent.

  https://github.com/snarfed/webutil/issues/11
  https://github.com/snarfed/bridgy-fed/issues/2140
  https://github.com/python-websockets/websockets/issues/1793

  Raises:
    InvalidIPAddress, socket.gaierror: if uri's hostname resolves to a private IP
  """
  if not (DEBUG or TESTING or LOCAL_SERVER):
    # check the IP we actually connect to, instead of the hostname beforehand,
    # to prevent DNS rebinding attacks
    def create_connection(sock, *args, **kwargs):
      ip, port = sock.getpeername()[:2]
      get_ip_address(ip, port, allow_loopback=False)  # raises InvalidIPAddress
      return websockets.sync.client.ClientConnection(sock, *args, **kwargs)

    assert 'create_connection' not in kwargs
    kwargs['create_connection'] = create_connection

  kwargs.setdefault('user_agent_header', user_agent)
  with websockets.sync.client.connect(uri, **kwargs) as ws:
    yield ws


class NoCookieJar(requests.cookies.RequestsCookieJar):
  """Cookie jar that discards all cookies, preventing cross-request leakage."""
  def set(self, *args, **kwargs):
    pass
  def set_cookie(self, *args, **kwargs):
    pass
  def update(self, *args, **kwargs):
    pass


class SharedSSLContextAdapter(IPFilterAdapter):
  """Loads the CA bundle once, into :data:`SSL_CONTEXT`, instead of per connection.

  By default, requests passes the CA bundle path to urllib3, which re-parses it on
  every new TLS connection. That can add it up to nontrivial CA in workloads
  that open lots of connections, eg Bridgy Fed.

  Only used when ``verify`` is True, since urllib3 sets the context's
  ``verify_mode`` per connection, and we don't want ``verify=False`` requests to
  modify the context that other requests are using.
  """
  def build_connection_pool_key_attributes(self, request, verify, cert=None):
    host_params, pool_kwargs = super().build_connection_pool_key_attributes(
      request, verify, cert)
    if verify is True and self._is_https_proto:
      pool_kwargs['ssl_context'] = SSL_CONTEXT
    return host_params, pool_kwargs

  def cert_verify(self, conn, url, verify, cert):
    super().cert_verify(conn, url, verify, cert)
    if verify is True and self._is_https_proto:
      # unset so that urllib3 doesn't reload the bundle into the shared context
      conn.ca_certs = None


def make_session():
  """Returns a new :class:`requests.Session` for outbound HTTP requests.

  Hardened against SSRF attacks. IP filtering is enabled only in prod, ie not
  in DEBUG, TESTING, or LOCAL_SERVER, since it does real DNS resolution and
  blocks private and loopback IPs.

  https://github.com/snarfed/webutil/issues/11
  """
  ip_filter_enable = not (DEBUG or TESTING or LOCAL_SERVER)
  sess = HTTPSession(Config(
    ip_filter_enable=ip_filter_enable,
    ip_filter_allow_loopback_ips=False,
    never_redirect=False,
    default_timeout=None,
  ))
  sess.cookies = NoCookieJar()
  sess.headers['User-Agent'] = user_agent

  if ip_filter_enable:
    # this is the only case where HTTPSession mounts IPFilterAdapter. re-mount
    # it with a bigger connection pool; the default only keeps connections to
    # 10 hosts, too few for fanning out to many fediverse servers.
    # https://github.com/snarfed/bridgy-fed/issues/2488
    for prefix, is_https in ('https://', True), ('http://', False):
      adapter = SharedSSLContextAdapter(is_https_proto=is_https)
      adapter.init_poolmanager(500, 20)
      sess.mount(prefix, adapter)

  return sess

# global
session = make_session()


def requests_fn(url, fn=None, *args, log_data=True, cache=False, **kwargs):
  """Wraps ``requests.*``, uses our hardened session, logs the HTTP method and URL.

  Use :func:`set_user_agent` to change the ``User-Agent`` header to be sent.

  Args:
    url (str)
    fn (callable): a request method, eg :meth:`requests.Sesssion.get`
    gateway (bool): whether this is in a HTTP gateway request handler context. If
      True, errors will be raised as appropriate Flask HTTP exceptions. Malformed
      URLs result in :class:`werkzeug.exceptions.BadRequest` (HTTP 400), connection
      failures and HTTP 4xx and 5xx result in :class:`werkzeug.exceptions.BadGateway`
      (HTTP 502). Its ``requests_response`` attribute is the
      :class:`requests.Response` for HTTP errors, ``None`` for connection
      failures.
    log_data (bool): whether to log ``data`` or ``json``
    cache (bool): whether to cache this response, and any exception it raises,
      for the rest of the current Flask request. Only for idempotent methods,
      ie ``GET`` and ``HEAD``. The cache is keyed on the method, URL, and
      ``Accept`` header. Credentials are *not* currently part of the key.

  Returns:
    requests.Response:
  """
  method = getattr(fn, '__name__', 'request')
  log_msg = f'{url} {_prune(kwargs, log_data=log_data)}'

  gateway = kwargs.pop('gateway', None)
  kwargs.setdefault('timeout', HTTP_TIMEOUT)
  # stream to short circuit on too-long response bodies (below)
  if (stream := kwargs.get('stream')) is None:
    kwargs['stream'] = True

  if kwargs.get('headers') is None:
    kwargs['headers'] =  {}
  kwargs['headers'].setdefault('User-Agent', user_agent)

  # request-local cache. only keyed on the parts of the request we know can change
  # the response. notably not credentials, eg auth or an HTTP Signature. if we
  # eventually want to include those, one way would be to allow callers to pass
  # a custom cache key (varying by idnetity) in the cache kwarg instead of True.
  #
  # https://requests-cache.readthedocs.io/ was another option. We could still
  # consider it in the future! But compared to this, it would have needed more
  # custom logic than it gained us in reuse.
  cache_key = None
  if cache and has_request_context():
    cache_key = (method, url, kwargs['headers'].get('Accept'))
    # in the WSGI environ, not flask.g, which is scoped to the app context, not
    # the request. they usually coincide, but not when an app context is pushed
    # around multiple requests, eg in tests. PEP 3333 provides for namespaced
    # framework keys in the environ.
    cache_dict = request.environ.setdefault(HTTP_CACHE, {})

  try:
    # check cache first
    #
    # can't use response's truthiness; Response.__bool__ is False for 4xx and 5xx
    if cache_key and cache_key in cache_dict:
      logger.info(f'{method} (cached) {log_msg}')
      cached = cache_dict[cache_key]
      if isinstance(cached, BaseException):
        raise cached
      resp = cached

    else:
      logger.info(f'{method} {log_msg}')
      try:
        resp = fn(url, *args, **kwargs)
      except Exception as e:
        if cache_key:
          logger.debug(f'HTTP Caching exception {e}')
          cache_dict[cache_key] = e
        raise
    msg = f'Received {resp.status_code} '
    if resp.status_code // 100 == 3:
      msg += f'{resp.headers.get("Location") or "no Location header"}'
    elif not resp.ok:
      msg += resp.text[:200]
    logger.info(msg)
    if gateway:
      resp.raise_for_status()

  except (ValueError, requests.URLRequired, InvalidIPAddress) as e:
    if isinstance(e, requests.exceptions.InvalidURL):
      punycode = domain2idna(url)  # surprisingly, this handles full URLs fine
      if punycode != url:
        # the domain is valid idn2003 but not idn2008. encode and try again.
        # https://unicode.org/faq/idn.html#6
        # https://github.com/psf/requests/issues/3687
        # https://github.com/kjd/idna/issues/18
        # https://github.com/kjd/idna/issues/40
        punycode_domain = urlparse(punycode).netloc
        domain = urlparse(url).netloc
        kwargs['headers']['Host'] = punycode_domain
        resp = requests_fn(punycode, fn=fn, *args, gateway=gateway, **kwargs)
        resp.url = resp.url.replace(punycode_domain, domain)
        return resp

    if gateway:
      msg = f'Bad URL {url} : {e}'
      logger.warning(msg)
      # this format_exc with tb None below, instead of passing exc_info=True
      # above, prevents the 'Traceback (most recent call last):' prefix that
      # triggers Stackdriver Error Reporting
      logger.warning('\n'.join(traceback.format_tb(sys.exc_info()[2])))
      abort(400, msg)
    raise

  except requests.RequestException as e:
    if gateway:
      msg = str(e)
      if e.response is not None:
        msg += f' ; {e.response.text[:500]}'
      logger.warning(msg)
      logger.debug('\n'.join(traceback.format_tb(sys.exc_info()[2])))
      err = werkzeug.exceptions.BadGateway(msg)
      err.requests_response = e.response
      raise err
    raise

  if url != resp.url:
    logger.info(f'Redirected to {resp.url}')

  # check response size for text/ and application/ Content-Types
  type = resp.headers.get('Content-Type', '')
  if type and (type.startswith('text/') or type.startswith('application/')):
    length = resp.headers.get('Content-Length')
    if is_int(length):
      length = int(length)
    else:
      length = len(resp.text)
    if length > MAX_HTTP_RESPONSE_SIZE:
      resp.close()
      resp.status_code = HTTP_RESPONSE_TOO_BIG_STATUS_CODE
      resp._text = f'Content-Length {length} is larger than our limit {MAX_HTTP_RESPONSE_SIZE}.'
      resp._content = resp._text.encode('utf-8')
      if gateway:
        resp.raise_for_status()

    if cache_key and not stream:
      resp.content  # read and buffer the full response body
      logger.debug(f'HTTP caching response {resp}')
      cache_dict[cache_key] = resp

  return resp


def requests_get(*args, **kwargs):
  return requests_fn(*args, fn=(kwargs.pop('session', session)).get, **kwargs)

def requests_head(*args, **kwargs):
  return requests_fn(*args, fn=(kwargs.pop('session', session)).head, **kwargs)

def requests_post(*args, **kwargs):
  return requests_fn(*args, fn=(kwargs.pop('session', session)).post, **kwargs)

def requests_delete(*args, **kwargs):
  return requests_fn(*args, fn=(kwargs.pop('session', session)).delete, **kwargs)


def requests_post_with_redirects(url, *args, **kwargs):
  """Make an HTTP POST, and follow redirects with POST instead of GET.

  Violates the HTTP spec's rule to follow POST redirects with GET. Yolo!

  Args:
    url (str)

  Returns:
    :class:`requests.Response`

  Raises:
    :class:`requests.TooManyRedirects`
  """
  for _ in range(requests.models.DEFAULT_REDIRECT_LIMIT):
    resp = requests_post(url, *args, allow_redirects=False, **kwargs)
    url = resp.headers.get('Location')
    if resp.is_redirect and url:
      continue
    resp.raise_for_status()
    return resp

  raise requests.TooManyRedirects(response=resp)


# Cache DNS resolution so requests_hardened's IPFilterAdapter generates a
# stable urllib3 connection pool key per host. The adapter keys the pool on
# the resolved IP, so without this, a host with round-robin DNS gets a new
# pool key - and a new TLS handshake - on every request.
# https://github.com/snarfed/bridgy-fed/issues/2488
ip_address_cache = TTLCache(10000, 60 * 10)  # 10m
ip_address_cache_lock = threading.Lock()

@cached(ip_address_cache, lock=ip_address_cache_lock)
def cached_get_ip_address(hostname, port, allow_loopback):
  return get_ip_address(hostname, port, allow_loopback=allow_loopback)

ip_filter.get_ip_address = cached_get_ip_address

@functools.cache
def check_ssrf(hostname):
  """Raises InvalidIPAddress if hostname resolves to a private IP.

  Uses DNS to resolve hostname. Caches results to avoid repeated lookups.

  https://github.com/snarfed/webutil/issues/11
  https://github.com/snarfed/bridgy-fed/issues/2140
  """
  if not (DEBUG or TESTING or LOCAL_SERVER):
    get_ip_address(hostname, None, allow_loopback=False)


def _prune(kwargs, log_data=True):
  return redact({
    k: v for k, v in list(kwargs.items())
    if k is not None and v is not None
    and k not in ('allow_redirects', 'auth', 'gateway', 'headers', 'stream',
                  'timeout')
    and (log_data or k not in ('data', 'json'))
  })


@cached(follow_redirects_cache, lock=follow_redirects_cache_lock,
        key=lambda url, **kwargs: url)
def follow_redirects(url, **kwargs):
  """Fetches a URL with HEAD, repeating if necessary to follow redirects.

  Caches results for 1 day by default. To bypass the cache, use
  follow_redirects.__wrapped__(...).

  Does not raise an exception if any of the HTTP requests fail, just returns
  the failed response. If you care, be sure to check the returned response's
  status code!

  Args:
    url (str)
    kwargs: passed to :func:`requests.head`

  Returns:
    :class:`requests.Response`: from the final request. The ``url`` attribute has
      the final URL.
  """
  try:
    # default scheme to http
    parsed = urlparse(url)
    if not parsed.scheme:
      url = 'http://' + url
    resolved = requests_head(url, allow_redirects=True, **kwargs)
  except AssertionError:
    raise
  except BaseException as e:
    logger.warning(f"Couldn't resolve URL {url} : {e}")
    resolved = requests.Response()
    resolved.url = url
    resolved.status_code = 499  # not standard. i made this up.

  try:
    resolved.raise_for_status()
    if resolved.url != url:
      logger.debug(f'Resolved {url} to {resolved.url}')
  except BaseException as e:
    logger.warning(f"Couldn't resolve URL {url}: {resolved.url}")

  content_type = resolved.headers.get('content-type')
  if (not resolved.ok or
      not content_type):  # Content-Type of error response isn't useful
    if resolved.url:
      type, _ = mimetypes.guess_type(resolved.url)
      resolved.headers['content-type'] = type or 'text/html'

  refresh = resolved.headers.get('refresh')
  if refresh:
    for part in refresh.split(';'):
      if part.strip().startswith('url='):
        return follow_redirects(part.strip()[4:], **kwargs)

  resolved.url = clean_url(resolved.url)
  if url != resolved.url:
    with follow_redirects_cache_lock:
      follow_redirects_cache[resolved.url] = resolved

  return resolved


class UrlCanonicalizer(object):
  """Converts URLs to their canonical form.

  If an input URL matches approve or reject, it's automatically approved as is
  without following redirects.

  If we HEAD the URL to follow redirects and it returns 4xx or 5xx, we return
  None.
  """
  def __init__(self, scheme='https', domain=None, subdomain=None, approve=None,
               reject=None, query=False, fragment=False, trailing_slash=False,
               redirects=True, headers=None):
    """Constructor.

    Args:
      scheme (str): canonical scheme for this source (default 'https')
      domain (str): canonical domain for this source (default None). If set,
        links on other domains will be rejected without following redirects.
      subdomain (str): canonical subdomain, e.g. 'www' (default none, ie root
        domain). only added if there's not already a subdomain.
      approve (str): regexp matching URLs that are automatically considered
        canonical
      reject (str): regexp matching URLs that are automatically considered
        canonical
      query (bool): whether to keep query params, if any (default False)
      fragment (bool): whether to keep fragment, if any (default False)
      trailing slash (bool): whether the path should end in / (default False)
      redirects (bool): whether to make HTTP HEAD requests to follow
        redirects (default True)
      headers (dict): passed through to the requests.head call for following
        redirects
    """
    self.scheme = self.to_unicode(scheme)
    self.domain = self.to_unicode(domain)
    self.subdomain = self.to_unicode(subdomain)
    self.approve = re.compile(approve) if approve else None
    self.reject = re.compile(reject) if reject else None
    self.query = query
    self.fragment = fragment
    self.trailing_slash = trailing_slash
    self.redirects = redirects
    self.headers = headers

  @staticmethod
  def to_unicode(val):
    return val.decode() if isinstance(val, bytes) else val

  def __call__(self, url, redirects=None):
    """Canonicalizes a string URL.

    Returns the canonical form of a string URL, or None if it can't be
    canonicalized, eg its domain doesn't match.
    """
    url = self.to_unicode(url)
    if self.approve and self.approve.match(url):
      return url
    elif self.reject and self.reject.match(url):
      return None

    parsed = urlparse(url)
    domain = parsed.hostname
    if not domain:
      return None
    elif (self.domain and domain != self.domain
          and not domain.endswith('.' + self.domain)):
      return None
    if domain.startswith('www.'):
      domain = domain[4:]
    if self.subdomain and domain.count('.') == 1:
      domain = f'{self.subdomain}.{domain}'

    scheme = self.scheme or parsed.scheme
    query = parsed.query if self.query else ''
    fragment = parsed.fragment if self.fragment else ''

    path = parsed.path
    if self.trailing_slash and not path.endswith('/'):
      path += '/'
    elif not self.trailing_slash and path.endswith('/'):
      path = path[:-1]

    new_url = urllib.parse.urlunparse((scheme, domain, path, '', query, fragment))
    if new_url != url:
      return self(new_url, redirects=redirects)  # recheck approve/reject

    if redirects or (redirects is None and self.redirects):
      resp = follow_redirects(url, headers=self.headers)
      if resp.status_code // 100 in (4, 5):
        return None
      elif resp.url != url:
        return self(resp.url, redirects=False)

    return url


class WideUnicode(str):
  """String class with consistent indexing and ``len()`` on narrow *and* wide Python.

  PEP 261 describes that Python 2 builds come in "narrow" and "wide" flavors.
  Wide is configured with ``--enable-unicode=ucs4``, which represents Unicode high
  code points above the 16-bit Basic Multilingual Plane in unicode strings as
  single characters. This means that ``len()``, indexing, and slices of unicode
  strings use Unicode code points consistently.

  Narrow, on the other hand, represents high code points as "surrogate pairs" of
  16-bit characters. This means that ``len()``, indexing, and slicing unicode
  strings does *not* always correspond to Unicode code points.

  Mac OS X, Windows, and older Linux distributions have narrow Python 2 builds,
  while many modern Linux distributions have wide builds, so this can cause
  platform-specific bugs, e.g. with many commonly used emoji.

  Docs:

  * https://www.python.org/dev/peps/pep-0261/
  * https://docs.python.org/2.7/library/codecs.html?highlight=ucs2#encodings-and-unicode
  * http://www.unicode.org/glossary/#high_surrogate_code_point

  Inspired by: http://stackoverflow.com/a/9934913

  Related work:

  * https://uniseg-python.readthedocs.io/
  * https://pypi.python.org/pypi/pytextseg
  * https://github.com/LuminosoInsight/python-ftfy/
  * https://github.com/PythonCharmers/python-future/issues/116
  * https://dev.twitter.com/basics/counting-characters

  On StackOverflow:

  * http://stackoverflow.com/questions/1446347/how-to-find-out-if-python-is-compiled-with-ucs-2-or-ucs-4
  * http://stackoverflow.com/questions/12907022/python-getting-correct-string-length-when-it-contains-surrogate-pairs
  * http://stackoverflow.com/questions/35404144/correctly-extract-emojis-from-a-unicode-string
  """
  def __init__(self, *args, **kwargs):
    super(WideUnicode, self).__init__()
    # use UTF-32LE to avoid a byte order marker at the beginning of the string
    self.__utf32le = str(self).encode('utf-32le')

  def __len__(self):
    return len(self.__utf32le) // 4

  def __getitem__(self, key):
    length = len(self)

    if isinstance(key, int):
      if key >= length:
        raise IndexError()
      key = slice(key, key + 1)

    start = key.start or 0
    stop = length if key.stop is None else key.stop
    assert key.step is None

    return WideUnicode(self.__utf32le[start * 4:stop * 4].decode('utf-32le'))

  def __getslice__(self, i, j):
    return self.__getitem__(slice(i, j))


def bool_env_var(name):
  """Returns True if the given environment variable is set to a truthy value.

  Truthy values are 'true', 'yes', 'ok', '1' (case insensitive, stripped).

  Args:
    name (str): environment variable name

  Returns:
    bool
  """
  return os.environ.get(name, '').strip().lower() in ('true', 'yes', 'ok', '1')


def remove_invisible_chars(val):
  """Removes invisible/non-printable Unicode control characters from a string.

  Args:
    val (str)

  Returns:
    str: val with invisible characters removed
  """
  return val.translate(INVISIBLE_CHARS)


def parse_html(input, **kwargs):
  """Parses an HTML string with BeautifulSoup.

  Uses the HTML parser currently set in the beautifulsoup_parser global.
  http://www.crummy.com/software/BeautifulSoup/bs4/doc/#specifying-the-parser-to-use

  We generally try to use the same parser and version in prod and locally, since
  we've been bit by at least one meaningful difference between lxml and e.g.
  html5lib: lxml includes the contents of ``<noscript>`` tags, html5lib omits them:
  https://github.com/snarfed/bridgy/issues/798#issuecomment-370508015

  Also lxml is noticeably faster than the others.

  Specifically, projects like oauth-dropins, granary, and bridgy all use lxml
  explicitly.

  Args:
    input: (str or :class:`requests.Response`): input HTML
    kwargs: passed through to :class:`bs4.BeautifulSoup` constructor

  Returns:
    :class:`bs4.BeautifulSoup`
  """
  kwargs.setdefault('features', beautifulsoup_parser)

  if isinstance(input, requests.Response):
    # The original HTTP 1.1 spec (RFC 2616, 1999) said to default HTML charset
    # to ISO-8859-1 if it's not explicitly provided in Content-Type. RFC 7231
    # (2014) removed that default: https://tools.ietf.org/html/rfc7231#appendix-B
    #
    # requests is working on incorporating that change, but hasn't shipped it yet.
    # https://github.com/psf/requests/issues/2086
    #
    # so, if charset isn't explicitly provided, pass on the raw bytes and let
    # BS4/UnicodeDammit figure it out from <meta charset> tag or anything else.
    # https://github.com/snarfed/granary/issues/171
    content_type = input.headers.get('content-type') or ''
    input = input.text if 'charset' in content_type else input.content

  return bs4.BeautifulSoup(input, **kwargs)


def parse_mf2(input, url=None, id=None, metaformats=None):
  """Parses microformats2 out of HTML.

  Currently uses mf2py.

  Args:
    input: (str, :class:`bs4.BeautifulSoup`, or :class:`requests.Response`)
    url (str): optional, URL of the input page, used as the base for relative URLs
    id (str): optional id of specific element to extract and parse. defaults
      to the whole page.
    metaformats (bool): if True, extract and include data from metaformats,
      https://microformats.org/wiki/metaformats , as well as from mf2. The
      generated item will be ``h-card`` for home pages (ie URL path ``/``),
      ``h-entry`` otherwise.

  Returns:
    dict: parsed mf2 data, or {} if the HTML can't be parsed, eg mf2py raises
      ``RecursionError``, https://github.com/microformats/mf2py/issues/78, or
      ``None`` if id is provided and not found in the input HTML
  """
  if isinstance(input, requests.Response) and not url:
    url = input.url

  if not isinstance(input, (bs4.BeautifulSoup, bs4.Tag)):
    input = parse_html(input)

  if id:
    logger.info(f'Extracting and parsing just DOM element {id}')
    input = input.find(id=id)
    if not input:
      return None

  try:
    mf2 = mf2py.parse(url=url, doc=input)
  except RecursionError as e:
    logger.warning(f"Couldn't parse {url}: {e}")
    return {}

  if is_homepage(url) and not id:
    type = 'h-card'
    mf2_item = mf2util.representative_hcard(mf2, mf2.get('url') or url)
  else:
    type = 'h-entry'
    mf2_item = mf2util.find_first_entry(mf2, ['h-entry'])
    if not mf2_item and mf2['items'] and not metaformats:
      mf2_item = mf2['items'][0]

  mf2_hcard = None
  for item in mf2['items']:
    if 'h-card' in item.get('type', []):
      mf2_hcard = item

  if metaformats and url:
    if meta_item := parse_metaformats(input, url, type=type):
      if mf2_item:
        # if mf2 item doesn't have a photo, fall back to metaformats
        meta_photos = meta_item['properties'].get('photo')
        props = mf2_item.setdefault('properties', {})
        if meta_photos and not props.get('photo'):
          props['photo'] = meta_photos

      if not mf2_item or type == 'h-card' and not mf2_hcard:
        mf2['items'].insert(0, meta_item)

  return mf2


def parse_metaformats(soup, url, type='h-card'):
  """Converts metadata in an HTML page to a microformats2 item.

  Approximately implements the metaformats standard,
  https://microformats.org/wiki/metaformats , and includes extras like
  ``<title>``, ``<meta description>``, and ``<link rel=icon>``.

  More background: https://github.com/microformats/mf2py/pull/213

  Args:
    soup: (:class:`bs4.BeautifulSoup`): parsed input HTML page
    url (str): optional, URL of the input page, used as the base for relative URLs
    type (str): optional, ``type`` of the returned mf2 item

  Returns:
    dict: parsed mf2 item, or None if no metadata is available
  """
  assert isinstance(soup, (bs4.BeautifulSoup, bs4.Tag))
  assert url and isinstance(url, str)

  item = {
    'type': [type],
    'properties': {},
  }
  props = item['properties']

  if soup.head:
    base = url
    if soup.head.base:
      if href := soup.head.base.get('href'):
        base = href

    # properties
    metaformat_to_mf2 = METAFORMAT_TO_MF2
    if type == 'h-card':
      metaformat_to_mf2 = metaformat_to_mf2 + [('property', 'article:author', 'url')]

    for attr, meta, mf2 in metaformat_to_mf2:
      if val := soup.head.find('meta', attrs={attr: meta}):
        if content := val.get('content'):
          if meta in METAFORMAT_URL_PROPERTIES:
            content = urljoin(base, content)
          props.setdefault(mf2, [content])

    if soup.head.title:
      if text := soup.head.title.text:
        props.setdefault('name', [text])

    def max_size(link):
      # https://developer.mozilla.org/en-US/docs/Web/HTML/Element/link#sizes
      sizes = link.get('sizes', '').split(' ')
      if not sizes:
        return 0
      elif 'any' in sizes:
        return 99999999

      try:
        return max(int(size.split('x')[0]) for size in sizes)
      except (ValueError, TypeError):
        return 0

    # rel-icon is generally site-wide, not per page
    if type == 'h-card':
      icons = soup.head.find_all('link', rel='icon', href=re.compile('.+'))
      if icons:
        urls_by_size = [urljoin(base, i['href'])
                        for i in sorted(icons, key=max_size, reverse=True)]
        props.setdefault('photo', [])[0:0] = urls_by_size

  if type != 'h-card' and not props:
    return None

  if type == 'h-card':
    # fall back to the URL itself
    props.setdefault('name', [domain_from_link(url)])

  urls = props.setdefault('url', [])
  if url not in urls:
    urls.append(url)

  return item


def parse_http_equiv(content):
  """Parses the value in the ``http_equiv`` meta field and returns the url.

  Args:
    content (str): ``http_equiv`` content str:
      https://www.w3.org/TR/WCAG20-TECHS/H76.html#procedure

  Returns:
    str: empty if content format is incorrect
  """
  split = content.rpartition('URL=')
  if not split[1]: # If URL= is not in the string return an empty string
    return ''

  return split[2].strip("'")


def fetch_http_equiv(input, **kwargs):
  """Fetches http_equiv meta tag, if available.

  Args:
    input (str, :class:`bs4.BeautifulSoup`, or :class:`requests.Response`)

  Returns:
    str: empty if not available or a url if available
  """
  if not isinstance(input, (bs4.BeautifulSoup, bs4.Tag)):
    input = parse_html(input)

  element = input.find('meta', attrs={'http-equiv': 'refresh'})

  if not element:
    return ''

  refresh_content = element.get('content')

  if not refresh_content:
    return ''

  return parse_http_equiv(refresh_content)


def fetch_mf2(url, get_fn=requests_get, gateway=False, require_backlink=None,
              metaformats=False, **kwargs):
  """Fetches an HTML page over HTTP, parses it, and returns its microformats2.

  If url includes a fragment, or redirects to a URL with a fragment, only that
  element of the HTML will be parsed and returned.

  Links in HTTP ``Link`` headers are merged into the returned ``rels`` and
  ``rel-urls``, before links in the HTML.

  Args:
    url (str):
    get_fn (callable): matching :func:`requests.get`'s signature, for the HTTP fetch
    gateway (bool): see :func:`requests_fn`
    require_backlink (str or sequence of strs): If provided, one of these must
      be in the response body, in any form. Generally used for webmention validation.
    metaformats (bool): passed through to :func:`parse_mf2`
    kwargs: passed through to :func:`requests.get`

  Returns:
    dict: parsed mf2 data. Includes the final URL of the parsed document (after
      redirects) in the top-level ``url`` field. If the url doesn't return HTML
      or has can't be parsed for microformats2, returns ``None``.

  Raises:
    ValueError: if a backlink in ``require_backlink`` is not found
  """
  resp = get_fn(fragmentless(url), gateway=gateway, **kwargs)
  resp.raise_for_status()

  if (type := content_type(resp)) and type != 'text/html':
    return None

  if require_backlink:
    if not isinstance(require_backlink, (tuple, list)):
      require_backlink = [require_backlink]
    for link in require_backlink:
      if link in resp.text:
        break
    else:
      raise ValueError(f"Couldn't find {require_backlink} in {url}")

  parsed = urlparse(url)
  fragment = parsed.fragment
  mf2 = parse_mf2(resp, id=fragment, metaformats=metaformats)

  if not mf2:
    return None

  # merge in Link headers. they go first since webmention endpoint discovery prefers
  # them over HTML. Micropub allows both, but doesn't say which one takes precedence.
  # https://www.w3.org/TR/webmention/#sender-discovers-receiver-webmention-endpoint
  # https://micropub.spec.indieweb.org/#endpoint-discovery
  rels = {}
  rel_urls = {}
  for link in requests.utils.parse_header_links(resp.headers.get('Link', '')):
    try:
      link_url = urljoin(resp.url, link['url'])
    except ValueError:
      logger.debug(f'Skipping bad URL in Link header: {link["url"]}')
      continue

    for rel in link.get('rel', '').split():
      add(rels.setdefault(rel, []), link_url)
      info = rel_urls.setdefault(link_url, {'text': '', 'rels': []})
      add(info['rels'], rel)
      info.update({
        field: link[field] for field in ('type', 'title', 'media', 'hreflang')
            if link.get(field)
      })

  for rel, urls in mf2['rels'].items():
    rels[rel] = uniquify(rels.get(rel, []) + urls)

  for link_url, html_info in mf2['rel-urls'].items():
    info = rel_urls.get(link_url, {})
    rel_urls[link_url] = {
      **info,
      **html_info,
      'rels': uniquify(info.get('rels', []) + html_info['rels']),
    }

  mf2.update({'rels': rels, 'rel-urls': rel_urls})

  assert 'url' not in mf2
  mf2['url'] = resp.url
  if fragment:
    mf2['url'] += f'#{fragment}'
  return mf2


def send_email(*, smtp_host=None, smtp_port=None, from_=None, to=None,
               subject=None, body=None):
  """Sends an email via a given SMTP server.

  If ``smtp_user`` and ``smtp_password`` files exist in the current directory,
  they're used to log into the SMTP server.

  Args:
    smtp_host (str)
    smtp_port (str, optional)
    from_ (str)
    to (str or list)
    subject (str)
    body (str)
  """
  assert smtp_host

  user = read('smtp_user')
  password = read('smtp_password')

  msg = EmailMessage()
  msg.set_content(body)
  msg['Subject'] = subject
  msg['From'] = from_
  msg['To'] = to

  logger.info(f'Sending email:\n{msg}')

  with SMTP(smtp_host, port=smtp_port) as smtp:
    # necessary for Gmail SMTP to prevent
    # smtplib.SMTPNotSupportedError: SMTP AUTH extension not supported by server
    # https://groups.google.com/g/google-appengine/c/pStvI8TpabM/m/uIXF6efnhm8J
    smtp.ehlo()
    smtp.starttls()
    smtp.ehlo()

    if user and password:
      smtp.login(user, password)
    smtp.send_message(msg)


def d(*objs):
  """Pretty-prints an object as JSON, for debugging."""
  dumped = []
  for o in objs:
    if isinstance(o, (dict, list)):
      try:
        dumped.append(json_dumps(o, indent=2))
        continue
      except TypeError:
        pass

    dumped.append(str(o))

  print('@', inspect.stack()[1].function, ' '.join(dumped))


def tb():
  """Prints the current stack, for debugging."""
  print('@', end='', file=sys.stderr)
  traceback.print_stack()


if grpc:
  class GrpcLoggingInterceptor(grpc.UnaryUnaryClientInterceptor,
                               grpc.UnaryStreamClientInterceptor,
                               grpc.StreamUnaryClientInterceptor,
                               grpc.StreamStreamClientInterceptor):
    """gRPC client interceptor that logs requests and responses.

    Install with eg:

      channel = grpc.intercept_channel(
        grpc.secure_channel(grpc.ssl_channel_credentials()),
        GrpcLoggingInterceptor())
      hub = [myservice]_pb2_grpc.MyServiceStub(channel)

    Attrs:
      target (str): optional, eg host:port, included in log messages since
        details.method only has the RPC path, not the channel's target
      logger (logging.Logger)
      level (int)
    """
    def __init__(self, target=None, logger=grpc_logger, level=logging.DEBUG):
      self.target = target
      self.logger = logger
      self.level = level

    def _intercept(self, continuation, details, req_or_iter, req_stream, resp_stream):
      prefix = f'{self.target} ' if self.target else ''
      requests = list(req_or_iter) if req_stream else [req_or_iter]
      for r in requests:
        self.logger.log(self.level, f'gRPC → {prefix}{details.method}: {r}')

      call = continuation(details, iter(requests) if req_stream else requests[0])
      if resp_stream:
        def _logged():
          for item in call:
            self.logger.log(self.level, f'gRPC ← {prefix}{details.method}: {item}')
            yield item
        return _logged()
      else:
        self.logger.log(self.level, f'gRPC ← {prefix}{details.method}: {call.result()}')
        return call

    intercept_unary_unary   = lambda self, *args: self._intercept(*args, False, False)
    intercept_unary_stream  = lambda self, *args: self._intercept(*args, False, True)
    intercept_stream_unary  = lambda self, *args: self._intercept(*args, True, False)
    intercept_stream_stream = lambda self, *args: self._intercept(*args, True, True)
