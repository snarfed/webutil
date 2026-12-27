"""Utilities for Flask. View classes, decorators, URL route converters, etc."""
import functools
import hashlib
import html
import io
from ipaddress import ip_address, ip_network
import logging
import os
import re
import urllib.parse

import flask
from flask import (
  abort,
  get_flashed_messages,
  make_response,
  redirect,
  render_template,
  request,
  Response,
  send_file,
  session,
)
from flask.views import View
from markupsafe import escape
import requests
import werkzeug.exceptions
from werkzeug.exceptions import BadRequestKeyError, HTTPException, NotFound
from werkzeug.routing import BaseConverter
from werkzeug.utils import safe_join

from . import appengine_info
from .appengine_info import LOCAL_SERVER
from . import util

try:
  from google.cloud import ndb
except ImportError:
  ndb = None

logger = logging.getLogger(__name__)

# install csp_report here
CSP_REPORT_PATH = '/csp-report'

# Modern HTTP headers for CORS, CSP, other security, etc.
MODERN_HEADERS = {
  'Access-Control-Allow-Headers': '*, Authorization',
  'Access-Control-Allow-Methods': '*',
  'Access-Control-Allow-Origin': '*',
  # DPoP-Nonce for browser OAuth clients, Link for pagination
  'Access-Control-Expose-Headers': 'DPoP-Nonce, Link',
  # https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cross-Origin-Opener-Policy
  'Cross-Origin-Opener-Policy': 'same-origin',
  # see https://content-security-policy.com/ . X-Frame-Options covers framing
  'Content-Security-Policy':
    "script-src 'self'; object-src 'none'; base-uri 'none'; report-to csp",
  # 'Reporting-Endpoints': f'csp="{CSP_REPORT_PATH}"',
  # 16070400 seconds is 6 months
  'Strict-Transport-Security': 'max-age=16070400; preload',
  'X-Content-Type-Options': 'nosniff',
  # https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/X-Frame-Options
  'X-Frame-Options': 'SAMEORIGIN',
  'X-XSS-Protection': '1; mode=block',
}

# https://cloud.google.com/tasks/docs/creating-appengine-handlers#reading-headers
CLOUD_TASKS_TASK_HEADER = 'X-AppEngine-TaskName'

# https://cloud.google.com/appengine/docs/standard/scheduling-jobs-with-cron-yaml#securing_urls_for_cron
APP_ENGINE_CRON_HEADER = 'X-Appengine-Cron'

# A few extra non-error HTTPExceptions
class Created(HTTPException):
    code = 201
    description = 'Created'

class Accepted(HTTPException):
    code = 202
    description = 'Accepted'

class NoContent(HTTPException):
    code = 204
    description = 'No Content'

class Redirect(HTTPException):
    def __init__(self, *args, location=None, headers=None, **kwargs):
      # this evidently isn't provided when flask-caching unpickles a pickled instance
      # assert location
      self.location = location
      self.headers = headers or {}
      super().__init__(**kwargs)

    def get_headers(self, *args, **kwargs):
      return {
        **self.headers,
        'Location': self.location,
      }

class MovedPermanently(Redirect):
    code = 301
    description = 'Moved Permanently'

class Found(Redirect):
    code = 302
    description = 'Found'

class NotModified(HTTPException):
    code = 304
    description = 'Not Modified'

class PaymentRequired(HTTPException):
    code = 402
    description = 'Payment Required'

class ProxyAuthenticationRequired(HTTPException):
    code = 407
    description = 'Proxy Authentication Required'

class MisdirectedRequest(HTTPException):
    code = 421
    description = 'Misdirected Request'

class UpgradeRequired(HTTPException):
    code = 426
    description = 'Upgrade Required'

class PreconditionRequired(HTTPException):
    code = 428
    description = 'Precondition Required'

class ClientClosedRequest(HTTPException):
    code = 499
    description = 'Client Closed Request'

class VariantAlsoNegotiates(HTTPException):
    code = 506
    description = 'Variant Also Negotiates'

class InsufficientStorage(HTTPException):
    code = 507
    description = 'Insufficient Storage'

class LoopDetected(HTTPException):
    code = 508
    description = 'Loop Detected'

class NotExtended(HTTPException):
    code = 510
    description = 'Not Extended'

class NetworkAuthenticationRequired(HTTPException):
    code = 511
    description = 'Network Authentication Required'

class NetworkConnectTimeoutError(HTTPException):
    code = 599
    description = 'Network Connect Timeout Error'


for cls in (
    Created,
    Accepted,
    NoContent,
    MovedPermanently,
    Found,
    NotModified,
    PaymentRequired,
    ProxyAuthenticationRequired,
    MisdirectedRequest,
    UpgradeRequired,
    PreconditionRequired,
    ClientClosedRequest,
    VariantAlsoNegotiates,
    InsufficientStorage,
    LoopDetected,
    NotExtended,
    NetworkAuthenticationRequired,
    NetworkConnectTimeoutError,
):
  # https://github.com/pallets/flask/issues/1837#issuecomment-304996942
  werkzeug.exceptions.default_exceptions.setdefault(cls.code, cls)
  werkzeug.exceptions._aborter.mapping.setdefault(cls.code, cls)


class RegexConverter(BaseConverter):
  """Regexp URL route for Werkzeug/Flask.

  Based on https://github.com/rhyselsmore/flask-reggie.

  Usage::

      @app.route('/<regex("abc|def"):letters>')

  Install with::

      app.url_map.converters['regex'] = RegexConverter
  """
  def __init__(self, url_map, *items):
    super(RegexConverter, self).__init__(url_map)
    self.regex = items[0]


def get_required_param(name):
  """Returns the given request parameter.

  If it's not in a query parameter or POST field, the current HTTP request
  aborts with status 400.
  """
  try:
    val = request.values.get(name)
  except (UnicodeDecodeError, UnicodeEncodeError) as e:
    error(f"Couldn't decode parameters as UTF-8: {e}")

  if not val:
    error(f'Missing required parameter: {name}')

  return val


def bool_param(name):
  """Returns True if the given request parameter is set to a truthy value.

  Truthy values are 'true', 'yes', 'ok', '1' (case insensitive, stripped).

  Args:
    name (str): request parameter name

  Returns:
    bool
  """
  return request.values.get(name, '').strip().lower() in ('true', 'yes', 'ok', '1')


def ndb_context_middleware(app, client=None, **kwargs):
  """WSGI middleware to add an NDB context per request.

  Follows the WSGI standard. Details: http://www.python.org/dev/peps/pep-0333/

  Install with eg::

      ndb_client = ndb.Client()
      app = Flask('my-app')
      app.wsgi_app = flask_util.ndb_context_middleware(app.wsgi_app, ndb_client)

  Background: https://cloud.google.com/appengine/docs/standard/python3/migrating-to-cloud-ndb#using_a_runtime_context_with_wsgi_frameworks

  Args:
    client: :class:`google.cloud.ndb.Client`
    kwargs: passed through to :meth:`google.cloud.ndb.Client.context`
  """
  def wrapper(environ, start_response):
    if ndb.context.get_context(raise_context_error=False):
      # someone else (eg a unit test harness) has already created a context
      return app(environ, start_response)

    with client.context(**kwargs):
      return app(environ, start_response)

  wrapper.kwargs = kwargs
  return wrapper


def handle_exception(e):
  """Flask error handler that propagates HTTP exceptions into the response.

  Install with::

      app.register_error_handler(Exception, handle_exception)

  TODO: unify with :class:`FlashErrors`?
  """
  if isinstance(e, BadRequestKeyError):
      if e.args:
          e._description = f'Missing required parameter: {e.args[0]}'
      else:
          e.show_exception = True

  if isinstance(e, HTTPException):
    # raised by this app itself, pass it through. use body and headers from
    # response if available (but not status code).
    resp = e.get_response()
    if resp:
      resp.status_code = e.code
      return resp
    else:
      return str(e), e.code, e.get_headers()

  code, body = util.interpret_http_exception(e)
  if code:
    return ((f'Upstream server request failed: {e}' if code in ('502', '504')
             else f'HTTP Error {code}: {body}'),
            int(code),
            {'Content-Type': 'text/plain; charset=utf-8'})

  raise e


def handle_read_only_permission_denied(e):
  """Flask error handler that converts ``PermissionDenied`` to HTTP 503 when read only.

  If datastore writes are disabled, they raise
  :class:`google.api_core.exceptions.PermissionDenied`. Convert that to a
  plain text HTTP 503 error.

  Note that this takes precedence over exception handlers registered with more
  generic exception classes like :class:`BaseException`.
  https://flask.palletsprojects.com/en/stable/errorhandling/#generic-exception-handlers
  """
  if appengine_info.READ_ONLY:
    logger.info('Read only, failing and returning 503')
    return 'Currently undergoing planned maintenance, please try again later', 503

  return handle_exception(e)


def error(msg, status=400, exc_info=False, **kwargs):
  """Logs and returns an HTTP error via :class:`werkzeug.exceptions.HTTPException`.

  Args:
    msg (str)
    status (int)
    exc_info: Python exception info three-tuple, eg from :func:`sys.exc_info`
    kwargs: passed through to :func:`flask.abort`
  """
  logger.info(f'Returning {status}: {msg} {kwargs}', exc_info=exc_info)
  # TODO: use Content-Type: text/plain to avoid XSSes when msg includes
  # unsanitized strings? tried with werkzeug.Response(..., content_type='text/plain')
  # passed to abort, but that ends up raising HTTPException for all status codes,
  # which tests disagreed with. maybe still ok?
  try:
    abort(int(status), msg, **kwargs)
  except LookupError:  # probably an unknown status code
    raise HTTPException(response=Response(response=msg, status=status), **kwargs)


def flash(msg, **kwargs):
  """Wrapper for :func:`flask.flash`` that also logs the message.

  Flashed messages are always :class:`markupsafe.Markup`, so templates can
  render them without ``|safe``.

  Args:
    msg (str or markupsafe.Markup): HTML-escaped unless it's already
      :class:`markupsafe.Markup`
  """
  msg = escape(msg)
  flask.flash(msg, **kwargs)
  logger.info(f'Flashed message: {msg}')


def default_modern_headers(resp):
  """Include modern HTTP headers by default, but let the response override them.

  Install with::

      app.after_request(default_modern_headers)
  """
  for name, value in MODERN_HEADERS.items():
    resp.headers.setdefault(name, value)

  return resp


def no_cache_sessions(resp):
  """Prevents caching ``Cache-Control: public`` responses to requests with cookies.

  They may include the user's logins, flashed messages, etc. Checks for any cookies, not
  just the session, since some apps store logins in their own cookies.

  Responses to requests without cookies still need ``Vary: Cookie`` if they use the
  session, so that browsers don't reuse them after the user logs in. Flask adds that
  automatically.

  Install with::

      app.after_request(no_cache_sessions)
  """
  # don't use flask.session here, that makes Flask add Vary: Cookie to every response
  if resp.cache_control.public and request.cookies:
    resp.headers['Cache-Control'] = 'no-store'

  return resp


def send_static(dir, filename):
  """Serves a static file with an ``ETag`` based on its contents.

  Alternative to Flask's built in static file serving (eg
  :meth:`flask.Flask.send_static_file`, :func:`flask.send_from_directory`) because
  those use files' modified times and sizes instead. Some container builds, eg Google
  Cloud's buildpacks, set all files' modified times to the same constant, so if a
  file changes but its size doesn't, browsers don't see the new version.

  Reads the whole file into memory, so only use this for small files.

  Install with eg::

      @app.get('/static/<path:filename>')
      def static_file(filename):
        return send_static(Path(__file__).parent / 'static', filename)

  Args:
    dir (str or pathlib.Path): absolute path
    filename (str): path inside ``dir``. May be untrusted.

  Returns:
    flask.Response:

  Raises:
    werkzeug.exceptions.NotFound: if the file doesn't exist or is outside ``dir``

  """
  path = safe_join(str(dir), filename)
  if not path or not os.path.isfile(path):
    raise NotFound()

  with open(path, 'rb') as f:
    contents = f.read()

  # pass contents, not path, so that Flask doesn't add Last-Modified
  return send_file(io.BytesIO(contents), download_name=os.path.basename(path),
                   etag=hashlib.sha256(contents).hexdigest())


def csp_report():
  """Flask handler that logs Content-Security-Policy violation reports.

  Expects the ``report-to`` format, ``application/reports+json``. Install with:

      app.post(CSP_REPORT_PATH)(csp_report)
  """
  logger.info(f'CSP report: {util.json_dumps(request.json, indent=2)}')
  return 'OK', 204


def block(cidrs=(), user_agents=()):
  """Returns a Flask ``before_request`` handler that blocks abusive clients.

  Blocked requests are aborted with HTTP 403. Install with::

      app.before_request(block(cidrs=[...], user_agents=[...]))

  Blocking by IP relies on ``request.remote_addr`` being the real client IP, so
  if you're behind a proxy or load balancer, wrap the app with
  :class:`werkzeug.middleware.proxy_fix.ProxyFix` (or similar) first.

  Ideally, use a WAF or corresponding load balancer feature instead. Only use this if
  you can't use one of those.

  Args:
    cidrs (sequence of str): IPv4/IPv6 networks in CIDR notation to block by
      client IP, eg ``2a03:2880::/32``
    user_agents (sequence of str): regular expressions to match case
      insensitively against the ``User-Agent`` request header
  """
  networks = [ip_network(c) for c in cidrs]
  user_agent_re = (re.compile('|'.join(user_agents), re.IGNORECASE)
                   if user_agents else None)

  def handler():
    if networks and request.remote_addr:
      try:
        addr = ip_address(request.remote_addr)
        if addr and any(addr in net for net in networks):
          abort(403)
      except ValueError:
        pass

    ua = request.headers.get('User-Agent')
    if user_agent_re and ua and user_agent_re.search(ua):
      abort(403)

  return handler


def block_cross_origin(exempt_paths=(), report_only=False):
  """Returns a Flask ``before_request`` handler that blocks cross-origin requests.

  CSRF protection based on browsers' Fetch Metadata headers instead of tokens.
  Allows unsafe (non-GET/HEAD/OPTIONS) requests whose ``Origin`` matches
  ``Host``. Otherwise, rejects them if ``Sec-Fetch-Site`` is
  anything other than ``same-origin`` or ``none``, including ``same-site``, or
  if there's no ``Sec-Fetch-Site`` and ``Origin`` doesn't match. Allows requests
  with neither header, since they're not from browsers.
  Blocked requests are aborted with HTTP 403. Install with::

      app.before_request(block_cross_origin(exempt_paths=[...]))

  Logic is based on https://words.filippo.io/csrf/

  More background:
  https://community.owasp.org/attacks/csrf
  https://developer.mozilla.org/en-US/docs/Web/Security/Attacks/CSRF#fetch_metadata
  https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Sec-Fetch-Site

  Args:
    exempt_paths (sequence of str): path prefixes to allow cross-origin
      requests to, eg APIs that browser clients on other sites call with bearer
      tokens
    report_only (bool): if True, only log requests that would be blocked, don't
      block them
  """
  def handler():
    if (request.method in ('GET', 'HEAD', 'OPTIONS')
        or any(request.path.startswith(p) for p in exempt_paths)):
      return

    site = request.headers.get('Sec-Fetch-Site')
    origin = request.headers.get('Origin')
    if origin and urllib.parse.urlparse(origin).netloc == request.host:
      return
    elif site:
      if site in ('same-origin', 'none'):
        return
    elif not origin:
      return

    msg = f'cross-origin {request.method} {request.path} , Sec-Fetch-Site {site} Origin {origin}'
    if report_only:
      logger.warning(f'Would block {msg}')
      return

    logger.info(f'Blocking {msg}')
    abort(403)

  return handler


def cached(cache, timeout, headers=(), extra_key=None, status_codes=range(200, 500)):
  """Thin flask-caching wrapper with defaults for HTTP responses.

  Skips the cache if the ``cache`` URL query parameter is ``false`` or if the
  request has a session or any cookies. Also, does not store the response in the
  cache if its status code isn't in ``status_codes`` or if there are any flashed
  messages.

  To evict a response, use :meth:`flask_caching.Cache.delete_cached` with the
  ``path`` kwarg, and ``query_args`` if the URL has query parameters. It evicts the
  ``GET`` response for the current request's scheme and host. Requires flask-caching
  2.5 or later. Not supported with ``headers`` or ``extra_key``.

  Args:
    cache (:class:`flask_caching.Cache`)
    timeout (:class:`datetime.timedelta`)
    headers: sequence of str, optional headers to include in the cache key
    extra_key (callable): optional, called with the view's args, returns an extra value to
      include in the cache key, eg the logged in user's id
    status_codes (collection of int): optional, HTTP status codes to cache,
      including 2xx and 3xx. Defaults to everything except 5xx.
  """
  # TODO: make new thread-safe Cache subclass
  # for eg https://console.cloud.google.com/errors/detail/CKL6udCe3IuR9QE;time=P30D?project=brid-gy
  def response_filter(resp):
    """Return False if the response shouldn't be cached."""
    resp = make_response(resp)
    return (not get_flashed_messages() and 'Set-Cookie' not in resp.headers and
            resp.status_code in status_codes)

  def unless():
    # make Flask add Vary: Cookie to the response. only needed until we require Flask
    # 3.1.3, which does this whenever we use session at all. earlier versions don't
    # when we only check whether it's empty, like below.
    session.accessed = True
    return bool(session or request.cookies or
                request.args.get('cache', '').lower() == 'false')

  def decorator(f):
    # catch werkzeug HTTPExceptions, eg raised by abort(), and return them
    # instead of letting them propagate, so that flask-cache can cache them
    @functools.wraps(f)
    def httpexception_to_return(*args, **kwargs):
      try:
        return f(*args, **kwargs)
      except HTTPException as e:
        return e

    decorated = cache.cached(
      int(timeout.total_seconds()),
      query_string=True,
      response_filter=response_filter,
      unless=unless,
    )(httpexception_to_return)

    orig_make_cache_key = decorated.make_cache_key

    def make_cache_key(*args, use_request=False, **kwargs):
      extra = None
      # flask-caching sets use_request when it's serving the current request
      if use_request:
        method = request.method
        path = request.path
        if extra_key:
          extra = extra_key(*args, **kwargs)
      else:
        # called by Cache.delete_cached, inside a different request
        assert not headers and not extra_key, \
          "can't evict views that are cached with headers or extra_key"
        method = 'GET'
        path = kwargs['path']
        assert path, 'path is required'
        kwargs['query_args'] = kwargs.get('query_args') or ''

      header_vals = '  '.join(request.headers.get(h, '') for h in sorted(headers))
      query = orig_make_cache_key(*args, use_request=use_request, **kwargs)
      key = f'{method} {request.host_url} {path} {query} {header_vals} {extra!r}'
      # hash so that keys fit in memcached's 250 byte limit and don't have characters
      # that it or cachelib don't allow
      hashed = hashlib.sha256(key.encode()).hexdigest()
      logger.debug(f'cache key for {method} {request.host_url} {path} : {hashed}')
      return hashed

    decorated.make_cache_key = make_cache_key

    return decorated

  return decorator


def headers(headers, error_codes=(404,)):
  """Flask decorator that adds headers to the response.

  Args:
    headers (dict mapping str header name to str value)
    error_codes (sequence of int): 4xx and 5xx HTTP codes to include the headers
      with, along with 2xx and 3xx.
  """
  def decorator(fn):
    @functools.wraps(fn)
    def decorated(*args, **kwargs):
      try:
        ret = fn(*args, **kwargs)
      except HTTPException as e:
        if e.code in error_codes:
          if not e.response:
            e.response = make_response(html.escape(e.description), e.code, e.get_headers())
          e.response.headers.update(headers)
        raise

      resp = make_response(ret)
      if resp.status_code < 400 or resp.status_code in error_codes:
        resp.headers.update(headers)
      return resp

    return decorated

  return decorator


def cloud_tasks_only(log=True):
  """Flask decorator that returns HTTP 401 if the request isn't from Cloud Tasks.

  (...or from App Engine Cron.)

  Ignored if ``LOCAL_SERVER`` is True.

  https://cloud.google.com/tasks/docs/creating-appengine-handlers#reading-headers
  https://cloud.google.com/appengine/docs/standard/scheduling-jobs-with-cron-yaml#securing_urls_for_cron

  Must be used *below* :meth:`flask.Flask.route`, eg::

      @app.route('/path')
      @cloud_tasks_only()
      def handler():
          ...

  Args:
    log (boolean): whether to log the task name. If None, task name is logged
      only if the traceparent HTTP header is not set.
  """
  def decorator(fn):
    @functools.wraps(fn)
    def decorated(*args, **kwargs):
      task = request.headers.get('X-AppEngine-TaskName')
      if (not task and APP_ENGINE_CRON_HEADER not in request.headers
          and not LOCAL_SERVER):
        return 'Internal only', 401

      if log or (log is None and not request.headers.get('traceparent')):
        logger.info(f"Task {task}")

      return fn(*args, **kwargs)

    return decorated

  return decorator


def canonicalize_domain(to_domain, from_domains=None):
  """WSGI middleware that redirects one or more domains to a canonical domain.

  Preserves scheme, path, and query.

  Install with eg::

      app = flask.Flask(...)
      app.before_request(canonicalize_domain('new.com', from_domains=('old1.com', 'old2.org')))

  Args:
    to_domain: str
    from_domains: str or sequence of str, or None for all domains except
      ``to_domain``, ``localhost``, and ``127.0.0.1``, on any port
  """
  if isinstance(from_domains, str):
    from_domains = [from_domains]

  def fn():
    parsed = urllib.parse.urlparse(request.url)
    # not using request.host because it includes port
    if from_domains is None:
      should_redirect = (parsed.netloc != to_domain
                         and parsed.hostname not in ('localhost', '127.0.0.1'))
    else:
      should_redirect = parsed.netloc in from_domains

    if should_redirect:
      canonicalized = urllib.parse.urlunparse(parsed._replace(netloc=to_domain))
      return redirect(canonicalized, code=301)

  return fn


def canonicalize_request_domain(to_domain, from_domains=None):
  """Flask handler decorator that redirects to a canonical domain.


  Use *below* :meth:`flask.Flask.route`, eg::

      @app.route('/path')
      @canonicalize_request_domain('bar.com', from_domains='foo.com')
      def handler():
          ...

  Args:
    to_domain: str
    from_domains: str or sequence of str, or None for all domains. See
      :func:`canonicalize_domain`.
  """
  def decorator(fn):
    @functools.wraps(fn)
    def decorated(*args, **kwargs):
      return canonicalize_domain(to_domain, from_domains=from_domains)() or fn(*args, **kwargs)

    return decorated

  return decorator


def disable_if_read_only(render_fn=render_template):
  """Decorator that serves the planned maintenance page instead when READ_ONLY.

  Requires
  """
  def decorator(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
      if appengine_info.READ_ONLY:
        return render_fn('planned_maintenance.html'), 503
      return fn(*args, **kwargs)
    return wrapper

  return decorator


class XrdOrJrd(View):
  """Renders and serves an XRD or JRD file.

  JRD is served if the request path ends in .jrd or .json, or the format query
  parameter is ``jrd`` or ``json``, or the request`s Accept header includes
  ``jrd`` or ``json``.

  XRD is served if the request path ends in .xrd or .xml, or the format query
  parameter is ``xml`` or ``xrd``, or the request's Accept header includes
  ``xml`` or ``xrd``.

  Otherwise, defaults to DEFAULT_TYPE.

  Subclasses must override :meth:`template_prefix()`` and
  :meth:`template_vars()``. URL route variables are passed through to
  :meth:`template_vars()`` as keyword args.
  """
  JRD = 'jrd'
  XRD = 'xrd'
  JRD_CONTENT_TYPES = ('application/jrd+json', 'application/json')
  XRD_CONTENT_TYPES = ('application/xrd+xml', 'application/xml', 'text/xml')
  DEFAULT_TYPE = JRD
  """Either ``JRD`` or ``which``, the type to return by default if the request
  doesn't ask for one explicitly with the Accept header."""

  def template_prefix(self):
    """Returns template filename, without extension."""
    raise NotImplementedError()

  def template_vars(self, **kwargs):
    """Returns a dict with template variables.

    URL route variables are passed through as kwargs.
    """
    raise NotImplementedError()

  def _type(self):
    """Returns XRD or JRD."""
    format = request.args.get('format', '').lower()
    ext = os.path.splitext(request.path)[1]

    if ext in ('.jrd', '.json') or format in ('jrd', 'json'):
      return self.JRD
    elif ext in ('.xrd', '.xml') or format in ('xrd', 'xml'):
      return self.XRD

    # offer the default type first so that it wins ties
    assert self.DEFAULT_TYPE in (self.JRD, self.XRD)
    offers = self.JRD_CONTENT_TYPES + self.XRD_CONTENT_TYPES
    if self.DEFAULT_TYPE == self.XRD:
      offers = self.XRD_CONTENT_TYPES + self.JRD_CONTENT_TYPES

    match = request.accept_mimetypes.best_match(offers)
    if match in self.JRD_CONTENT_TYPES:
      return self.JRD
    elif match in self.XRD_CONTENT_TYPES:
      return self.XRD

    return self.DEFAULT_TYPE

  @headers({'Vary': 'Accept'})
  def dispatch_request(self, **kwargs):
    data = self.template_vars(**kwargs)
    assert isinstance(data, dict)

    # Content-Types are from https://tools.ietf.org/html/rfc7033#section-10.2
    if self._type() == self.JRD:
        return data, {'Content-Type': 'application/jrd+json'}

    template = f'{self.template_prefix()}.{self._type()}'
    return (render_template(template, **data),
            {'Content-Type': 'application/xrd+xml; charset=utf-8'})


class FlashErrors(View):
    """Wraps a Flask :class:`flask.view.View` and flashes errors.

    Mostly used with OAuth endpoints.

    TODO: unify with :func:`handle_exception`?

    Attributes:
      * ON_ERROR_REDIRECT_TO (str): class level, path to redirect to on error. Defaults to `` / login``.
    """
    ON_ERROR_REDIRECT_TO = '/login'

    def dispatch_request(self):
        try:
            return super().dispatch_request()
        except (ValueError, requests.RequestException) as e:
            logger.warning(f'{self.__class__.__name__} error', exc_info=True)
            _, body = util.interpret_http_exception(e)
            flash(body or str(e))
            return redirect(self.ON_ERROR_REDIRECT_TO)
