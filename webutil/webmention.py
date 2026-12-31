"""Webmention endpoint discovery and sending.

Spec: https://webmention.net/draft/
"""
from collections import namedtuple
import logging
from urllib.parse import urlparse, urljoin

import requests

from . import util

logger = logging.getLogger(__name__)

WEBMENTION_RELS = (
  'webmention',
  'http://webmention.org',
  'http://webmention.org/',
  'https://webmention.org',
  'https://webmention.org/',
)

Endpoint = namedtuple('Endpoint', ('endpoint', 'response'))
"""Returned by :class:`discover`.

Attributes:
  endpoint (str)
  response (:class:`requests.Response`)
"""

def discover(url, follow_meta_refresh=False, **requests_kwargs):
  """Discovers a URL's webmention endpoint.

  Follows up to 30 HTTP 3xx redirects, and at most one client-side HTML meta
  ``http-equiv=refresh`` redirects.

  Args:
    url (str):
    follow_meta_refresh (bool): whether to follow client side redirects in HTML
      meta ``http-equiv=refresh`` tags
    requests_kwargs: passed to :meth:`requests.post`

  Returns:
    Endpoint: If no endpoint is discovered, the endpoint attribute will be ``None``.

  Raises:
    ValueError: on bad URL
    requests.HTTPError: on failure
  """
  if not url or not isinstance(url, str) or not urlparse(url).netloc:
      raise ValueError(url)

  logger.debug(f'Webmention discovery: attempting for {url}')

  resp = util.requests_get(url, **requests_kwargs)
  # We ignore HTTP status code and allow discovery to continue even on non-2xx
  # responses because the spec doesn't say to stop on error status codes.
  # Background:
  # https://www.w3.org/TR/webmention/#sender-discovers-receiver-webmention-endpoint
  # https://github.com/snarfed/bridgy/issues/1012

  # look in headers
  for link in requests.utils.parse_header_links(resp.headers.get('Link', '')):
    if any(rel in WEBMENTION_RELS for rel in link.get('rel', '').split()):
      endpoint = util.fragmentless(urljoin(resp.url, link['url']))
      logger.debug(f'Webmention discovery: got endpoint in Link header: {endpoint}')
      return Endpoint(endpoint, resp)

  # if no header, require HTML content
  content_type = util.content_type(resp)
  if content_type and content_type != 'text/html':
    logger.debug(f'Webmention discovery: no endpoint in headers and content type {content_type} is not HTML')
    return Endpoint(None, resp)

  # look in the content
  soup = util.parse_html(resp.text)
  for tag in soup.find_all(('link', 'a'), attrs={'rel': WEBMENTION_RELS}):
    # empty href is valid, it's a relative URL that points to the page itself
    if tag.get('href') is not None:
      endpoint = util.fragmentless(urljoin(resp.url, tag['href']))
      logger.debug(f'Webmention discovery: got endpoint in tag: {endpoint}')
      return Endpoint(endpoint, resp)

  http_equiv = util.fetch_http_equiv(soup)
  if http_equiv: # else implicit break out and continue like normal
    endpoint = util.fragmentless(urljoin(resp.url, http_equiv))
    if follow_meta_refresh and endpoint not in (url, resp.url):
      logger.debug(f'Webmention discovery: following http_equiv: {endpoint}')
      return discover(endpoint, **requests_kwargs)

  logger.debug('Webmention discovery: no endpoint in headers or HTML')
  return Endpoint(None, resp)


def send(endpoint, source, target, **requests_kwargs):
  """Sends a webmention.

  Args:
    endpoint (str): webmention endpoint URL
    source (str): source URL
    target (str): target URL
    requests_kwargs: passed to :meth:`requests.post`

  Returns:
    requests.Response: on success

  Raises:
    ValueError: on bad URL
    requests.HTTPError: on failure
  """
  for arg in endpoint, source, target:
    if not arg or not isinstance(arg, str) or not urlparse(arg).netloc:
      raise ValueError(arg)

  logger.debug(f'webmention send: {source} -> {target}')

  requests_kwargs.setdefault('headers', {})['Accept'] = '*/*'
  try:
    # following 3xx redirects translates POST to GET, which we don't want,
    # so disable that. https://github.com/snarfed/bridgy/issues/753
    resp = util.requests_post(endpoint, data={'source': source, 'target': target},
                              allow_redirects=False, **requests_kwargs)
  except BaseException as e:
    logger.debug(f'webmention send: got {e.__class__.__name__}')
    raise

  logger.debug(f'webmention send: got HTTP {resp.status_code} {resp.headers.get("Location", "")}')
  resp.raise_for_status()
  return resp
