"""Unit tests for flask_util.py."""
import datetime
import os
from pathlib import Path
import tempfile
import unittest

from flask import (
  abort,
  Flask,
  flash,
  get_flashed_messages,
  make_response,
  request,
)
from flask.views import View
from flask_caching import Cache
from markupsafe import Markup
from werkzeug.exceptions import BadRequest, HTTPException, NotFound

from .. import flask_util
from ..flask_util import bool_param, get_required_param


class FlaskUtilTest(unittest.TestCase):
  def setUp(self):
    self.app = Flask('test_flask_util')
    self.app.url_map.converters['regex'] = flask_util.RegexConverter
    self.app.config.from_mapping({
      'TESTING': True,
      'SECRET_KEY': 'sooper seekret',
      'CACHE_TYPE': 'SimpleCache',
    })
    self.client = self.app.test_client()

  def test_regex_converter(self):
    @self.app.route('/<regex("abc|def"):letters>')
    def fn(letters):
      return ''

    with self.app.test_client() as client:
      resp = client.get('/def')
      self.assertEqual(200, resp.status_code)
      self.assertEqual('def', request.view_args['letters'])

      resp = client.get('/xyz')
      self.assertEqual(404, resp.status_code)

  def test_get_required_param(self):
    for ctx in (
        self.app.test_request_context('/?x=y&z='),
        self.app.test_request_context(method='POST', data={'x': 'y', 'z': ''}),
    ):
      with ctx:
        self.assertEqual('y', get_required_param('x'))
        with self.assertRaises(BadRequest):
            get_required_param('z')
        with self.assertRaises(BadRequest):
            get_required_param('a')

  def test_bool_param(self):
    for ctx in (
        self.app.test_request_context('/?x=true&y=false&z='),
        self.app.test_request_context(
          method='POST', data={'x': 'true', 'y': 'false', 'z': ''}),
    ):
      with ctx:
        self.assertTrue(bool_param('x'))
        self.assertFalse(bool_param('y'))
        self.assertFalse(bool_param('z'))
        self.assertFalse(bool_param('a'))

  def test_block(self):
    self.app.before_request(flask_util.block(
      cidrs=['2a03:2880::/32', '57.141.0.0/16'],
      user_agents=['meta-externalagent', 'Bytespider'],
    ))

    @self.app.route('/')
    def fn():
      return 'ok'

    for environ, headers, expected in (
        ({}, {}, 200),
        ({'REMOTE_ADDR': '1.2.3.4'}, {}, 200),
        ({'REMOTE_ADDR': '1.2.3.4'}, {'User-Agent': 'Mozilla/5.0'}, 200),
        # blocked IPs
        ({'REMOTE_ADDR': '57.141.4.73'}, {}, 403),
        ({'REMOTE_ADDR': '2a03:2880:f804:28::'}, {}, 403),
        # blocked user agents, case insensitive
        ({}, {'User-Agent': 'meta-externalagent/1.1 (+https://...)'}, 403),
        ({}, {'User-Agent': 'compatible; bytespider; foo'}, 403),
    ):
      with self.subTest(environ=environ, headers=headers):
        resp = self.client.get('/', environ_base=environ, headers=headers)
        self.assertEqual(expected, resp.status_code)

  def test_block_no_args(self):
    self.app.before_request(flask_util.block())

    @self.app.route('/')
    def fn():
      return 'ok'

    resp = self.client.get('/', environ_base={'REMOTE_ADDR': '57.141.4.73'},
                           headers={'User-Agent': 'meta-externalagent'})
    self.assertEqual(200, resp.status_code)

  def test_block_cross_origin(self):
    self.app.before_request(flask_util.block_cross_origin())

    @self.app.route('/', methods=['GET', 'POST', 'PUT', 'DELETE'])
    def fn():
      return 'ok'

    for method, headers, expected in (
        # safe methods are always allowed
        ('GET', {'Sec-Fetch-Site': 'cross-site'}, 200),
        ('HEAD', {'Sec-Fetch-Site': 'cross-site'}, 200),
        ('OPTIONS', {'Sec-Fetch-Site': 'cross-site'}, 200),
        # non-browser clients send neither header
        ('POST', {}, 200),
        ('POST', {'Sec-Fetch-Site': 'same-origin'}, 200),
        ('POST', {'Sec-Fetch-Site': 'none'}, 200),
        ('POST', {'Sec-Fetch-Site': 'same-site'}, 403),
        ('POST', {'Sec-Fetch-Site': 'cross-site'}, 403),
        ('PUT', {'Sec-Fetch-Site': 'cross-site'}, 403),
        ('DELETE', {'Sec-Fetch-Site': 'cross-site'}, 403),
        # older browsers without Sec-Fetch-Site fall back to Origin
        ('POST', {'Origin': 'http://localhost'}, 200),
        ('POST', {'Origin': 'https://evil.example'}, 403),
        ('POST', {'Origin': 'null'}, 403),
        # Safari sometimes sends cross-site for same-origin form POSTs
        ('POST', {'Sec-Fetch-Site': 'cross-site', 'Origin': 'http://localhost'}, 200),
        ('POST', {'Sec-Fetch-Site': 'cross-site', 'Origin': 'https://evil.example'}, 403),
    ):
      with self.subTest(method=method, headers=headers):
        resp = self.client.open('/', method=method, headers=headers)
        self.assertEqual(expected, resp.status_code)

  def test_block_cross_origin_exempt_paths(self):
    self.app.before_request(flask_util.block_cross_origin(exempt_paths=['/api/']))

    @self.app.post('/api/foo')
    def api():
      return 'ok'

    @self.app.post('/apix')
    def apix():
      return 'ok'

    headers = {'Sec-Fetch-Site': 'cross-site'}
    self.assertEqual(200, self.client.post('/api/foo', headers=headers).status_code)
    self.assertEqual(403, self.client.post('/apix', headers=headers).status_code)

  def test_block_cross_origin_report_only(self):
    self.app.before_request(flask_util.block_cross_origin(report_only=True))

    @self.app.post('/')
    def fn():
      return 'ok'

    resp = self.client.post('/', headers={'Sec-Fetch-Site': 'cross-site'})
    self.assertEqual(200, resp.status_code)

  def test_cached(self):
    cache = Cache(self.app)
    calls = 0

    def view():
      nonlocal calls
      calls += 1

      if 'flash' in request.args:
        flash('foo')

      resp = make_response(str(calls))

      if 'set-cookie' in request.args:
        resp.set_cookie('kooky')

      if '500' in request.args:
        resp.status_code = 500

      return resp

    @self.app.route('/foo')
    @flask_util.cached(cache, datetime.timedelta(days=1))
    def foo():
      return view()

    client = self.app.test_client(use_cookies=False)
    client.get('/foo?500')
    self.assertEqual(1, calls)

    client.get('/foo?500')
    self.assertEqual(2, calls)

    client.get('/foo?flash')
    self.assertEqual(3, calls)

    client.get('/foo?cache=false')
    self.assertEqual(4, calls)

    client.get('/foo?xyz')
    self.assertEqual(5, calls)

    client.get('/foo?abc')
    self.assertEqual(6, calls)

    resp = client.get('/foo?abc')
    self.assertEqual(6, calls)
    self.assertEqual('6', resp.get_data(as_text=True))

    client.get('/foo')
    self.assertEqual(7, calls)

    client.get('/foo', headers={'Cookie': 'bar'})
    self.assertEqual(8, calls)

    client.get('/foo?set-cookie')
    self.assertEqual(9, calls)

    resp = client.get('/foo')
    self.assertEqual(9, calls)
    self.assertEqual('7', resp.get_data(as_text=True))

    resp = client.head('/foo?head')
    self.assertEqual(10, calls)

    resp = client.get('/foo?head')
    self.assertEqual(11, calls)
    self.assertEqual('11', resp.get_data(as_text=True))

    # cache key should use full URL
    resp = client.get('/foo', base_url='https://foo/')
    self.assertEqual(12, calls)

    # cache key should include scheme
    resp = client.get('/foo', base_url='http://foo/')
    self.assertEqual(13, calls)

  def test_cached_status_codes(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/<int:code>')
    @flask_util.cached(cache, datetime.timedelta(days=1), status_codes=(200, 404, 500))
    def view(code):
      nonlocal calls
      calls += 1
      if code == 404:
        flask_util.error('asdf', status=404)
      return '', code

    for code, expected_calls in (
        (200, 1),
        (302, 2),
        (400, 2),
        (404, 1),
        (500, 1),
        (502, 2),
    ):
      with self.subTest(code=code):
        calls = 0
        for _ in range(2):
          resp = self.client.get(f'/{code}')
          self.assertEqual(code, resp.status_code)
        self.assertEqual(expected_calls, calls)

  def test_cached_flask_util_error(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/error')
    @flask_util.cached(cache, datetime.timedelta(days=1))
    def error():
      nonlocal calls
      calls += 1
      flask_util.error('asdf', status=400)

    resp = self.client.get('/error')
    self.assertEqual(400, resp.status_code)
    self.assertEqual(1, calls)

    resp = self.client.get('/error')
    self.assertEqual(400, resp.status_code)
    self.assertEqual(1, calls)

  def test_cached_session(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/foo')
    @flask_util.cached(cache, datetime.timedelta(days=1))
    def foo():
      nonlocal calls
      calls += 1
      return str(calls)

    # not cached, then cached
    for _ in range(2):
      resp = self.client.get('/foo')
      self.assertEqual('1', resp.get_data(as_text=True))
      self.assertEqual('Cookie', resp.headers['Vary'])

    with self.client.session_transaction() as sess:
      sess['x'] = 'y'

    for i in range(2, 4):
      resp = self.client.get('/foo')
      self.assertEqual(str(i), resp.get_data(as_text=True))
      self.assertEqual('Cookie', resp.headers['Vary'])

    with self.client.session_transaction() as sess:
      sess.clear()

    resp = self.client.get('/foo')
    self.assertEqual('1', resp.get_data(as_text=True))

  def test_cached_long_path(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/<path:_>')
    @flask_util.cached(cache, datetime.timedelta(days=1))
    def foo(_):
      nonlocal calls
      calls += 1
      return str(calls)

    prefix = f'/a b!{"☕" * 300}'
    for _ in range(2):
      for url, expected in (
          (f'{prefix}x', '1'),
          (f'{prefix}y', '2'),
          (f'{prefix}y?z', '3'),
      ):
        resp = self.client.get(url)
        self.assertEqual(expected, resp.get_data(as_text=True))

    # should be valid memcached keys
    keys = list(cache.cache._cache)
    self.assertEqual(3, len(keys))
    for key in keys:
      self.assertRegex(key, r'^[a-z0-9_]{1,250}$')

  def test_cached_long_header(self):
    cache = Cache(self.app)

    @self.app.route('/<path>')
    @flask_util.cached(cache, datetime.timedelta(days=1), headers=('Accept',))
    def foo(path):
      return path + request.headers['Accept'][-1]

    for path in 'foo', 'bar':
      for suffix in 'x', 'y':
        resp = self.client.get(f'/{path}', headers={'Accept': 'z' * 300 + suffix})
        self.assertEqual(path + suffix, resp.get_data(as_text=True))

  def test_cached_extra_key(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/<id>')
    @flask_util.cached(cache, datetime.timedelta(days=1),
                       extra_key=lambda id: (id, request.headers['X']))
    def foo(id):
      nonlocal calls
      calls += 1
      return str(calls)

    for x, expected in ('a', '1'), ('b', '2'), ('a', '1'), ('b', '2'):
      resp = self.client.get('/foo', headers={'X': x})
      self.assertEqual(expected, resp.get_data(as_text=True))

  def test_cached_raised_redirect(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/foo')
    @flask_util.cached(cache, datetime.timedelta(days=1))
    def foo():
      nonlocal calls
      calls += 1
      raise flask_util.Found(location='http://bar/')

    for _ in range(2):
      resp = self.client.get('/foo')
      self.assertEqual(302, resp.status_code)
      self.assertEqual('http://bar/', resp.headers['Location'])
      self.assertEqual(1, calls)

  @unittest.skipUnless(hasattr(Cache, 'delete_cached'), 'requires flask-caching 2.5')
  def test_cached_delete_cached(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/foo/<id>')
    @flask_util.cached(cache, datetime.timedelta(days=1))
    def foo(id):
      nonlocal calls
      calls += 1
      return str(calls)

    @self.app.route('/evict', methods=['POST'])
    def evict():
      return str(cache.delete_cached(foo, path='/foo/a'))

    for path, expected in (
        ('/foo/a', '1'),
        ('/foo/a?x=y', '2'),
        ('/foo/b', '3'),
    ):
      self.assertEqual(expected, self.client.get(path).get_data(as_text=True))

    # the evicting request's own method and query params shouldn't matter
    self.assertEqual('True', self.client.post('/evict?z').get_data(as_text=True))

    for path, expected in (
        ('/foo/a', '4'),
        ('/foo/a?x=y', '2'),
        ('/foo/b', '3'),
    ):
      self.assertEqual(expected, self.client.get(path).get_data(as_text=True))

  def test_error_unknown_status_code(self):
    with self.assertRaises(HTTPException) as e:
      flask_util.error('asdf', status=521)

    self.assertEqual(HTTPException, e.exception.__class__)
    self.assertEqual(521, e.exception.response.status_code)
    self.assertEqual('asdf', e.exception.response.get_data(as_text=True))

  def test_cached_headers(self):
    cache = Cache(self.app)
    calls = 0

    @self.app.route('/foo')
    @flask_util.cached(cache, datetime.timedelta(days=1),
                       headers=('Accept', 'Vary'))
    def foo():
      nonlocal calls
      calls += 1
      return ''

    client = self.app.test_client()
    client.get('/foo', headers={'Accept': 'bar'})
    self.assertEqual(1, calls)

    client.get('/foo', headers={'Accept': 'bar'})
    self.assertEqual(1, calls)

    client.get('/foo', headers={'Accept': 'baz'})
    self.assertEqual(2, calls)

    client.get('/foo', headers={'Accept': 'baz', 'Vary': 'biff'})
    self.assertEqual(3, calls)

    client.get('/foo', headers={'Accept': 'bar'})
    self.assertEqual(3, calls)

    client.get('/foo', headers={'Accept': 'baz', 'Vary': 'biff'})
    self.assertEqual(3, calls)

  def test_headers(self):
    ret = 'OK'
    headers = {'A': 'B', 'C': 'D'}

    @self.app.route('/foo')
    @flask_util.headers(headers)
    def foo():
      nonlocal ret
      return ret

    client = self.app.test_client()

    resp = client.get('/foo')
    self.assertEqual(200, resp.status_code)
    self.assertEqual('OK', resp.get_data(as_text=True))
    self.assertEqual('B', resp.headers['A'])
    self.assertEqual('D', resp.headers['C'])

    ret = ('?', {'X': 'Y'})
    resp = client.get('/foo')
    self.assertEqual(200, resp.status_code)
    self.assertEqual('?', resp.get_data(as_text=True))
    self.assertEqual('B', resp.headers['A'])
    self.assertEqual('D', resp.headers['C'])
    self.assertEqual('Y', resp.headers['X'])

    with self.app.test_request_context():
      ret = make_response(ret)

    resp = client.get('/foo')
    self.assertEqual(200, resp.status_code)
    self.assertEqual('?', resp.get_data(as_text=True))
    self.assertEqual('B', resp.headers['A'])
    self.assertEqual('D', resp.headers['C'])
    self.assertEqual('Y', resp.headers['X'])

  def test_headers_escape_exception_description(self):
    @self.app.route('/foo')
    @flask_util.headers({})
    def foo():
      raise NotFound('a<b')

    resp = self.app.test_client().get('/foo')
    self.assertEqual(404, resp.status_code)
    self.assertEqual('a&lt;b', resp.get_data(as_text=True))

  def test_headers_exception(self):
    @self.app.route('/foo')
    @flask_util.headers({'A': 'B'}, error_codes=(431,))
    def foo():
      abort(int(request.args['code']), 'fooey')

    client = self.app.test_client()

    resp = client.get('/foo?code=431')
    self.assertEqual(431, resp.status_code)
    self.assertEqual('B', resp.headers['A'])

    resp = client.get('/foo?code=501')
    self.assertEqual(501, resp.status_code)
    self.assertNotIn('A', resp.headers)

  def test_headers_returned_error(self):
    @self.app.route('/foo')
    @flask_util.headers({'A': 'B'}, error_codes=(431,))
    def foo():
      return 'fooey', int(request.args['code'])

    for code, expected in (302, 'B'), (431, 'B'), (503, None):
      with self.subTest(code=code):
        resp = self.client.get(f'/foo?code={code}')
        self.assertEqual(code, resp.status_code)
        self.assertEqual(expected, resp.headers.get('A'))

  def test_no_cache_sessions(self):
    self.app.after_request(flask_util.no_cache_sessions)

    @self.app.route('/public')
    @flask_util.headers({'Cache-Control': 'public, max-age=3600'})
    def public():
      return 'OK'

    @self.app.route('/no-cache')
    @flask_util.headers({'Cache-Control': 'no-cache'})
    def no_cache():
      return 'OK'

    @self.app.route('/none')
    def none():
      return 'OK'

    for path, expected in (
        ('/public', 'public, max-age=3600'),
        ('/no-cache', 'no-cache'),
        ('/none', None),
    ):
      with self.subTest(path=path):
        resp = self.client.get(path)
        self.assertEqual(expected, resp.headers.get('Cache-Control'))
        self.assertNotIn('Vary', resp.headers)

    session_client = self.app.test_client()
    with session_client.session_transaction() as sess:
      sess['x'] = 'y'

    cookie_client = self.app.test_client()
    cookie_client.set_cookie('logins', 'x')

    for client in session_client, cookie_client:
      for path, expected in (
          ('/public', 'no-store'),
          ('/no-cache', 'no-cache'),
          ('/none', None),
      ):
        with self.subTest(path=path, client=client):
          resp = client.get(path)
          self.assertEqual(expected, resp.headers.get('Cache-Control'))

  def test_send_static(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    static = Path(tmp.name) / 'static'
    (static / 'sub').mkdir(parents=True)
    file = static / 'sub' / 'x.css'
    (Path(tmp.name) / 'secret').write_text('nope')

    def write(contents):
      # some container builds, eg GCP buildpacks, set all files to the same mtime
      file.write_text(contents)
      os.utime(file, (315532801, 315532801))

    @self.app.route('/files/<path:filename>')
    def static_file(filename):
      return flask_util.send_static(static, filename)

    write('a { color: #000 }')
    first = self.client.get('/files/sub/x.css')
    self.assertEqual(200, first.status_code)
    self.assertEqual('a { color: #000 }', first.get_data(as_text=True))
    self.assertEqual('text/css; charset=utf-8', first.headers['Content-Type'])
    self.assertEqual('no-cache', first.headers['Cache-Control'])
    self.assertNotIn('Last-Modified', first.headers)

    etag = first.headers['ETag']
    resp = self.client.get('/files/sub/x.css', headers={'If-None-Match': etag})
    self.assertEqual(304, resp.status_code)
    self.assertEqual(etag, resp.headers['ETag'])

    # same size and mtime, different contents
    write('a { color: #fff }')
    for headers in (
        {'If-None-Match': etag},
        {'If-Modified-Since': 'Tue, 01 Jan 1980 00:00:01 GMT'},
    ):
      with self.subTest(headers=headers):
        resp = self.client.get('/files/sub/x.css', headers=headers)
        self.assertEqual(200, resp.status_code)
        self.assertEqual('a { color: #fff }', resp.get_data(as_text=True))
        self.assertNotEqual(etag, resp.headers['ETag'])

    for path in 'missing.css', 'sub', '../secret', '%2e%2e/secret', 'sub/x%00.css':
      with self.subTest(path=path):
        self.assertEqual(404, self.client.get(f'/files/{path}').status_code)

  def test_default_modern_headers(self):
    self.app.after_request(flask_util.default_modern_headers)

    @self.app.route('/foo')
    def foo():
      return 'OK'

    @self.app.route('/bar')
    @flask_util.headers({'Access-Control-Expose-Headers': 'X-Custom'})
    def bar():
      return 'OK'

    client = self.app.test_client()

    resp = client.get('/foo')
    self.assertEqual(200, resp.status_code)
    self.assertEqual('*', resp.headers['Access-Control-Allow-Origin'])
    self.assertEqual('DPoP-Nonce, Link',
                     resp.headers['Access-Control-Expose-Headers'])
    self.assertEqual(
      "script-src 'self'; object-src 'none'; base-uri 'none'; report-to csp",
      resp.headers['Content-Security-Policy'])
    # self.assertEqual('csp="/csp-report"', resp.headers['Reporting-Endpoints'])

    resp = client.get('/bar')
    self.assertEqual(200, resp.status_code)
    self.assertEqual('X-Custom', resp.headers['Access-Control-Expose-Headers'])

  def test_csp_report(self):
    self.app.post(flask_util.CSP_REPORT_PATH)(flask_util.csp_report)
    client = self.app.test_client()

    with self.assertLogs(flask_util.logger) as logs:
      resp = client.post('/csp-report', content_type='application/reports+json',
                         data='[{"type": "csp-violation", "body": {}}]')

    self.assertEqual(204, resp.status_code)
    self.assertEqual(["""\
INFO:webutil.flask_util:CSP report: [
  {
    "type": "csp-violation",
    "body": {}
  }
]"""], logs.output)

  def test_canonicalize_domain_get(self):
    @self.app.route('/', defaults={'_': ''})
    @self.app.route('/<path:_>')
    def view(_):
      return '', 204

    self.app.before_request(flask_util.canonicalize_domain('to.org', from_domains='from.com'))

    # should redirect
    for url in '/', '/a/b/c', '/d?x=y':
      for scheme in 'http', 'https':
        resp = self.client.get(url, base_url=f'{scheme}://from.com')
        self.assertEqual(301, resp.status_code)
        self.assertEqual(f'{scheme}://to.org{url}', resp.headers['Location'])

    # shouldn't redirect
    for base_url in 'http://abc.net', 'https://to.org':
      resp = self.client.get('/', base_url=base_url)
      self.assertEqual(204, resp.status_code)
      self.assertNotIn('Location', resp.headers)

  def test_canonicalize_domain_post(self):
    @self.app.route('/<path:_>', methods=['POST'])
    def view(_):
      return '', 204

    self.app.before_request(
      flask_util.canonicalize_domain('to.org', from_domains=('from.com', 'from.net')))

    # should redirect and include *args
    for base_url in 'http://from.com', 'http://from.net':
      resp = self.client.post('/x/y', base_url=base_url)
      self.assertEqual(301, resp.status_code)
      self.assertEqual('http://to.org/x/y', resp.headers['Location'])

    # shouldn't redirect, should include *args
    for base_url in 'http://abc.net', 'https://to.org':
      resp = self.client.post('/x/y', base_url=base_url)
      self.assertEqual(204, resp.status_code)
      self.assertNotIn('Location', resp.headers)

  def test_canonicalize_domain_from_all(self):
    @self.app.route('/<path:_>')
    def view(_):
      return '', 204

    self.app.before_request(flask_util.canonicalize_domain('to.org'))

    # should redirect
    for base_url in 'http://abc.net', 'https://x.to.org', 'http://to.org:8080':
      resp = self.client.get('/x?y=z', base_url=base_url)
      self.assertEqual(301, resp.status_code)
      self.assertEqual(f'{base_url.split(":")[0]}://to.org/x?y=z',
                       resp.headers['Location'])

    # shouldn't redirect
    for base_url in ('https://to.org', 'http://localhost', 'http://localhost:8080',
                     'http://127.0.0.1', 'http://127.0.0.1:5000'):
      resp = self.client.get('/x', base_url=base_url)
      self.assertEqual(204, resp.status_code)
      self.assertNotIn('Location', resp.headers)

  def test_canonicalize_request_domain_decorator(self):
    @self.app.route('/x')
    @flask_util.canonicalize_request_domain('bar.com', from_domains='foo.com')
    def view():
      return 'OK'

    resp = self.client.get('/x')
    self.assertEqual(200, resp.status_code)

    resp = self.client.get('/x', base_url='http://foo.com/')
    self.assertEqual(301, resp.status_code)
    self.assertEqual('http://bar.com/x', resp.headers['Location'])

  def test_flash(self):
    with self.app.test_request_context('/'):
      flask_util.flash('foo')
      flask_util.flash('b<a>r')
      flask_util.flash(Markup('<b>{}</b>').format('<i>'))
      msgs = get_flashed_messages()
      self.assertEqual(['foo', 'b&lt;a&gt;r', '<b>&lt;i&gt;</b>'], msgs)
      for msg in msgs:
        self.assertIsInstance(msg, Markup)

  def test_handle_exception_http_exception(self):
    with self.app.test_request_context('/'):
      resp = flask_util.handle_exception(NotFound())
    self.assertEqual(404, resp.status_code)

  def test_handle_exception_runtime_error(self):
    with self.app.test_request_context('/'):
      with self.assertRaises(RuntimeError):
        flask_util.handle_exception(RuntimeError('oops'))

  def test_flash_errors(self):
    class Base(View):
      def dispatch_request(self):
        raise ValueError('bad input')

    class MyView(flask_util.FlashErrors, Base):
      pass

    self.app.add_url_rule('/flash-errors', view_func=MyView.as_view('flash_errors'))

    with self.app.test_client() as client:
      resp = client.get('/flash-errors')
      self.assertEqual(302, resp.status_code)
      self.assertEqual('/login', resp.headers['Location'])
      self.assertEqual(['bad input'], get_flashed_messages())

  def test_cloud_tasks_only(self):
    @self.app.route('/', methods=['POST'])
    @flask_util.cloud_tasks_only()
    def handler():
      return 'OK'

    got = self.client.post('/', headers={
        flask_util.CLOUD_TASKS_TASK_HEADER: '123',
    })
    self.assertEqual(200, got.status_code)
    self.assertEqual('OK', got.get_data(as_text=True))

    got = self.client.post('/')
    self.assertEqual(401, got.status_code)


class XrdOrJrdTest(unittest.TestCase):
  def setUp(self):
    super().setUp()

    class TestView(flask_util.XrdOrJrd):
      def template_prefix(self):
        return 'test_handler_template'

      def template_vars(self, **kwargs):
        return {'foo': 'bar'}

    self.TestView = TestView

    self.app = Flask('XrdOrJrdTest')
    self.app.config['TESTING'] = True
    self.app.template_folder = os.path.dirname(__file__)

    view_func = TestView.as_view('XrdOrJrdTest')
    self.app.add_url_rule('/', view_func=view_func)
    self.app.add_url_rule('/<path>', view_func=view_func)

    self.client = self.app.test_client()

  def assert_jrd(self, resp, expected={'foo': 'bar'}):
    self.assertEqual(200, resp.status_code)
    self.assertEqual('application/jrd+json', resp.headers['Content-Type'])
    self.assertEqual('Accept', resp.headers['Vary'])
    self.assertEqual(expected, resp.json)

  def assert_xrd(self, resp, expected='<XRD><Foo>bar</Foo></XRD>'):
    self.assertEqual(200, resp.status_code)
    self.assertEqual('application/xrd+xml; charset=utf-8',
                     resp.headers['Content-Type'])
    self.assertEqual('Accept', resp.headers['Vary'])
    self.assertEqual(expected, resp.get_data(as_text=True))

  def test_xrd_or_jrd_handler_default_jrd(self):
    self.assert_jrd(self.client.get('/'))
    for resp in (self.client.get('/x.xrd'),
                 self.client.get('/x.xml'),
                 self.client.get('/?format=xrd'),
                 self.client.get('/?format=xml'),
                 self.client.get('/', headers={'Accept': 'application/xrd+xml'}),
                 self.client.get('/', headers={'Accept': 'application/xml'}),
                 ):
      self.assert_xrd(resp)

  def test_xrd_or_jrd_handler_default_xrd(self):
    self.TestView.DEFAULT_TYPE = flask_util.XrdOrJrd.XRD

    self.assert_xrd(self.client.get('/'))
    for resp in (self.client.get('/x.jrd'),
                 self.client.get('/x.json'),
                 self.client.get('/?format=jrd'),
                 self.client.get('/?format=json'),
                 self.client.get('/', headers={'Accept': 'application/jrd+json'}),
                 self.client.get('/', headers={'Accept': 'application/json'}),
                 ):
      self.assert_jrd(resp)

  def test_xrd_or_jrd_handler_accept_header_quality(self):
    self.assert_xrd(self.client.get('/', headers={
      'Accept': 'application/jrd+json; q=0.5, application/xrd+xml',
    }))

    self.TestView.DEFAULT_TYPE = flask_util.XrdOrJrd.XRD
    self.assert_jrd(self.client.get('/', headers={
      'Accept': 'application/jrd+json, application/xrd+xml; q=0.5',
    }))

  def test_xrd_or_jrd_handler_accept_header_equal_quality_uses_default(self):
    self.assert_jrd(self.client.get('/', headers={
      'Accept': 'application/xrd+xml, application/jrd+json',
    }))

    self.TestView.DEFAULT_TYPE = flask_util.XrdOrJrd.XRD
    self.assert_xrd(self.client.get('/', headers={
      'Accept': 'application/jrd+json, application/xrd+xml',
    }))

  def test_xrd_or_jrd_handler_accept_header_other_types_use_default(self):
    self.TestView.DEFAULT_TYPE = flask_util.XrdOrJrd.XRD
    for accept in 'application/activity+json', 'text/html', '*/*':
      with self.subTest(accept=accept):
        self.assert_xrd(self.client.get('/', headers={'Accept': accept}))
