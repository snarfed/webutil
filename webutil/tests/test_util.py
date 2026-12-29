# -*- coding: utf-8 -*-
"""Unit tests for util.py.

Supports Python 3. Should not depend on App Engine API or SDK packages.
"""
from concurrent import futures
import datetime
import http.client
import io
import ipaddress
import logging
import socket
import ssl
from email.message import Message
from unittest.mock import MagicMock, patch
from requests.cookies import extract_cookies_to_jar
from urllib.error import HTTPError, URLError
import urllib.parse, urllib.request

import googleapiclient.errors
from flask import Flask, request
import grpc
from markupsafe import escape, Markup
import httplib2
from oauthlib.oauth2.rfc6749.errors import OAuth2Error, TokenExpiredError
import prawcore.exceptions
import requests
import requests_oauth2client
from requests_hardened.ip_filter import InvalidIPAddress
from requests_hardened.ip_filter_adapter import IPFilterAdapter
import tumblpy
import tweepy
import urllib3
from webob import exc
from websockets import http11
from websockets.exceptions import (
  ConnectionClosedError,
  InvalidHandshake,
  InvalidStatus,
  InvalidStatusCode,
  ProtocolError,
)
from werkzeug.datastructures import Headers
from werkzeug.exceptions import BadGateway, BadRequest

from .. import testutil, util
from ..testutil import requests_response, UrlopenResult
from ..util import json_dumps, json_loads

ORIG_USER_AGENT = util.user_agent

class UtilTest(testutil.TestCase):

  def setUp(self):
    super(UtilTest, self).setUp()
    util.follow_redirects_cache.clear()
    util.set_user_agent(ORIG_USER_AGENT)

  def test_to_xml(self):
    self.assert_equals('', util.to_xml({}))
    self.assert_equals('\n<a>3.14</a>\n<b>xyz</b>\n',
                       util.to_xml({'a': 3.14, 'b': 'xyz'}))
    self.assert_equals('\n<a></a>\n',
                       util.to_xml({'a': None}))
    self.assert_equals('\n<a></a>\n',
                       util.to_xml({'a': ''}))
    self.assert_equals('\n<a></a>\n',
                       util.to_xml({'a': {}}))
    self.assert_equals('\n<a>0</a>\n',
                       util.to_xml({'a': 0}))
    self.assert_equals('\n<a>1</a>\n<a>2</a>\n',
                       util.to_xml({'a': [1, 2]}))
    self.assert_equals("""
<a>
<b>
<c>x</c>
<d>y</d>
</b>
<e>2</e>
<e>3</e>
</a>
""", util.to_xml({'a': {'b': {'c': 'x', 'd': 'y'}, 'e': (2, 3), }}))

  def test_trim_nulls(self):
    # basic
    self.assertEqual(None, util.trim_nulls(None))
    self.assertEqual('foo', util.trim_nulls('foo'))
    self.assertEqual([], util.trim_nulls([]))
    self.assertEqual({}, util.trim_nulls({}))
    self.assertEqual(set(), util.trim_nulls(set()))
    self.assertEqual((), util.trim_nulls(()))
    self.assertEqual({1: 0}, util.trim_nulls({1: 0}))  # numeric zero

    # lists
    self.assertEqual([{'xyz': 3}], util.trim_nulls([{'abc': None, 'xyz': 3}]))
    self.assertEqual({'a': ['b'], 'd': ['e']}, util.trim_nulls(
        {'a': ['b'], 'c': [None], 'd': [None, 'e', None], 'f': [[{}], {'a': []}]}))
    self.assertEqual({}, util.trim_nulls({1: None, 2: [], 3: {}, 4: set(),
                                          5: frozenset()}))

    # sets
    self.assertEqual(set((1, 2)), util.trim_nulls(set((1, None, 2))))
    self.assertEqual({'a': set(['b']), 'd': set(['e'])}, util.trim_nulls(
        {'a': set(['b']), 'c': set([None]), 'd': set([None, 'e', None])}))
    self.assertEqual(set(), util.trim_nulls(set((None,))))

    # dicts
    self.assertEqual({1: 2, 3: 4}, util.trim_nulls({1: 2, 3: 4}))
    self.assertEqual({3: 4, 2: 9}, util.trim_nulls({1: None, 3: 4, 5: [], 2: 9}))
    self.assertEqual({1: {3: 4}}, util.trim_nulls({1: {2: [], 3: 4}, 5: {6: None}}))

    # iterator and generator
    self.assertEqual(['a', 'b'], list(util.trim_nulls(iter(['a', None, 'b']))))
    self.assertEqual(['a', 'b'], list(util.trim_nulls(iter(['a', None, 'b']))))

    # ignore
    self.assertEqual({'a': None}, util.trim_nulls({'a': None}, ignore=('a',)))
    self.assertEqual({'a': [None]}, util.trim_nulls({'a': [None]}, ignore=('a',)))
    self.assertEqual(['a'], util.trim_nulls(['a', None], ignore=('a',)))
    self.assertEqual({'a': {'b': ''}}, util.trim_nulls({'a': {'b': ''}},
                                                       ignore=('a',)))
    self.assertEqual({'a': {'b': None}}, util.trim_nulls({'a': {'b': None}},
                                                         ignore=('a', 'b')))

    # keep_empty_values_in
    self.assertEqual(
      {'a': {'b': ''}},
      util.trim_nulls({'a': {'b': ''}, 'c': None}, keep_empty_values_in=('a',)))
    self.assertEqual(
      {'x': [{'a': {'b': None, 'c': [None]}}]},
      util.trim_nulls({'x': [{'a': {'b': None, 'c': [None]}, 'd': ''}]},
                      keep_empty_values_in=['a']))
    self.assertEqual({}, util.trim_nulls({'a': {}, 'b': {'a': None}},
                                         keep_empty_values_in={'a'}))

  def test_uniquify(self):
    self.assertEqual([], util.uniquify(None))
    self.assertEqual([], util.uniquify([]))
    self.assertEqual([3], util.uniquify((3,)))
    self.assertEqual([3, 2, 4, 5, 9],
                     util.uniquify([3, 3, 2, 3, 4, 3, 5, 9, 9, 9, 3]))

  def test_get_list(self):
    for dict, expected in (
        ({}, []),
        ({9: 9}, []),
        ({0: []}, []),
        ({0: ()}, []),
        ({0: [3]}, [3]),
        ({0: (3, 4)}, [3, 4]),
        ({0: set((3, 4))}, [3, 4]),
        ({0: 2}, [2]),
        ({0: None}, []),
      ):
      self.assertEqual(expected, util.get_list(dict, 0))

  def test_pop_list(self):
    obj = {'a': 1}
    self.assertEqual([1], util.pop_list(obj, 'a'))
    self.assertEqual({}, obj)

    self.assertEqual([], util.pop_list(obj, 'a'))
    self.assertEqual({}, obj)

  def test_encode(self):
    coffee = u'☕'
    coffee_utf8 = coffee.encode('utf-8')

    for expected, input in (
        (None, None),
        (1.23, 1.23),
        (True, True),
        (b'xyz', 'xyz'),
        (b'xyz', u'xyz'),
        (coffee_utf8, coffee),
        ([], []),
        ((), ()),
        ({}, {}),
        (set(), set()),
        ([1, coffee_utf8], [1, coffee]),
        ({coffee_utf8: 1, 2: coffee_utf8, 3: [4, set((coffee_utf8,))]},
         {coffee: 1, 2: coffee, 3: [4, set((coffee,))]}),
        (set((coffee_utf8,)), set((coffee,))),
        ((b'xyz', [coffee_utf8], b'abc'), ('xyz', [coffee], 'abc')),
    ):
      self.assertEqual(expected, util.encode(input))

  def test_encode_encoding(self):
    coffee = u'☕'
    coffee_utf16 = coffee.encode('utf-16')
    x_utf16 = 'x'.encode('utf-16')

    for expected, input in (
        (coffee_utf16, coffee),
        ([coffee_utf16], [coffee]),
        ((coffee_utf16,), (coffee,)),
        ({coffee_utf16}, {coffee}),
        ({coffee_utf16: [{x_utf16: coffee_utf16}]}, {coffee: [{'x': coffee}]}),
    ):
      self.assertEqual(expected, util.encode(input, 'utf-16'))

  def test_get_first(self):
    for dict, expected in (
        ({}, None),
        ({9: 9}, None),
        ({0: None}, None),
        ({0: []}, None),
        ({0: [3]}, 3),
        ({0: (3, 4, 5)}, 3),
      ):
      self.assertEqual(expected, util.get_first(dict, 0))

    self.assertEqual('default', util.get_first({}, 0, 'default'))

  def test_get_url(self):
    for val, expected in (
        (None, None),
        ({}, None),
        ([], []),
        ({'x': 'y'}, None),
        ({'url': 'foo'}, 'foo'),
        ({'url': ['foo', 'x']}, 'foo'),
      ):
      self.assertEqual(expected, util.get_url(val))

    for val, expected in (
        ({}, None),
        ({'a': 'b'}, None),
        ({'x': 'y'}, 'y'),
        ({'x': {'url': 'foo'}}, 'foo'),
        ({'x': {'url': ['foo', 'x']}}, 'foo'),
      ):
      self.assertEqual(expected, util.get_url(val, 'x'))

  def test_get_urls(self):
    for val, expected in (
        (None, []),
        ({}, []),
        ([], []),
        ([None, 'asdf', {'url': 'qwert'}, {'foo': 'bar'}, {}],
         ['asdf', 'qwert']),
    ):
      self.assertEqual(expected, util.get_urls({'key': val}, 'key'))

    self.assertEqual(['bar'], util.get_urls(
      {'outer': [{'url': 'foo'}, {'inner': {'url': 'bar'}}]}, 'outer', 'inner'))

  def test_favicon_for_url(self):
    for url in ('http://a.org/b/c?d=e&f=g', 'https://a.org/b/c', 'http://a.org/'):
      self.assertEqual('http://a.org/favicon.ico', util.favicon_for_url(url))

  def test_domain_from_link(self):
    dfl = util.domain_from_link

    for url in None, '':
      self.assertIsNone(dfl(url))

    self.assert_equals('localhost', dfl('http://localhost/foo'))
    self.assert_equals('a.b.c.d', dfl('http://a.b.c.d/foo'))

    for url in ('asdf.com', 'https://asdf.com/', 'asdf.com/foo?bar#baz',
                'asdf.com:1234', '//asdf.com/foo/bar'):
      self.assert_equals('asdf.com', dfl(url, minimize=True))
      self.assert_equals('asdf.com', dfl(url, minimize=False))

    for url in ('www.asdf.com', 'm.asdf.com', 'mobile.asdf.com/foo?bar#baz',
                'https://m.asdf.com/foo?bar#baz'):
      self.assert_equals('asdf.com', dfl(url, minimize=True))

    self.assert_equals('www.asdf.com', dfl('www.asdf.com', minimize=False))
    self.assert_equals('m.asdf.com', dfl('m.asdf.com', minimize=False))
    self.assert_equals('mobile.asdf.com', dfl('mobile.asdf.com/foo?bar#baz', minimize=False))
    self.assert_equals('m.asdf.com', dfl('https://m.asdf.com/foo?bar#baz', minimize=False))

    self.assert_equals('asdf.com.', dfl('http://asdf.com./x'))
    self.assert_equals('⊙.de', dfl('http://⊙.de/x'))
    self.assert_equals('abc⊙.de', dfl('http://abc⊙.de/x'))
    self.assert_equals('abc.⊙.de', dfl('http://abc.⊙.de/x'))

    for bad_link in ('', '  ', 'a&b.com', 'http://', 'file:///',
                     """12345'"\\'\\");|]*\x00{\r\n<\x00>�''💡"""):
      self.assert_equals(None, dfl(bad_link))

  def test_domain_or_parent_in(self):
    for expected, inputs in (
        (False, [
          ('', []), ('', ['']), ('x', []), ('x', ['']), ('x.y', []),
          ('x.y', ['']), ('', ['x', 'y']), ('', ['x.y']), ('x', ['y']),
          ('xy', ['y', 'x']), ('x', ['yx']), ('v.w.x', ['v.w', 'x.w']),
          ('x', ['', 'y', 'xy', 'yx', 'xx', 'xxx']),
          ('http://x/y', ['', 'y', 'xy', 'yx', 'xx', 'xxx']),
        ]),
        (True, [
          ('x', ['x']), ('x', ['x', 'y']), ('x', ['y', 'x']),
          ('http://x/a', ['y', 'x']),
          ('w.x', ['x']),
          ('http://w.x/a', ['x']),
          ('u.v.w.x', ['y', 'v.w.x']),
          ('https://u.v.w.x/b/c', ['y', 'v.w.x']),
          ('wss://x/a', ['y', 'x']),
        ])):
      for input, domains in inputs:
        self.assertEqual(expected, util.domain_or_parent_in(input, domains),
                          repr((input, domains, expected)))

    with self.assertRaises(ValueError):
      util.domain_or_parent_in('x', 'y')

  def test_update_scheme(self):
    # Should only upgrade http -> https, never downgrade
    with Flask(__name__).test_request_context('/'):
      request.scheme = 'http'
      for orig in 'http', 'https':
        self.assertEqual(orig + "://foo", util.update_scheme(orig + "://foo", request))
      request.scheme = 'https'
      for orig in 'http', 'https':
        self.assertEqual("https://foo", util.update_scheme(orig + "://foo", request))

  def test_schemeless(self):
    for expected, url in (
        ('', ''),
        ('/path', '/path'),
        ('//foo', '//foo'),
        ('//foo', 'http://foo'),
        ('//foo.bar/baz', 'http://foo.bar/baz'),
        ('//foo.bar/baz', 'https://foo.bar/baz'),
      ):
      self.assertEqual(expected, util.schemeless(url))

    self.assertEqual('foo', util.schemeless('http://foo/', slashes=False))
    self.assertEqual('foo/bar', util.schemeless('http://foo/bar/', slashes=False))

  def test_fragmentless(self):
    for expected, url in (
        ('', ''),
        ('/path', '/path'),
        ('http://foo', 'http://foo'),
        ('http://foo', 'http://foo#bar'),
        ('http://foo/bar?baz', 'http://foo/bar?baz#baj'),
      ):
      self.assertEqual(expected, util.fragmentless(url))

  def test_content_type(self):
    for expected, content_type in (
        ('text/html', 'text/html'),
        ('text/html', 'text/html; charset=utf-8'),
        ('text/html', ' Text/HTML ;charset=UTF-8'),
        ('application/ld+json',
         'application/ld+json; profile="https://www.w3.org/ns/activitystreams"'),
      ):
      self.assertEqual(expected, util.content_type(
        requests_response('', content_type=content_type)))

    self.assertIsNone(util.content_type(requests_response('', content_type='None')))

  def test_is_homepage(self):
    for url in ('http://foo', 'http://foo/', 'https://foo.com', 'https://foo.com/',
                'https://foo.com/?', 'https://foo.com/#'):
      self.assertTrue(util.is_homepage(url), url)

    for url in ('', 'http://foo/bar', 'http://foo/?x=y', 'http://foo/#baz',
                'http://foo#baz'):
      self.assertFalse(util.is_homepage(url), url)

  def test_clean_url(self):
    for unchanged in '', 'http://foo', 'http://foo#bar', 'http://foo?x=y&z=w':
      self.assertEqual(unchanged, util.clean_url(unchanged))

    for bad in None, 'http://foo]', 3.14, ['http://foo']:
      self.assertIsNone(util.clean_url(bad))

    self.assertEqual('http://foo',
                     util.clean_url('http://foo?utm_source=x&utm_campaign=y'
                                     '&source=rss----12b80d28f892---4'))
    self.assertEqual('http://foo?a=b&c=d',
                     util.clean_url('http://foo?a=b&utm_source=x&c=d'
                                     '&source=rss----12b80d28f892---4'))
    self.assertEqual('http://foo?source=not-rss',
                     util.clean_url('http://foo?&source=not-rss'))

    # escaped delimiters in param names and values are preserved
    for unchanged in ('http://foo?a=b%26c', 'http://foo?a%3Db=c',
                      'http://foo?a=b%3Dc'):
      self.assertEqual(unchanged, util.clean_url(unchanged))

  def test_quote_path(self):
    for unchanged in '', 'foo', 'http://foo', 'http://foo#bar', 'http://foo?x=y&z=w':
      self.assertEqual(unchanged, util.quote_path(unchanged))

    for input, expected in (
        ('http://x/☕', 'http://x/%E2%98%95'),
        ('http://x/foo ☕ bar', 'http://x/foo%20%E2%98%95%20bar'),
        ('http://☕:☕@☕.com/☕?☕=☕&☕=☕#☕', 'http://☕:☕@☕.com/%E2%98%95?☕=☕&☕=☕#☕'),
    ):
      self.assertEqual(expected, util.quote_path(input))

  def test_normalize_url(self):
    for url in 'http://foo', 'http://FOO/', 'http://FoO/':
      self.assertEqual('http://foo/', util.normalize_url(url))

    self.assertEqual('http://foo',
                     util.normalize_url('http://foo', trailing_slash=False))
    self.assertEqual('http://foo/',
                     util.normalize_url('http://foo/', trailing_slash=False))

  def test_dedupe_urls(self):
    self.assertEqual([], util.dedupe_urls([]))
    self.assertEqual([], util.dedupe_urls(['', None, '']))
    self.assertEqual(['http://foo/'], util.dedupe_urls(['http://foo']))
    self.assertEqual(['http://foo/'], util.dedupe_urls(['http://foo', 'http://foo']))
    self.assertEqual(['http://foo/'], util.dedupe_urls(['http://foo', 'http://foo/']))
    self.assertEqual(['https://foo/'], util.dedupe_urls([
      'https://foo', 'http://foo', 'https://foo/', 'http://foo/']))
    self.assertEqual(['https://foo/'],
                     util.dedupe_urls(['http://foo', '', 'https://foo/']))
    self.assertEqual(['http://foo/bar', 'http://foo/bar/'],
                     util.dedupe_urls(['http://foo/bar', 'http://foo/bar/', None, '']))
    self.assertEqual(['http://foo/'],
                     util.dedupe_urls(['http://foo', 'http://FOO/', 'http://FoO/']))
    self.assertEqual(['http://foo/', 'http://foo:80/', 'http://foo:3333/'],
                     util.dedupe_urls(['http://foo', 'http://foo:80/',
                                       'http://foo:3333/']))

    self.assertEqual([{'url': 'http://foo/'}, {'url': 'http://bar/'}],
                     util.dedupe_urls([{'url': 'http://foo'},
                                       {'url': 'http://FOO/'},
                                       {'url': 'http://bar'}]))
    self.assertEqual(
      [{'stream': {'url': 'http://foo/'}}, {'stream': {'url': 'http://bar/'}}],
       util.dedupe_urls([{'stream': {'url': 'http://foo'}},
                         {'stream': {'url': 'http://FOO/'}},
                         {'stream': {'url': 'http://bar'}}],
                        key='stream'))

    self.assertEqual(['http://foo', 'http://foo/'],
                     util.dedupe_urls(['http://foo', 'http://foo/', 'http://foo'],
                                      trailing_slash=False))

  def test_tag_uri(self):
    self.assertEqual('tag:x.com:foo', util.tag_uri('x.com', 'foo'))
    self.assertEqual('tag:x.com,2013:foo',
                      util.tag_uri('x.com', 'foo', year=2013))

  def test_parse_tag_uri(self):
    self.assertEqual(('x.com', 'foo'), util.parse_tag_uri('tag:x.com,2013:foo'))
    self.assertEqual(('x.com', 'foo'), util.parse_tag_uri('tag:x.com:foo'))
    self.assertEqual(None, util.parse_tag_uri('asdf'))

  def test_parse_acct_uri(self):
    self.assertEqual(('me', 'x.com'), util.parse_acct_uri('acct:me@x.com'))
    self.assertEqual(('me', 'x.com'), util.parse_acct_uri('acct:@me@x.com'))
    self.assertEqual(('me', 'x.com'),
                      util.parse_acct_uri('acct:me@x.com', ['x.com', 'y.com']))
    self.assertRaises(ValueError, util.parse_acct_uri, 'mailto:me@x.com')
    self.assertRaises(ValueError, util.parse_acct_uri, 'acct:foo')
    self.assertRaises(ValueError, util.parse_acct_uri, 'acct:me@a.com', ['x.com'])

  def test_extract_links(self):
    self.assertEqual([], util.extract_links(None))
    self.assertEqual([], util.extract_links(''))
    self.assertEqual([], util.extract_links('asdf qwert'))

    for text in ('http://foo.com',
                 '  http://foo.com  ',
                 '  http://foo.com \n http://foo.com  ',
                 'x http://foo.com\ny',
                 'x\thttp://foo.com.',
                 'x\rhttp://foo.com! ',
                 'x http://foo.com? ',
                 '<a href="http://foo.com">',
                 "<a href='http://foo.com'>",
                 '<a href="xyz">http://foo.com</a>',
                 ):
      self.assertEqual(['http://foo.com'], util.extract_links(text),
                        f'Failed on {text!r}')

    self.assertEqual(
      ['http://foo.com', 'https://www.bar.com'],
      util.extract_links('x http://foo.com y https://www.bar.com z'))
    self.assertEqual(
      ['http://foo.com', 'http://bar.com'],
      util.extract_links('asdf http://foo.com qwert <a class="x" href="http://bar.com" >xyz</a> www.baz.com'))

    # trailing slash
    self.assertEqual(['http://foo.com/'],
                      util.extract_links('x http://foo.com/'))

    # trailing dash
    self.assertEqual(['http://foo.com/z-'],
                      util.extract_links('x http://foo.com/z-'))

    # omit trailing close parentheses (eg in markdown links)
    self.assertEqual(['http://xy/z'], util.extract_links('[abc](http://xy/z)'))
    self.assertEqual(['http://xy/z'], util.extract_links('[abc](http://xy/z).'))
    self.assertEqual(['http://xy/z'], util.extract_links('([abc](http://xy/z))'))

    # query
    self.assertEqual(['http://foo.com/bar?baz=baj'],
                      util.extract_links('http://foo.com/bar?baz=baj y'))

    # trailing paren inside link vs outside
    self.assertEqual(['http://example/inside_(parens)'],
                      util.extract_links('http://example/inside_(parens)'))
    self.assertEqual(['http://example/outside_parens'],
                      util.extract_links('(http://example/outside_parens)'))

    # preserve order
    self.assertEqual([f'http://{c}' for c in ('a', 'b', 'c', 'd')],
                      util.extract_links('http://a http://b http://c http://d'))

    # emoji in domain
    self.assertEqual(['http://☕⊙.ws'],
                     util.extract_links('emoji http://☕⊙.ws domain'))

  def test_linkify(self):
    for unchanged in (
        '',
        'x.c',
        'asdf qwert',
        # should ignore email addresses, handles
        'hi@gmail.com',
        'hi＠gmail.com',
        '@foo.com',
    ):
      with self.subTest(input=unchanged):
        got = util.linkify(unchanged)
        self.assertIsInstance(got, Markup)
        self.assertEqual(unchanged, got)

    for expected, input in (
        ('<a href="http://foo.com">http://foo.com</a>', 'http://foo.com'),
        ('<a href="http://foo.com/">http://foo.com/</a>', 'http://foo.com/'),
        ('<a href="http://foo.com/y">http://foo.com/y</a>', 'http://foo.com/y'),
        ('<a href="http://www.foo">www.foo</a>', 'www.foo'),
        ('<a href="http://x.computer">x.computer</a>', 'x.computer'),
        ('<a href="http://www.foo:80">www.foo:80</a>', 'www.foo:80'),
        ('<a href="http://www.foo:80/x">www.foo:80/x</a>', 'www.foo:80/x'),
        ('asdf <a href="http://t.co/asdf">http://t.co/asdf</a> qwert',
         'asdf http://t.co/asdf qwert'),
        ('<a href="http://foo.co/?bar&amp;baz">http://foo.co/?bar&amp;baz</a>',
         'http://foo.co/?bar&baz'),
        ('<a href="http://www.foo.com">www.foo.com</a>', 'www.foo.com'),
        ('a <a href="http://www.foo.com">www.foo.com</a> b', 'a www.foo.com b'),
        # https://github.com/snarfed/bridgy/issues/325#issuecomment-67923098
        ('<a href="https://github.com/pfefferle/wordpress-indieweb-press-this">https://github.com/pfefferle/wordpress-indieweb-press-this</a> &gt;',
         'https://github.com/pfefferle/wordpress-indieweb-press-this >'),
        ('interesting how twitter auto-links it <a href="http://example.com/a_link_(with_parens)">http://example.com/a_link_(with_parens)</a> vs. (<a href="http://example.com/a_link_without">http://example.com/a_link_without</a>)',
         'interesting how twitter auto-links it http://example.com/a_link_(with_parens) vs. (http://example.com/a_link_without)'),
        ('links separated by punctuation <a href="http://foo.com">http://foo.com</a>, <a href="http://bar.com/">http://bar.com/</a>; <a href="http://baz.com/?s=query">http://baz.com/?s=query</a>; did it work?',
         'links separated by punctuation http://foo.com, http://bar.com/; http://baz.com/?s=query; did it work?'),
        ('&#34;<a href="http://foo.com">http://foo.com</a>&#34;,', '"http://foo.com",'),
        # multiple trailing punctuation chars
        ('<a href="http://foo.com">http://foo.com</a>... x', 'http://foo.com... x'),
        ('x <a href="http://example.com/a">http://example.com/a</a>).. y',
         'x http://example.com/a).. y'),
        ('&#39;<a href="http://foo.com">http://foo.com</a>&#39;,', "'http://foo.com',"),
        ('<a href="http://aÇb.com">http://aÇb.com</a>', 'http://aÇb.com'),
        ('<a href="http://a☕⊙b.com">http://a☕⊙b.com</a>', 'http://a☕⊙b.com'),
        ('<a href="http://a☕⊙b.com">a☕⊙b.com</a>', 'a☕⊙b.com'),
        ('<a href="http://☕⊙.ws">http://☕⊙.ws</a>', 'http://☕⊙.ws'),
        ('ぴくしぶ：<a href="http://pixiv.net/users/222255">pixiv.net/users/222255</a>', 'ぴくしぶ：pixiv.net/users/222255')
        # TODO: implement
        # see comments in regexps at top of util.py for details
        # ('<a href="http://☕⊙.ws">☕⊙.ws</a>', '☕⊙.ws'),
    ):
      with self.subTest(input=input, expected=expected):
        self.assertEqual(expected, util.linkify(input))

    # test skip_bare_cc_tlds
    for unchanged in ('x ab.ws y', 'x ☕⊙.ws y'):
      self.assertEqual(unchanged, util.linkify(unchanged, skip_bare_cc_tlds=True))

  def test_pretty_link(self):
    pl = util.pretty_link
    self.assertEqual(Markup('<a href="http://foo">foo</a>'), pl('http://foo'))
    self.assertIsInstance(pl('http://foo'), Markup)
    self.assertEqual('<a href="http://foo/">foo</a>', pl('http://foo/'))
    self.assertEqual('<a href="http://foo?bar=baz#biff">foo?bar=baz#biff</a>',
                     pl('http://foo?bar=baz#biff'))
    self.assertEqual('<a attr="val" href="http://foo">foo</a>',
                      pl('http://foo', attrs={'attr': 'val'}))
    self.assertEqual('<a target="_blank" href="http://foo">foo</a>',
                      pl('http://foo', new_tab=True))
    self.assertEqual('<a href="http://www.foo">foo</a>', pl('http://www.foo'))
    self.assertEqual('<a title="foo/bar" href="http://www.foo/bar">foo/ba...</a>',
                      pl('http://www.foo/bar', max_length=6))
    self.assertEqual('<a title="foo/bar/baz" href="http://foo/bar/baz">foo/ba...</a>',
                      pl('http://foo/bar/baz', max_length=6))
    self.assertEqual('<a title="foo/bar/baz" href="http://foo/bar/baz">foo/ba...</a>',
                      pl('http://foo/bar/baz', max_length=6))

    self.assertEqual('<a href="http://foo/bar/baz">bar/baz</a>',
                      pl('http://foo/bar/baz', keep_host=False))
    self.assertEqual('<a title="bar/baz" href="http://foo/bar/baz">bar/ba...</a>',
                      pl('http://foo/bar/baz', keep_host=False, max_length=6))

    self.assertEqual('<a href="http://foo">foo</a>', pl('http://foo', text=''))
    self.assertEqual('<a href="http://foo">biff</a>',
                      pl('http://foo', text='biff'))

    self.assertEqual('<a href="http://%3Ca%3Eb">&lt;a&gt;b</a>',
                     pl('http://<a>b'))
    self.assertEqual('<a href="http://%3Ca%3Eb">d&lt;e</a>',
                      pl('http://<a>b', text='d<e'))
    self.assertEqual('<a href="http://foo/&#34;a">foo/&#34;a</a>',
                     pl('http://foo/"a'))
    self.assertEqual('<a href="http://foo?a=b&amp;c=d">foo?a=b&amp;c=d</a>',
                     pl('http://foo?a=b&c=d'))
    self.assertEqual('<a attr="&#34;&gt;&lt;b&gt;" href="http://foo">foo</a>',
                     pl('http://foo', attrs={'attr': '"><b>'}))

    self.assertEqual('<a href="http://foo">foo <span class="glyphicon glyphicon-bar"></span></a>',
                     pl('http://foo', glyphicon='bar'))
    self.assertEqual('<a href="http://foo">🌐 foo</a>',
                     pl('http://foo', text_prefix='🌐'))
    self.assertEqual('<a href="http://foo">&lt;b&gt; foo</a>',
                     pl('http://foo', text_prefix='<b>'))
    self.assertEqual('<a href="http://foo"><b>x</b> foo</a>',
                     pl('http://foo', text_prefix=Markup('<b>x</b>')))
    self.assertEqual('<a href="http://%3Ca%3Eb">&lt;a&gt;b <span class="glyphicon glyphicon-bar"></span></a>',
                     pl('http://<a>b', glyphicon='bar'))

    # default text max length is full domain plus 14 chars
    self.assertEqual(
      '<a href="http://foo/bar/baz/baj/XY">foo/bar/baz/baj/XY</a>',
      pl('http://foo/bar/baz/baj/XY'))
    self.assertEqual(
      '<a title="foo/bar/baz/baj/asdf_qwert" href="http://foo/bar/baz/baj/asdf_qwert">foo/bar/baz/baj/as...</a>',
      pl('http://foo/bar/baz/baj/asdf_qwert'))

    # default link max length is 30 chars
    self.assertEqual('<a title="123456789012345678901234567890TOOMUCH" href="http://foo">123456789012345678901234567890...</a>',
                     pl('http://foo', text='123456789012345678901234567890TOOMUCH'))
    self.assertEqual('<a title="barbazbaj" href="http://foo">bar...</a>',
                     pl('http://foo', text='barbazbaj', max_length=3))

    # unquote URL escape chars and decode UTF-8 in link text, title
    expected = '<a href="http://x/ben-werdm%C3%BCller">x/ben-werdmüller</a>'
    url = 'http://x/ben-werdm%C3%BCller'
    self.assertEqual(expected, pl(str(url)))

    self.assertEqual(
      """<a title="a &lt;b&#34; &#39;c &amp;d" href="http://foo">a &lt;b&#34; &#39;c &amp;...</a>""",
      pl('http://foo', text="""a <b" 'c &d""", max_length=10))

    # pass through unicode chars gracefully(ish)
    self.assertEqual('<a href="http://x/ben-werdmüller">x/ben-werdmüller</a>',
                     pl('http://x/ben-werdmüller'))

    self.assertEqual('<a href="http://aÇb.com">aÇb.com</a>', pl('http://aÇb.com'))
    self.assertEqual('<a href="http://a☕⊙b.com">a☕⊙b.com</a>',
                     pl('http://a☕⊙b.com'))

    # non-web schemes aren't linked
    self.assertEqual('javascript:aler...', pl('javascript:alert(1)'))
    self.assertEqual('x&lt;y', pl('javascript:alert(1)', text='x<y'))
    self.assertIsInstance(pl('javascript:alert(1)', text='x<y'), Markup)
    self.assertEqual('abc', pl('data:text/html,<b>', text='abc'))

  @patch.object(util, 'PRETTY_LINK_TITLE_MAX_LEN', new=11)
  def test_pretty_link_title_max_len(self):
    self.assertEqual('<a title="foo bar baz..." href="http://a.com">foo bar...</a>',
                     util.pretty_link('http://a.com', text='foo bar baz biff',
                                      max_length=7))

  def test_linkify_escapes_html(self):
    for input, expected in (
        ('x <b> y', 'x &lt;b&gt; y'),
        ('http://a<b>.com', 'http://a&lt;b&gt;.com'),
        ('<http://a.com/>', '&lt;<a href="http://a.com/">http://a.com/</a>&gt;'),
        ('x <a href="http://a.com/">y</a>',
         'x &lt;a href=&#34;<a href="http://a.com/">http://a.com/</a>&#34;&gt;y&lt;/a&gt;'),
    ):
      with self.subTest(input=input):
        self.assertEqual(expected, util.linkify(input))

    self.assertEqual(
      'bad <a href="http://a.com/?x=1&amp;y=2">a.com/?x=1&amp;y=2</a>',
      util.linkify('bad http://a.com/?x=1&y=2', pretty=True))

  def test_linkify_markup_input(self):
    with self.assertRaises(AssertionError):
      util.linkify(Markup('<b>x</b>'))

  def test_linkify_pretty(self):
    def lp(val):
      return util.linkify(val, pretty=True, max_length=6)

    self.assertEqual('', lp(''))
    self.assertEqual('asdf qwert', lp('asdf qwert'))
    self.assertEqual('x <a href="http://foo.co">foo.co</a> y', lp('x http://foo.co y'))
    self.assertEqual(
      'x <a title="foo.ly/baz/baj" href="http://www.foo.ly/baz/baj">foo.ly...</a> y',
      lp('x http://www.foo.ly/baz/baj y'))
    self.assertEqual(
      'x <a title="foo.co/bar?baz=baj#biff" href="http://foo.co/bar?baz=baj#biff">foo.co...</a> y',
      lp('x http://foo.co/bar?baz=baj#biff y'))

    self.assertEqual(
      'ぴくしぶ：<a title="pixiv.net/users/222255" href="http://pixiv.net/users/222255">pixiv....</a>',
      lp('ぴくしぶ：pixiv.net/users/222255'))

    # should ignore email addresses
    val = 'ᵖᵒᵉᵗʳʸ • ᵃʳᵗ ♡︎ －\n📩 hi＠gmail.com '
    self.assertEqual(val, util.linkify(val))

  def test_parse_iso8601(self):
    for val, offset, usecs in (
      ('2012-07-23 05:54:49', None, 0),
      ('   2012-07-23 05:54:49   ', None, 0),
      ('2012-07-23T05:54:49', None, 0),
      ('2012-07-23 05:54:49.123', None, 123000),
      ('2012-07-23T05:54:49.0', None, 0),
      ('2012-07-23 05:54:49Z', 0, 0),
      ('2012-07-23 05:54:49.000123Z', 0, 123),
      ('2012-07-23T05:54:49.00012300Z', 0, 123),
      ('2012-07-23T05:54:49+0000', 0, 0),
      ('2012-07-23 05:54:49.00-0000', 0, 0),
      ('2012-07-23T05:54:49.010203+0130', 90, 10203),
      ('2012-07-23 05:54:49-1300', -780, 0),
      ('2012-07-23T05:54:49.123-13:00', -780, 123000),
    ):
      dt = util.parse_iso8601(val)
      self.assertEqual(datetime.datetime(2012, 7, 23, 5, 54, 49, usecs),
                       dt.replace(tzinfo=None))
      if offset is not None:
        offset = datetime.timedelta(minutes=offset)
      self.assertEqual(offset, dt.utcoffset())

  def test_parse_iso8601_duration(self):
    for bad in (None, '', 'bad'):
        self.assertIsNone(util.parse_iso8601_duration(bad))

    for input, expected in (
        ('P0D', (0, 0)),
        (' PT0M ', (0, 0)),
        ('PT2M3S', (0, 123)),
        ('P1Y2M3W4DT5H0M6S', (365 + 2 * 30 + 3 * 7 + 4, 5 * 60 * 60 + 6)),
    ):
        self.assertEqual(datetime.timedelta(*expected),
                         util.parse_iso8601_duration(input))

  def test_to_iso8601_duration(self):
    for bad in (None, 3, 4.5, '', 'bad'):
        self.assertRaises(TypeError, util.to_iso8601_duration, bad)

    for input, expected in (
        ((0, 0), 'P0DT0S'),
        ((1, 2), 'P1DT2S'),
        ((3, 4.5), 'P3DT4S'),
    ):
        self.assertEqual(expected, util.to_iso8601_duration(datetime.timedelta(*input)))

  def test_maybe_iso8601_to_rfc3339(self):
    for input, expected in (
      (None, None),
      ('', ''),
      ('not iso8601!', 'not iso8601!'),
      ('2012-07-23T05:54:49+0000', '2012-07-23T05:54:49+00:00'),
      ('2012-07-23 05:54:49+0200', '2012-07-23T05:54:49+02:00'),
      ('2012-07-23 05:54:49-0800', '2012-07-23T05:54:49-08:00'),
      ('2012-07-23 05:54:49Z', '2012-07-23T05:54:49+00:00'),
      ('2012-07-23T05:54:49', '2012-07-23T05:54:49'),
      ('2012-07-23 05:54:49.321', '2012-07-23T05:54:49.321000'),
      # non-strings are returned unchanged
      (3, 3),
      ([], []),
      ({'x': 'y'}, {'x': 'y'}),
    ):
      self.assertEqual(expected, util.maybe_iso8601_to_rfc3339(input))

  def test_maybe_timestamp_to_rfc3339(self):
    for input, expected in (
      (None, None),
      ('', ''),
      ('not a timestamp!', 'not a timestamp!'),
      (1349588757, '2012-10-07T05:45:57+00:00'),
      ('1349588757', '2012-10-07T05:45:57+00:00'),
      (1349588757.123, '2012-10-07T05:45:57.123+00:00'),
      (1349588757.123456, '2012-10-07T05:45:57.123+00:00'),
    ):
      self.assertEqual(expected, util.maybe_timestamp_to_rfc3339(input))

  def test_maybe_timestamp_to_iso8601(self):
    for input, expected in (
      (None, None),
      ('', ''),
      ('not a timestamp!', 'not a timestamp!'),
      (1349588757, '2012-10-07T05:45:57Z'),
      ('1349588757', '2012-10-07T05:45:57Z'),
      (1349588757.123, '2012-10-07T05:45:57.123Z'),
      (1349588757.123456, '2012-10-07T05:45:57.123Z'),
    ):
      self.assertEqual(expected, util.maybe_timestamp_to_iso8601(input))

  def test_to_utc_timestamp(self):
    self.assertIsNone(util.to_utc_timestamp(None))
    self.assertEqual(0, util.to_utc_timestamp(datetime.datetime(1970, 1, 1)))
    self.assertEqual(1446103883.456789, util.to_utc_timestamp(
      datetime.datetime(2015, 10, 29, 7, 31, 23, 456789)))

    # timezone aware datetimes are converted to UTC first
    for tz, expected in ((datetime.timezone.utc, 1446103883.456789),
                         (datetime.timezone(datetime.timedelta(hours=5, minutes=30)),
                          1446084083.456789),
                         (datetime.timezone(datetime.timedelta(hours=-8)),
                          1446132683.456789)):
      self.assertEqual(expected, util.to_utc_timestamp(
        datetime.datetime(2015, 10, 29, 7, 31, 23, 456789, tzinfo=tz)))

  def test_as_utc(self):
    dt = datetime.datetime(2000, 1, 1)  # naive
    self.assertEqual(dt, util.as_utc(dt))

    tz = datetime.timezone(datetime.timedelta(minutes=-390))
    dt = datetime.datetime(2000, 1, 1, tzinfo=tz)  # aware

    got = util.as_utc(dt)
    self.assertEqual(datetime.datetime(2000, 1, 1, 6, 30), got)
    self.assertEqual(got, got)

  def test_ellipsize(self):
    self.assertEqual('', util.ellipsize(''))
    self.assertEqual('asdf', util.ellipsize('asdf'))
    self.assertEqual('asdf qwert', util.ellipsize('asdf qwert'))
    self.assertEqual('asdf...', util.ellipsize('asdf qwert', words=1))
    self.assertEqual('asdf q...', util.ellipsize('asdf qwert', chars=9))
    self.assertEqual('asdf...', util.ellipsize('asdf qwert', words=1, chars=9))
    self.assertEqual('asdf q...', util.ellipsize('asdf qwert', words=2, chars=9))

  def test_humanize_number(self):
    for num, noun, expected in (
      (0, 'foo', '0 foos'),
      (1, 'foo', '1 foo'),
      (2, 'foo', '2 foos'),
      (42, 'bar', '42 bars'),
      (999, 'baz', '999 bazs'),
      (1000, 'foo', '1K foos'),
      (12000, 'foo', '12K foos'),
      (1_000_000, 'foo', '1M foos'),
      (1_200_000, 'foo', '1.2M foos'),
      (3_000_000_000, 'foo', '3B foos'),
      (3_040_000_000, 'foo', '3.04B foos'),
    ):
      with self.subTest(num=num, noun=noun):
        self.assertEqual(expected, util.humanize_number(num, noun))

  def test_add_query_param(self):
    for expected, url, params in (
      ('http://a.com?x=', 'http://a.com', [('x', '')]),
      ('http://a.com?x=y', 'http://a.com', [('x', 'y')]),
      ('http://a.com?x=y&u=v', 'http://a.com', [('x', 'y'), ('u', 'v')]),
      ('http://a.com?x=y&u=v', 'http://a.com?x=y', [('u', 'v')]),
      ('http://a.com?x=y&u=v', 'http://a.com?x=y', [('u', 'v')]),
      ('http://a.com?x=y&x=z', 'http://a.com', [('x', 'y'), ('x', 'z')]),
      ('http://a.com?x=y&x=z&x=w', 'http://a.com?x=y&x=z', [('x', 'w')]),
      ('http://a.com?x=y', 'http://a.com', {'x': 'y'}),
      # note encoding declaration at top of file
      ('http://a.com?x=R+%C3%87', 'http://a.com', {'x': 'R Ç'}),
      ('http://a.com?x=R+%C3%87&x=R+%C3%87', 'http://a.com?x=R+%C3%87', {'x': 'R Ç'}),
    ):
      self.assertEqual(expected, util.add_query_params(url, params))

    for expected, req, params in (
      (urllib.request.Request('http://a.com?x=y'), urllib.request.Request('http://a.com'),
       [('x', 'y')]),
      (urllib.request.Request('http://a.com?x=y&u=v'), urllib.request.Request('http://a.com?x=y'),
       [('u', 'v')]),
      (urllib.request.Request('http://a.com?x=y', data='my data', headers={'X': 'Y'}),
       urllib.request.Request('http://a.com', data='my data', headers={'X': 'Y'}),
       [('x', 'y')]),
    ):
      actual = util.add_query_params(req, params)
      self.assertIsInstance(actual, urllib.request.Request)
      self.assertEqual(expected.get_full_url(), actual.get_full_url())
      self.assertEqual(expected.data, actual.data)
      self.assertEqual(expected.headers, actual.headers)

    query_string = ''
    for _ in range(2):
      query_string = util.add_query_params(query_string, {'x': 'Ryan Çelik'})
      for key, val in urllib.parse.parse_qsl(query_string[1:]):
        self.assertEqual('x', key)
        self.assertEqual('Ryan Çelik', val)

  def test_remove_query_param(self):
    for input, expected, param, val in (
      ('http://a.com', 'http://a.com', 'x', None),
      ('http://a.com?x=', 'http://a.com', 'x', ''),
      ('http://a.com?x=', 'http://a.com?x=', 'u', None),
      ('http://a.com?x=y', 'http://a.com', 'x', 'y'),
      ('http://a.com?x=y&u=v', 'http://a.com?u=v', 'x', 'y'),
      ('http://a.com?x=y&u=v', 'http://a.com?x=y', 'u', 'v'),
      ('http://a.com?x=y&x=z', 'http://a.com', 'x', 'z'),
      ('http://a.com?x=y&x=z', 'http://a.com?x=y&x=z', 'u', None),
      ('http://a.com?x=R+%C3%87', 'http://a.com', 'x', 'R Ç'),
    ):
      self.assertEqual((expected, val), util.remove_query_param(input, param))

  @patch('webutil.util.PROD', True)
  def test_redact(self):
    self.assertIsNone(util.redact(None))
    self.assertEqual('', util.redact(''))
    self.assertEqual('<redacted>', util.redact('sekret'))
    self.assertEqual({
      'x': 'y',
      'Authorization': '<redacted>',
      'nested': {'accessJwt': '<redacted>', 'refreshJwt': '<redacted>', 'z': 1},
      'list': [{'password': '<redacted>'}, 'a'],
    }, util.redact({
      'x': 'y',
      'Authorization': 'Bearer sekret',
      'nested': {'accessJwt': 'sekret', 'refreshJwt': 'sekret', 'z': 1},
      'list': [{'password': 'sekret'}, 'a'],
    }))

    for headers in (Headers({'Authorization': 'sekret', 'X': 'y'}),
                    requests.structures.CaseInsensitiveDict(
                      {'Authorization': 'sekret', 'X': 'y'})):
      self.assertEqual({'Authorization': '<redacted>', 'X': 'y'},
                       util.redact(headers))

  def test_redact_not_prod(self):
    self.assertEqual('sekret', util.redact('sekret'))
    self.assertEqual({'password': 'sekret'}, util.redact({'password': 'sekret'}))

  def test_parse_http_equiv(self):
    for input, expected in (
      ('', ''),
      ('0;URL=', ''),
      ('http://a', ''),
      ('=http://a', ''),
      ('URL=http://a', 'http://a'),
      ('0;URL=http://a', 'http://a'),
      ('0;URL=\'http://a\'', 'http://a'),
      ('0;\'URL=http://a\'', 'http://a')
    ):
      self.assertEqual(expected, util.parse_http_equiv(input))

  def test_generate_secret(self):
    self.assertEqual(24, len(util.generate_secret()))

  def test_cache_dict(self):
    data = {1: 2, 3: 4}
    cd = util.CacheDict(data)
    self.assert_equals(data, cd)
    self.assert_equals({}, cd.get_multi([]))
    self.assert_equals({}, cd.get_multi({9}))
    self.assert_equals({1: 2}, cd.get_multi({1, 9}))
    self.assert_equals(data, cd.get_multi({1, 3}))

    # get_multi should handle a generator args ok
    self.assert_equals(data, cd.get_multi(iter([1, 3])))
    self.assert_equals(data, cd.get_multi(list(range(4))))

  def test_is_int(self):
    for arg in 0, 1, -1, '0', '11', 1.0, 12345:
      self.assertTrue(util.is_int(arg), repr(arg))
    for arg in 0.1, 3.14, '3.0', '3xyz', None, self:
      self.assertFalse(util.is_int(arg), repr(arg))

  def test_is_float(self):
    for arg in 0, 1, -1, '0', '11', 1.0, 12345, 0.1, 3.14, '3.0':
      self.assertTrue(util.is_float(arg), repr(arg))
    for arg in '3xyz', None, self:
      self.assertFalse(util.is_float(arg), repr(arg))

  def test_is_base64(self):
    for arg in '', 'asdf', '1', '1===', '_-aglzfmJyaWQtZ3lyDgsSB1R3aXR0ZXIiAXQM':
      self.assertTrue(util.is_base64(arg), repr(arg))
    for arg in 0, 12.2, ')(,.",\'",[---', None, self:
      self.assertFalse(util.is_base64(arg), repr(arg))

  def test_interpret_http_exception(self):
    ihc = util.interpret_http_exception

    self.assertEqual(('402', '402 Payment Required\n\nmy body'), ihc(
        exc.HTTPPaymentRequired(body_template='my body')))

    self.assertEqual(('502', '<p>my body</p>'), ihc(BadGateway('my body')))

    # rate limiting
    ex = HTTPError('url', 429, 'msg', {}, io.StringIO('my body'))
    self.assertFalse(util.is_connection_failure(ex))
    self.assertEqual(('429', 'my body'), ihc(ex))
    # check that it works multiple times even though read() doesn't.
    self.assertEqual(('429', 'my body'), ihc(ex))

    self.assertEqual((None, 'foo bar'), ihc(URLError('foo bar')))

    self.assertEqual(('429', 'my body'), ihc(
        requests.HTTPError(response=util.Struct(status_code='429', text='my body'))))

    # facebook page rate limiting
    def json_str(obj):
      return io.StringIO(str(json_dumps(obj)))

    body = {'error': {
      'type': 'OAuthException',
      'code': 32,
      'message': '(#32) Page request limited reached',
    }}
    code, _ = ihc(HTTPError('url', 400, '', {}, json_str(body)))
    self.assertEqual('429', code)

    # fake gdata.client.RequestError since gdata isn't a dependency
    class RequestError(util.Struct):
      pass

    ex = RequestError(status=429, body='my body')
    self.assertEqual(('429', 'my body'), ihc(ex))

    ex = RequestError(status=429, body=b'my body')
    self.assertEqual(('429', 'my body'), ihc(ex))

    ex = googleapiclient.errors.HttpError(httplib2.Response(
      {'status': 429, 'reason': 'unused'}), b'my body')
    self.assertEqual(('429', 'my body'), ihc(ex))

    ex = tumblpy.TumblpyError('my body', error_code=429)
    self.assertEqual(('429', 'my body'), ihc(ex))

    ex = tweepy.HTTPException(testutil.requests_response('my body'))
    self.assertEqual(('400', 'my body'), ihc(ex))

    ex = tweepy.TooManyRequests(testutil.requests_response('my body'))
    self.assertEqual(('429', 'my body'), ihc(ex))

    ex = prawcore.exceptions.OAuthException(None, 'invalid_grant', None)
    self.assertEqual(('401', 'invalid_grant error processing request'), ihc(ex))

    ex = prawcore.exceptions.Forbidden(util.Struct(status_code='403', text='foo'))
    self.assertEqual(('403', 'foo'), ihc(ex))

    self.assertEqual(('400', '(token_expired) foo'), ihc(TokenExpiredError('foo')))

    ex = requests_oauth2client.InvalidGrant(
      testutil.requests_response({'error': 'invalid_grant'}, status=400),
      client=None, error='invalid_grant', description='Session expired')
    self.assertEqual(('401', '{\n  "error": "invalid_grant"\n}'), ihc(ex))

    ex = requests_oauth2client.ServerError(
      testutil.requests_response('foo', status=503),
      client=None, error='server_error')
    self.assertEqual(('503', 'foo'), ihc(ex))

    # Flickr
    #
    # generated by oauth_dropins.flickr_auth.raise_for_failure()
    msg = 'message=Sorry, the Flickr API service is not currently available., flickr code=0'
    self.assertEqual(('504', msg), ihc(HTTPError('url', '400', msg, {}, io.StringIO())))

    self.assertEqual(('400', ''), ihc(InvalidIPAddress('192.168.1.1')))

    # https://console.cloud.google.com/errors/13299057966731352169?project=brid-gy
    self.assertEqual(('504', 'Unknown'),
                     ihc(HTTPError('url', '418', 'Unknown', {}, io.StringIO())))

    # auth failures as HTTPErrors that should become 401s
    for body in (
      # instagram, expired or revoked
      {'meta': {
        'error_type': 'OAuthAccessTokenException',
        'code': 400,
        'error_message': 'The access_token provided is invalid.'
      }},
      # facebook, https://github.com/snarfed/bridgy/issues/59#issuecomment-34549314
      {'error': {
        'type': 'OAuthException',
        'code': 100,
        'message': 'This authorization code has expired.'
      }},
      # facebook, https://github.com/snarfed/bridgy/issues/436
      {'error': {
        'message': 'Error validating access token: Sessions for the user X are not allowed because the user is not a confirmed user.',
        'type': 'OAuthException',
        'code': 190,
        'error_subcode': 464,
      }},
      # facebook, https://github.com/snarfed/bridgy/issues/437
      {'error': {
        'message': 'Permissions error',
        'type': 'FacebookApiException',
        'code': 200,
      }},
      # facebook, revoked
      {'error': {
        'code': 190,
        'error_subcode': 458,
      }},
      # facebook, expired
      {'error': {
        'code': 102,
        'error_subcode': 463,
      }},
      # facebook, changed password
      {'error': {
        'code': 102,
        'error_subcode': 460,
      }},
      # facebook, user removed from page admins
      # https://github.com/snarfed/bridgy/issues/596
      {'error': {
        'code': 190,
        'type': 'OAuthException',
        'message': 'The user must be an administrator of the page in order to impersonate it.',
      }},
      # facebook, deleted page
      {'error': {
        'message': 'This Page access token belongs to a Page that has been deleted.',
        'type': 'OAuthException',
        'code': 190,
      }},
      # facebook, account is flagged for possibly being hacked
      # http://stackoverflow.com/questions/36401621/facebook-oauthexception-code-190-subcode-490-user-is-enrolled-in-a-blocking-l
      {'error': {
        'code': 190,
        'error_subcode': 490,
        'type': 'OAuthException',
        'message': 'Error validating access token: The user is enrolled in a blocking, logged-in checkpoint',
      }},
      # facebook, account is soft-disabled and needs to log in to re-enable
      {'error': {
        'code': 190,
        'error_subcode': 459,
        'type': 'OAuthException',
        'message': 'Error validating access token: You cannot access the app till you log in to www.facebook.com and follow the instructions given.',
      }},
      # twitter
      # https://dev.twitter.com/overview/api/response-codes
      {'errors': [{
        'code': 326,
        'message': 'To protect our users from spam and other malicious activity, this account is temporarily locked. ...',
      }]},
    ):
      for code in 400, 500:
        got_code, got_body = ihc(HTTPError(
          'url', code, 'BAD REQUEST', {}, json_str(body)))
        self.assertEqual('401', got_code, (got_code, body))
        self.assert_equals(body, json_loads(got_body), body)

    # HTTPErrors that *shouldn't* become 401s
    for body in (
      # is_transient should override messages that imply auth failure
      {'error': {
        'message': 'The token provided is invalid.',
        'type': 'OAuthException',
        'is_transient': True,
      }},
      # facebook deprecated API, https://github.com/snarfed/bridgy/issues/480
      {'error': {
        'message': '(#12) notes API is deprecated for versions v2.0 and higher',
        'code': 12,
        'type': 'OAuthException',
      }},
      # facebook too many IDs
      {'error': {
        'message': '(#100) Too many IDs. Maximum: 50. Provided: 54.',
        'code': 100,
        'type': 'OAuthException',
      }},
      # Discourse ActivityPub
      {'errors': ['Bad request']},
    ):
      for code, expected in (400, 400), (500, 502):
        got_code, got_body = ihc(HTTPError(
          'url', code, 'BAD REQUEST', {}, json_str(body)))
        self.assertEqual(str(expected), got_code, (code, got_code, body))
        self.assert_equals(body, json_loads(got_body), body)

    # facebook temporarily unavailable with is_transient
    # https://github.com/snarfed/bridgy/issues/450
    fb_transient = {'error': {
      'message': '(#2) Service temporarily unavailable',
      # also seen:
      # 'message': 'An unexpected error has occurred. Please retry your request later.',
      'code': 2,
      'type': 'OAuthException',
      'is_transient': True,
    }}
    for code in (400, 500):
      body = json_str(fb_transient)
      self.assertEqual(
        ('503', body.getvalue()),
        ihc(HTTPError('url', code, 'BAD REQUEST', {}, body)))

    # pleroma JSON string error message
    # https://console.cloud.google.com/errors/CP3p1f2g_MeF5AE
    code, body = ihc(HTTPError('url', 500, '', {}, json_str('Something went wrong')))
    self.assertEqual('502', code)
    self.assertEqual('"Something went wrong"', body)

    # Unstodon (Mastodon fork, https://git.sleeping.town/sleeping-town/unstodon )
    # evidently includes just the HTTP status code in response bodies, eg '404'
    # make sure we don't assume it's a dict
    resp = testutil.requests_response('404', status=404)
    self.assertEqual(('404', '404'), ihc(requests.HTTPError(response=resp)))

    # make sure we handle non-facebook JSON bodies ok
    wordpress_rest_error = json_str({
      'error': 'unauthorized',
      'message': 'Comments on this post are closed',
    })
    self.assertEqual(
      ('402', wordpress_rest_error.getvalue()),
      ihc(HTTPError('url', 402, 'BAD REQUEST', {}, wordpress_rest_error)))

    # HTTPError.reason can be an exception as well as a string
    err = socket.error(-1, 'foo bar')
    self.assertEqual(
      ('504', '[Errno -1] foo bar'),
      ihc(HTTPError('url', None, err, {}, None)))

    # websockets exceptions
    resp = http11.Response
    resp.status_code = 345
    resp.body = b'foo bar'
    self.assertEqual(('345', 'foo bar'), ihc(InvalidStatus(resp)))
    self.assertEqual(('345', ''), ihc(InvalidStatusCode(345, None)))
    self.assertEqual(('502', 'no close frame received or sent'),
                     ihc(ConnectionClosedError(None, None)))

    # upstream connection failures are converted to 504
    self.assertEqual(('504', 'foo bar'), ihc(socket.timeout('foo bar')))

    self.assertEqual(('504', 'foo bar'),
                     ihc(prawcore.exceptions.ResponseException(
                       testutil.requests_response('foo bar', status=504))))

  @patch.object(util, 'websockets', None)
  @patch.dict(util.__dict__)
  def test_interpret_http_exception_connection_failure_without_websockets(self):
    del util.InvalidStatus, util.InvalidStatusCode
    self.assertEqual(('504', 'foo bar'),
                     util.interpret_http_exception(socket.timeout('foo bar')))

  def test_ignore_http_4xx_error(self):
    x = 0
    with util.ignore_http_4xx_error():
      x = 1
      raise exc.HTTPNotFound()
      x = 2

    self.assertEqual(1, x)

    for exc_cls in AssertionError, exc.HTTPInternalServerError:
      with self.assertRaises(exc_cls):
        with util.ignore_http_4xx_error():
          raise exc_cls()

  def test_is_connection_failure(self):
    for e in (
        socket.timeout(),
        requests.ConnectionError(),
        requests.TooManyRedirects(),
        http.client.NotConnected(),
        URLError(socket.gaierror('foo bar')),
        urllib3.exceptions.TimeoutError(),
        Exception('Connection closed unexpectedly by server at URL: ...'),
        ssl.SSLError(),
        prawcore.exceptions.RequestException(None, None, None),
        InvalidHandshake(),
        ProtocolError(),
    ):
      self.assertTrue(util.is_connection_failure(e), repr(e))

    for e in (None, 3, 'asdf', IOError(), http.client.HTTPException('unknown'),
              URLError('asdf'), HTTPError('url', 403, 'msg', {}, None),
              ):
      self.assertFalse(util.is_connection_failure(e), repr(e))

  def test_is_temporary_failure(self):
    def bad_gateway(resp):
      err = BadGateway('nope')
      err.requests_response = resp
      return err

    for expected, err in (
        (True, requests.ConnectionError('nope')),
        (True, requests.Timeout('nope')),
        (True, bad_gateway(None)),
        (False, requests.TooManyRedirects(response=requests_response(status=302))),
        (False, requests.exceptions.InvalidURL('nope')),
        (False, BadRequest('nope')),
        (False, ValueError('nope')),
    ):
      with self.subTest(err=err):
        self.assertEqual(expected, util.is_temporary_failure(err))

    for expected, status in (
        (True, 429),
        (True, 500),
        (True, 503),
        (False, 200),
        (False, 404),
        (False, 410),
    ):
      resp = requests_response(status=status)
      for err in requests.HTTPError(response=resp), bad_gateway(resp):
        with self.subTest(err=err, status=status):
          self.assertEqual(expected, util.is_temporary_failure(err))

  def test_file_limiter(self):
    buf = io.StringIO('abcdefghijk')

    lim = util.FileLimiter(buf, 1)
    self.assertEqual('a', lim.read())
    self.assertEqual(b'', lim.read())
    self.assertFalse(lim.ateof)

    lim = util.FileLimiter(buf, 1)
    self.assertEqual('b', lim.read(2))
    self.assertEqual(b'', lim.read(2))

    lim = util.FileLimiter(buf, 1)
    self.assertEqual('c', lim.read(1))
    self.assertEqual(b'', lim.read(1))

    lim = util.FileLimiter(buf, 5)
    self.assertEqual('d', lim.read(1))
    self.assertEqual('efgh', lim.read(6))
    self.assertEqual(b'', lim.read(6))
    self.assertFalse(lim.ateof)

    lim = util.FileLimiter(buf, 5)
    self.assertEqual('ij', lim.read(2))
    self.assertEqual('k', lim.read())
    self.assertEqual('', lim.read())
    self.assertTrue(lim.ateof)

  def test_base_url(self):
    for expected, url in (
        ('http://site/', 'http://site/'),
        ('http://site/path/', 'http://site/path/'),
        ('http://site/path/', 'http://site/path/leaf'),
        ('http://site/path/', 'http://site/path/leaf?query#frag'),
      ):
      self.assertEqual(expected, util.base_url(url))

  def test_is_web(self):
    for good in 'http://foo', 'https://bar/baz?biff=boff':
      self.assertTrue(util.is_web(good), good)

    for bad in (None, 3, '', ['http://foo'], 'foo', 'foo.com/bar',
                'tag:foo.com:bar', 'acct:x@y.z', 'http:/x', 'http://',
                'https:///foo', 'http://?x', 'http://[', 'wss://'):
      self.assertFalse(util.is_web(bad), bad)

    self.assertFalse(util.is_web('wss://foo.com/'))
    self.assertTrue(util.is_web('wss://foo.com/', websocket=True))

  def test_is_url(self):
    for good in 'http://foo', 'ftp://a@b:c', 'http://localhost:123':
      self.assertTrue(util.is_url(good), good)

    for bad in (None, 3, '', ['http://foo'], 'foo', 'foo.com/bar',
                'http://foo bar', ' http://foo'):
      self.assertFalse(util.is_url(bad), bad)

  def test_overlaps(self):
    for val, ranges in (
        ((0, 5), [(3, 7)]),
        ((0, 5), [(4, 7)]),
        ((3, 7), [(0, 5)]),
        ((0, 10), [(3, 7)]),
        ((3, 7), [(0, 10)]),
        ((0, 5), [(10, 15), (3, 7)]),
        ((0, 5), [(10, 15), (20, 25), (4, 7)]),
    ):
      with self.subTest(val=val, ranges=ranges):
        self.assertTrue(util.overlaps(range(*val), [range(*r) for r in ranges]))

    for val, ranges in (
        ((0, 5), []),
        ((0, 5), [(5, 10)]),
        ((5, 10), [(0, 5)]),
        ((0, 5), [(10, 15)]),
        ((0, 5), [(10, 15), (20, 25)]),
        ((0, 5), [(6, 10), (11, 15)]),
    ):
      with self.subTest(val=val, ranges=ranges):
        self.assertFalse(util.overlaps(range(*val), [range(*r) for r in ranges]))

  @patch.object(util.session, 'head',
               return_value=requests_response('', redirected_url='http://final/url'))
  def test_follow_redirects(self, mock_head):
    self.assert_equals(
      'http://final/url',
      util.follow_redirects('http://will/redirect').url)

    # another call without cache should refetch
    self.assert_equals(
      'http://final/url',
      util.follow_redirects.__wrapped__('http://will/redirect').url)

    # another call with cache shouldn't refetch
    self.assert_equals(
      'http://final/url',
      util.follow_redirects('http://will/redirect').url)

    self.assertEqual(2, mock_head.call_count)

  @patch.object(util.session, 'head', side_effect=[
    requests_response('', url='http://will/redirect',
                      headers={'refresh': '0; url=http://refresh'}),
    requests_response('', redirected_url='http://final'),
  ])
  def test_follow_redirects_with_refresh_header(self, _):
    self.assert_equals('http://final',
                       util.follow_redirects('http://will/redirect',
                                             headers={'x': 'y'}).url)

  @patch.object(util.session, 'head',
               return_value=requests_response('', redirected_url='http://final'))
  def test_follow_redirects_defaults_scheme_to_http(self, _):
    self.assert_equals('http://final', util.follow_redirects('foo/bar').url)

  @testutil.head_returns_200
  def test_url_canonicalizer(self):
    def check(expected, input, **kwargs):
      self.assertEqual(expected, util.UrlCanonicalizer(**kwargs)(input))

    check('https://fa.ke/post', 'http://www.fa.ke/post')
    check('http://fa.ke/123', 'https://fa.ke/123', scheme='http')
    check('https://fa.ke/123', 'http://fa.ke/123', domain='fa.ke')
    check(None, 'http://fa.ke/123', domain='a.bc')

    check('https://www.fa.ke/123', 'https://fa.ke/123', subdomain='www')
    check('https://foo.fa.ke/123', 'https://www.fa.ke/123', subdomain='foo')
    check('https://foo.fa.ke/123', 'https://foo.fa.ke/123', subdomain='bar')

    check('https://fa.ke/123?x=y', 'http://fa.ke/123?x=y', query=True)
    check('https://fa.ke/123', 'http://fa.ke/123?x=y#abc', query=False)

    check('https://fa.ke/123#abc', 'http://fa.ke/123#abc', fragment=True)
    check('https://fa.ke/123', 'http://fa.ke/123#abc', fragment=False)

    check('https://fa.ke/123/', 'http://fa.ke/123', trailing_slash=True)
    check('https://fa.ke/123', 'http://fa.ke/123/', trailing_slash=False)

    check('https://fa.ke/123/?x=y#abc', 'http://fa.ke/123?x=y#abc',
          query=True, fragment=True, trailing_slash=True)
    check('https://fa.ke/123', 'http://fa.ke/123/?x=y#abc',
          query=False, fragment=False, trailing_slash=False)

    # approve/reject/no-domain don't make HEAD requests
    check('http://fa.ke/good', 'http://fa.ke/good', approve='.*/good')
    check(None, 'http://fa.ke/bad', reject='.*/bad')
    check(None, 'mailto:xyz@fa.ke')

  def test_url_canonicalizer_redirects(self):
    with patch.object(
        util.session, 'head',
        return_value=requests_response('', redirected_url='https://x.yz/post')):
      self.assertEqual('https://x.yz/post',
                       util.UrlCanonicalizer()('http://a.b/post'))

    with patch.object(
        util.session, 'head',
        return_value=requests_response('', redirected_url='https://x.yz/post')):
      self.assertEqual(
        'https://x.yz/post',
        util.UrlCanonicalizer(headers={'Foo': 'bar'})('http://c.d/post'))

    with patch.object(
        util.session, 'head',
        return_value=requests_response('', url='https://e.f/post', status=404)):
      self.assertEqual(None, util.UrlCanonicalizer()('http://e.f/post'))

  def test_load_file_lines(self):
    for expected, contents in (
      ((), ''),
      ((), '\n\n'),
      ((), '   \n# asdf\n	\n# qwert\n'),
      (('asdf', 'qwert'), '# header\nasdf\n\nqwert\n\nqwert\n  # comment\n  asdf  '),
      (('zzang.kr', '›.ws'), 'zzang.kr\n›.ws'),
      (('ab', 'cd'), 'ab # xy\ncd	#z'),
    ):
      self.assert_equals(set(expected),
                         util.load_file_lines(io.StringIO(contents)))

  @patch('os.path.exists', return_value=True)
  @patch('builtins.open', return_value=io.StringIO('  \na\n# asdf\nb\n'))
  def test_load_file_lines_string_filename(self, mock_open, _):
    self.assert_equals(set(('a', 'b')), util.load_file_lines('file.name'))
    mock_open.assert_called_once_with('file.name')

  def test_load_file_lines_string_filename_doesnt_exist(self):
    self.assert_equals(set(), util.load_file_lines('file.name'))

  def test_wide_unicode(self):
    empty = util.WideUnicode('')
    self.assert_equals(0, len(empty))
    self.assert_equals('', empty[2:3])
    with self.assertRaises(IndexError):
      empty[0]

    ascii = util.WideUnicode('asdf')
    self.assert_equals(4, len(ascii))
    self.assert_equals('s', ascii[1])
    self.assert_equals('sd', ascii[1:-1])
    self.assert_equals('', ascii[0:0])
    self.assert_equals('', ascii[8:9])
    with self.assertRaises(IndexError):
      ascii[5]

    low = util.WideUnicode('xÇy')
    self.assert_equals(3, len(low))
    self.assert_equals('xÇ', low[:2])
    self.assert_equals('y', low[2])
    self.assert_equals('', low[8:])
    with self.assertRaises(IndexError):
      low[3]

    high = util.WideUnicode('💯💯💯')
    self.assert_equals(3, len(high))
    self.assert_equals('💯', high[2])
    self.assert_equals('💯', high[2:3])
    self.assert_equals('', high[8:])
    self.assert_equals(high, high[:9])
    with self.assertRaises(IndexError):
      high[3]

  def test_encode_decode_oauth_state(self):
    for bad in None, 1, [], (), 'x':
      with self.assertRaises(TypeError):
        util.encode_oauth_state(bad)

    for bad in 1, [], (), {}:
      with self.assertRaises(TypeError):
        util.decode_oauth_state(bad)

    self.assertEqual({}, util.decode_oauth_state(None))

    for obj, str in (
        ({}, '{}'),
        ({'foo': 'bar', 'baz': None}, '{"foo":"bar"}'),
        ({'b': 1, 'a': 2}, '{"a":2,"b":1}'),
    ):
      self.assert_equals(str, urllib.parse.unquote(util.encode_oauth_state(obj)))
      self.assert_equals(obj, util.decode_oauth_state(str))
      self.assert_equals(obj, util.decode_oauth_state(util.encode_oauth_state(obj)))
      self.assert_equals(str, urllib.parse.unquote(util.encode_oauth_state(util.decode_oauth_state(str))))

  def test_sniff_json_or_form_encoded(self):
    for expected, input in (
      ({'a': 1, 'b': 2}, '{"a":1,"b":2}'),
      ({'a': '1', 'b': '2'}, 'a=1&b=2'),
      ({'a': '1', 'b': '2'}, '&a=1&b=2&'),
      ({'a': 'x'}, 'a=x'),
      (['a', 'b'], '["a", "b"]'),
      (['a', {'b': 3}], '["a", {"b": 3}]'),
      ({}, '{}'),
      ({}, ''),
      (False, 'false'),
      (None, '{xyz'),
      (None, 'xyz'),
    ):
      self.assert_equals(expected, util.sniff_json_or_form_encoded(input), input)

  @patch.object(util.session, 'get',
               return_value=requests_response(
                 '<html><body class="h-entry"><p class="e-content">asdf</p></body></html>',
                 url='http://xyz'))
  def test_fetch_mf2(self, _):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'properties': {
          'content': [{'value': 'asdf', 'html': 'asdf'}],
        },
      }],
      'url': 'http://xyz',
    }, util.fetch_mf2('http://xyz'), ignore=['debug', 'rels', 'rel-urls'])

  @patch.object(util.session, 'get',
               return_value=requests_response("""\
<html>
<body>
<div id="a" class="h-entry"><p class="e-content">asdf</p></div>
<div id="b" class="h-entry"><p class="e-content">qwer</p></div>
</body>
</html>""", url='http://xyz'))
  def test_fetch_mf2_fragment(self, _):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'id': 'b',
        'properties': {
          'content': [{'value': 'qwer', 'html': 'qwer'}],
        },
      }],
      'url': 'http://xyz#b',
    }, util.fetch_mf2('http://xyz#b'), ignore=['debug', 'rels', 'rel-urls'])

  @patch.object(util.session, 'get',
               return_value=requests_response(
                 '<html><body class="h-entry"><p class="e-content">asdf</p></body></html>'))
  def test_fetch_mf2_require_backlink_missing(self, _):
    with self.assertRaises(ValueError):
      util.fetch_mf2('http://xyz', require_backlink='http://back')
    with self.assertRaises(ValueError):
      util.fetch_mf2('http://xyz', require_backlink=['http://back', 'http://link'])

  @patch.object(util.session, 'get',
               return_value=requests_response(
                 '<html><body class="h-entry"><p class="e-content"><a href="http://back"></a></p></body></html>'))
  def test_fetch_mf2_require_backlink_found(self, _):
    self.assertIsNotNone(util.fetch_mf2('http://xyz', require_backlink='http://back'))
    self.assertIsNotNone(util.fetch_mf2(
      'http://xyz', require_backlink=['http://link', 'http://back']))

  @patch.object(util.session, 'get',
               return_value=requests_response(
                 '<html><head><title>A ☕ post</title></head></html>',
                 url='http://xyz/post'))
  def test_fetch_mf2_metaformats(self, _):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'properties': {
          'url': ['http://xyz/post'],
          'name': ['A ☕ post'],
        },
      }],
      'url': 'http://xyz/post',
    }, util.fetch_mf2('http://xyz/post', metaformats=True),
       ignore=['debug', 'rels', 'rel-urls'])

  @patch.object(util.session, 'get',
               return_value=requests_response(
                 '<html><head><title>Ms. ☕ Baz</title></head></html>',
                 url='http://xyz'))
  def test_fetch_mf2_metaformats_hcard(self, _):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'url': ['http://xyz'],
          'name': ['Ms. ☕ Baz'],
        },
      }],
      'url': 'http://xyz',
    }, util.fetch_mf2('http://xyz', metaformats=True),
       ignore=['debug', 'rels', 'rel-urls'])

  @patch.object(util.session, 'get', return_value=requests_response("""\
<html><head>
<link rel="micropub" href="/html-mp">
<link rel="alternate" type="application/rss+xml" title="Feed" href="/feed">
</head></html>""", url='http://xyz/', headers={
    'Link': ', '.join((
      '</mp>; rel="micropub foo"',
      '<http://xyz/a>; rel="alternate"; type="application/json"',
      '<http://xyz/feed>; rel="alternate bar"; type="other"',
      '<http://[bad>; rel="baz"',
      '<http://xyz/no-rel>',
    )),
  }))
  def test_fetch_mf2_link_headers(self, _):
    mf2 = util.fetch_mf2('http://xyz/')
    self.assertEqual({
      'micropub': ['http://xyz/mp', 'http://xyz/html-mp'],
      'foo': ['http://xyz/mp'],
      'alternate': ['http://xyz/a', 'http://xyz/feed'],
      'bar': ['http://xyz/feed'],
    }, mf2['rels'])
    # headers should come first
    self.assertEqual([
      ('http://xyz/mp', {'text': '', 'rels': ['micropub', 'foo']}),
      ('http://xyz/a', {
        'text': '',
        'rels': ['alternate'],
        'type': 'application/json',
      }),
      ('http://xyz/feed', {
        'text': '',
        'rels': ['alternate', 'bar'],
        'type': 'application/rss+xml',
        'title': 'Feed',
      }),
      ('http://xyz/html-mp', {'text': '', 'rels': ['micropub']}),
    ], list(mf2['rel-urls'].items()))

  @patch.object(util.session, 'get', return_value=requests_response(
    '<html></html>', url='http://final/dir/', headers={'Link': '<mp>; rel="micropub"'}))
  def test_fetch_mf2_link_header_relative_to_final_url(self, _):
    mf2 = util.fetch_mf2('http://xyz/')
    self.assertEqual({'micropub': ['http://final/dir/mp']}, mf2['rels'])

  @patch.object(util.session, 'get',
               return_value=requests_response('', headers={'Content-Type': 'not/html'}))
  def test_fetch_mf2_wrong_content_type(self, _):
    self.assertIsNone(util.fetch_mf2('http://xyz'))

  def test_parse_mf2_metaformats_nothing(self):
    self.assert_equals({
      'items': [],
    }, util.parse_mf2('<html><body>foo<body><html>', url='http://xyz/post',
                      metaformats=True),
      ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hcard_nothing(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'url': ['http://xyz'],
          'name': ['xyz'],
        },
      }],
    }, util.parse_mf2('<html><body>foo<body><html>', url='http://xyz',
                      metaformats=True),
      ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_entry_metaformats_mixed(self):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'properties': {
          'url': ['http://xyz/post'],
          'name': ['A ☕ post'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
<title>A ☕ post</title>
<meta property="article:author" content="/me" />
</head>
</html>
""", url='http://xyz/post', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hcard_mixed(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'url': ['http://xyz/me', 'http://xyz'],
          'name': ['Ms. ☕ Baz'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
<title>Ms. ☕ Baz</title>
<meta property="article:author" content="/me" />
</head>
</html>
""", url='http://xyz', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hcard_ogp(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'name': ['Titull foo'],
          'summary': ['Descrypshun bar'],
          'photo': ['http://example.com/baz.jpg'],
          'audio': ['http://example.com/biff.mp3'],
          'video': ['http://example.com/boff.mov'],
          'published': ['2023-01-02T03:04Z'],
          'updated': ['2023-01-02T05:06Z'],
          'url': ['http://tantek.com/me', 'http://xyz'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <title>Hello World</title>
  <base href="http://tantek.com/" />
  <meta property="og:type" content="article" />
  <meta property="og:title" content="Titull foo" />
  <meta property="og:description" content="Descrypshun bar" />
  <meta property="og:image" content="http://example.com/baz.jpg" />
  <meta property="og:audio" content="http://example.com/biff.mp3" />
  <meta property="og:video" content="http://example.com/boff.mov" />
  <meta property="article:author" content="/me" />
  <meta property="article:published_time" content="2023-01-02T03:04Z" />
  <meta property="article:modified_time" content="2023-01-02T05:06Z" />
</head>
</html>
""", url='http://xyz', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hcard_twitter(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'name': ['Titull foo'],
          'summary': ['Descrypshun bar'],
          'photo': ['http://tantek.com/baz.jpg'],
          'url': ['http://xyz'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <title>Hello World</title>
  <base href="http://tantek.com/" />
  <meta name="twitter:title" content="Titull foo" />
  <meta name="twitter:description" content="Descrypshun bar" />
  <meta name="twitter:image" content="/baz.jpg" />
</head>
</html>
""", url='http://xyz', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hcard_html_meta(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'name': ['Hello World'],
          'summary': ['Descrypshun bar'],
          'url': ['http://xyz'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <title>Hello World</title>
  <base href="http://tantek.com/" />
  <meta name="description" content="Descrypshun bar" />
</head>
</html>
""", url='http://xyz', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_link_rel_icon(self):
    parsed = util.parse_mf2("""\
<html>
<head>
  <link rel="icon" href="http://med" sizes="5x5" />
  <link rel="icon" href="http://unknown" />
  <link rel="icon" href="/small-big" sizes="2x2 10x10" />
</head>
</html>
""", url='http://xyz', metaformats=True)

    # should be ordered by size, large to small
    self.assert_equals(['http://xyz/small-big', 'http://med', 'http://unknown'],
                       parsed['items'][0]['properties']['photo'])

  def test_parse_mf2_metaformats_real_hcard_real_uphoto(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'name': ['Ms. ☕ Baz'],
          'photo': ['http://xyz/me.png'],
          'url': ['http://xyz/'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <title>other</title>
  <meta property="og:image" content="http://other/pic.jpg">
</head>
<body class="h-card">
  <p class="p-name">Ms. ☕ Baz</p>
  <img class="u-photo" src="/me.png" />
  <a class="u-url" href="/"></a>
</body>
</html>
""", url='http://xyz/', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_entry_photo_fallback(self):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'properties': {
          'name': ['A ☕ post'],
          'photo': ['http://pic'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <meta property="og:image" content="http://pic">
</head>
<body class="h-entry">
  <p class="p-name">A ☕ post</p>
</body>
</html>
""", url='http://xyz/post', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_entry_no_rel_icon(self):
    self.assert_equals({
      'items': []
    }, util.parse_mf2("""\
<html><head><link rel="icon" href="http://pic" /></head></html>
""", url='http://xyz/post', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hcard_photo_fallback(self):
    self.assert_equals({
      'items': [{
        'type': ['h-card'],
        'properties': {
          'name': ['Ms. ☕ Baz'],
          'photo': ['http://pic'],
          'url': ['http://xyz/'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <link rel="icon" href="http://pic" />
</head>
<body class="h-card">
  <p class="p-name">Ms. ☕ Baz</p>
  <a class="u-url" href="/"></a>
</body>
</html>
""", url='http://xyz/', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_hentry_inside_hfeed(self):
    self.assert_equals({
      'items': [{
        'type': ['h-feed'],
        'properties': {},
        'children': [{
          'type': ['h-entry'],
          'properties': {
            'name': ['foo'],
            'photo': ['http://pic'],
          },
        }],
      }],
    }, util.parse_mf2("""\
<html>
<head><meta property="og:image" content="http://pic" /></head>
<body>
<div class="h-feed"><div class="h-entry">foo</div></div>
</body>
</html>
""", url='http://xyz/post', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_metaformats_ignore_unknown_mf2_types(self):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'properties': {
          'name': ['Titull'],
          'summary': ['Descrypshun'],
          'photo': ['http://pic'],
          'url': ['http://xyz/post'],
        },
      }, {
        'type': ['h-full'],
        'properties': {
          'name': ['nope'],
        },
      }],
    }, util.parse_mf2("""\
<html>
<head>
  <meta property="og:title" content="Titull" />
  <meta property="og:description" content="Descrypshun" />
  <meta property="og:image" content="http://pic" />
</head>
<body>
  <div class="h-full">nope</div>
</body>
</html>
""", url='http://xyz/post', metaformats=True),
    ignore=['debug', 'rels', 'rel-urls'])

  def test_parse_mf2_id(self):
    self.assert_equals({
      'items': [{
        'type': ['h-entry'],
        'id': 'second',
        'properties': {
          'name': ['second'],
        },
      }],
    }, util.parse_mf2("""\
<html><body>
<div id="first" class="h-entry"><p class="p-name">first</p></div>
<div id="second" class="h-entry"><p class="p-name">second</p></div>
</body></html>
""", url='http://xyz/post', id='second'),
      ignore=['debug', 'rels', 'rel-urls'])

  @patch('mf2py.parse', side_effect=RecursionError('foo'))
  def test_parse_mf2_RecursionError(self, _):
    # https://github.com/microformats/mf2py/issues/78
    self.assert_equals({}, util.parse_mf2('unused',))

  def test_bool_env_var(self):
    for val in ('true', 'True', 'TRUE', 'yes', 'YES', 'ok', 'OK', '1',
                ' true ', '\tyes\n'):
      with self.subTest(val=val):
        with patch.dict('os.environ', {'MY_VAR': val}):
          self.assertTrue(util.bool_env_var('MY_VAR'))

    for val in ('false', 'no', '0', '', 'maybe'):
      with self.subTest(val=val):
        with patch.dict('os.environ', {'MY_VAR': val}):
          self.assertFalse(util.bool_env_var('MY_VAR'))

    self.assertFalse(util.bool_env_var('MY_VAR_UNSET'))

  def test_remove_invisible_chars(self):
    self.assertEqual('', util.remove_invisible_chars(''))
    self.assertEqual(' a\tb\nc ', util.remove_invisible_chars(' a\tb\nc '))
    self.assertEqual('@x.bsky.social', util.remove_invisible_chars(
      json_loads(r'"\u202a@x.bs\u202dky.social\u202c"')))

  @patch.object(util.session, 'get', return_value=requests_response(''))
  def test_session_no_cookie_jar(self, _):
    util.requests_get('https://example.com/')

    headers = Message()
    headers['Set-Cookie'] = 'foo=bar'
    raw = MagicMock()
    raw._original_response.msg = headers
    extract_cookies_to_jar(
      util.session.cookies,
      util.session.prepare_request(requests.Request('GET', 'https://example.com/')),
      raw)

    prepared = util.session.prepare_request(
      requests.Request('GET', 'https://example.com/page2'))
    self.assertNotIn('Cookie', prepared.headers)


class RequestsTest(testutil.TestCase):
  def setUp(self):
    super().setUp()
    util.set_user_agent(ORIG_USER_AGENT)

  @staticmethod
  def unbuffered_response(body, content_type):
    """An unread response, ie _content False, like the streamed ones we get in prod.

    requests_response buffers eagerly, so it can't reproduce this.
    """
    resp = requests.Response()
    resp.status_code = 200
    resp.headers['Content-Type'] = content_type
    resp.raw = io.BytesIO(body)
    resp.encoding = 'utf-8'
    return resp

  @patch.object(util.session, 'post', return_value=requests_response('abc'))
  def test_requests_post_with_redirects_no_redirect(self, _):
    resp = util.requests_post_with_redirects('http://xyz')
    self.assert_equals('abc', resp.text)

  @patch.object(util.session, 'post', side_effect=[
    requests_response('', status=302, headers={'Location': 'https://second'}),
    requests_response('', status=301, headers={'Location': 'https://third'}),
    requests_response('abc', url='https://third'),
  ])
  def test_requests_post_with_redirects_two_redirects(self, _):
    resp = util.requests_post_with_redirects('http://first')
    self.assert_equals('abc', resp.text)
    self.assert_equals('https://third', resp.url)

  @patch.object(util.session, 'post', return_value=requests_response('abc', status=400))
  def test_requests_post_with_redirects_error(self, _):
    with self.assertRaises(requests.HTTPError) as e:
      util.requests_post_with_redirects('http://first')

    self.assert_equals('abc', e.exception.response.text)
    self.assert_equals(400, e.exception.response.status_code)

  @patch.object(util.session, 'post', side_effect=[
    requests_response('', status=302, headers={'Location': 'https://bad'}),
    requests_response('abc', status=400),
  ])
  def test_requests_post_with_redirects_redirect_then_error(self, _):
    with self.assertRaises(requests.HTTPError) as e:
      util.requests_post_with_redirects('http://ok')

    self.assert_equals('abc', e.exception.response.text)
    self.assert_equals(400, e.exception.response.status_code)

  @patch.object(util.session, 'post',
               return_value=requests_response('abc', status=302,
                                             headers={'Location': 'http://xyz'}))
  def test_requests_post_with_redirects_too_many_redirects(self, _):
    with self.assertRaises(requests.TooManyRedirects) as e:
      util.requests_post_with_redirects('http://xyz')

    self.assert_equals('abc', e.exception.response.text)
    self.assert_equals(302, e.exception.response.status_code)
    self.assert_equals('http://xyz', e.exception.response.headers['Location'])

  def test_requests_get_too_big(self):
    too_big = util.MAX_HTTP_RESPONSE_SIZE + 1

    for content_type in 'text/html', 'application/json':
      with patch.object(util.session, 'get', return_value=requests_response(
          'abc', headers={'Content-Type': content_type, 'Content-Length': too_big})):
        self.assertEqual(422, util.requests_get('http://xyz').status_code, content_type)

    for content_type in '', 'image/jpeg':
      with patch.object(util.session, 'get', return_value=requests_response(
          'abc', headers={'Content-Type': content_type, 'Content-Length': too_big})):
        self.assertEqual(200, util.requests_get('http://xyz').status_code, content_type)

  @patch.object(util.session, 'get', side_effect=ValueError())
  def test_requests_get_unicode_url_ValueError(self, _):
    """https://console.cloud.google.com/errors/CPzNwYaL3tjb9gE"""
    self.assertRaises(BadRequest, util.requests_get, 'http://acct:abc⊙de/', gateway=True)

  @patch.object(util.session, 'get', side_effect=requests.ConnectionError())
  def test_requests_get_unicode_url_ConnectionError(self, _):
    """https://console.cloud.google.com/errors/CPzNwYaL3tjb9gE"""
    self.assertRaises(BadGateway, util.requests_get, 'http://acct:abc⊙de/', gateway=True)

  @patch.object(util.session, 'get',
                return_value=requests_response('nope', status=403))
  def test_requests_get_gateway_http_error_attaches_response(self, _):
    with self.assertRaises(BadGateway) as e:
      util.requests_get('http://xyz', gateway=True)

    self.assertEqual(403, e.exception.requests_response.status_code)
    self.assertEqual('nope', e.exception.requests_response.text)

  @patch.object(util.session, 'get', side_effect=requests.ConnectionError())
  def test_requests_get_gateway_connection_error_no_response(self, _):
    with self.assertRaises(BadGateway) as e:
      util.requests_get('http://xyz', gateway=True)

    self.assertIsNone(e.exception.requests_response)

  @patch.object(util.session, 'get', side_effect=[
    requests.exceptions.InvalidURL(),
    requests_response('ok', url='http://xn--abc-yr2a.de/'),
  ])
  def test_requests_get_invalid_emoji_domain_fallback_to_domain2idnaError(self, _):
    url = 'http://abc⊙.de/'
    resp = util.requests_get(url)
    self.assertEqual(200, resp.status_code)
    self.assertEqual(url, resp.url)

  @patch.object(util.session, 'get', side_effect=[
    requests.exceptions.InvalidURL(),
    requests_response('okayie', url='http://xn--abc-yr2a.de/foo?bar'),
  ])
  def test_requests_get_invalid_emoji_domain_Host_header(self, _):
    url = 'http://abc⊙.de/foo?bar'
    resp = util.requests_get(url)
    self.assertEqual(200, resp.status_code)
    self.assertEqual(url, resp.url)
    self.assertEqual('okayie', resp.text)

  @patch.object(util.session, 'get', side_effect=[
    requests.exceptions.InvalidURL(),
    requests.exceptions.InvalidURL(),
  ])
  def test_requests_get_invalid_domain_punycode_retry_fails_gateway(self, _):
    """https://console.cloud.google.com/errors/COLzgISI47vpMg"""
    self.assertRaises(BadRequest, util.requests_get, 'https://bsky…/',
                      gateway=True)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_hit(self, mock_get):
    with Flask(__name__).test_request_context('/'):
      for _ in range(2):
        self.assertEqual('first', util.requests_get('http://xyz', cache=True).text)

    self.assertEqual(1, mock_get.call_count)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_off_by_default(self, _):
    with Flask(__name__).test_request_context('/'):
      self.assertEqual('first', util.requests_get('http://xyz').text)
      self.assertEqual('second', util.requests_get('http://xyz').text)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_different_url(self, _):
    with Flask(__name__).test_request_context('/'):
      self.assertEqual('first', util.requests_get('http://xyz', cache=True).text)
      self.assertEqual('second', util.requests_get('http://abc', cache=True).text)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_different_accept(self, _):
    with Flask(__name__).test_request_context('/'):
      self.assertEqual('first', util.requests_get(
        'http://xyz', cache=True, headers={'Accept': 'text/html'}).text)
      self.assertEqual('second', util.requests_get(
        'http://xyz', cache=True, headers={'Accept': 'application/activity+json'}).text)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_not_shared_across_requests(self, _):
    """The cache is on the request, not flask.g, which is scoped to the app context.

    Tests often push one app context around multiple requests, so g would leak.
    """
    app = Flask(__name__)

    @app.route('/')
    def index():
      return util.requests_get('http://xyz', cache=True).text

    with app.app_context():
      client = app.test_client()
      self.assertEqual('first', client.get('/').text)
      self.assertEqual('second', client.get('/').text)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_no_request_context(self, _):
    self.assertEqual('first', util.requests_get('http://xyz', cache=True).text)
    self.assertEqual('second', util.requests_get('http://xyz', cache=True).text)

  @patch.object(util.session, 'get', side_effect=[
    requests_response('first'),
    requests_response('second'),
  ])
  def test_requests_get_cache_ignores_auth(self, mock_get):
    """Credentials aren't part of the key; callers pass a principal if it matters."""
    with Flask(__name__).test_request_context('/'):
      for auth in ('alice', 'alice'), ('bob', 'bob'):
        self.assertEqual('first', util.requests_get(
          'http://xyz', cache=True, auth=auth).text)

    self.assertEqual(1, mock_get.call_count)

  def test_requests_get_cache_buffers_unbuffered_response(self):
    with patch.object(util.session, 'get', side_effect=[
        self.unbuffered_response(b'first', 'text/html'),
        requests_response('second'),
    ]):
      with Flask(__name__).test_request_context('/'):
        for _ in range(2):
          self.assertEqual('first', util.requests_get('http://xyz', cache=True).text)

  def test_requests_get_cache_cacheable_content_types(self):
    for content_type in (
        'text/html; charset=utf-8',
        'text/plain',
        'application/json',
        'application/activity+json',
        'application/ld+json; profile="https://www.w3.org/ns/activitystreams"',
    ):
      with patch.object(util.session, 'get', side_effect=[
          self.unbuffered_response(b'first', content_type),
          requests_response('second'),
      ]):
        with Flask(__name__).test_request_context('/'):
          for _ in range(2):
            self.assertEqual('first', util.requests_get('http://xyz', cache=True).text,
                             content_type)

  def test_requests_get_cache_skips_explicit_stream(self):
    """Callers that stream on purpose, eg for blobs, shouldn't get buffered."""
    with patch.object(util.session, 'get', side_effect=[
        self.unbuffered_response(b'first', 'text/html'),
        requests_response('second'),
    ]):
      with Flask(__name__).test_request_context('/'):
        self.assertEqual('first', util.requests_get(
          'http://xyz', cache=True, stream=True).text)
        self.assertEqual('second', util.requests_get(
          'http://xyz', cache=True, stream=True).text)

  def test_requests_get_cache_explicit_stream_false(self):
    with patch.object(util.session, 'get', side_effect=[
        self.unbuffered_response(b'first', 'text/html'),
        requests_response('second'),
    ]):
      with Flask(__name__).test_request_context('/'):
        for _ in range(2):
          self.assertEqual('first', util.requests_get(
            'http://xyz', cache=True, stream=False).text)

  def test_requests_get_cache_skips_non_text_content_types(self):
    """Blobs etc are streamed on purpose; buffering them would defeat the
    MAX_HTTP_RESPONSE_SIZE short circuit."""
    for content_type in 'image/jpeg', 'video/mp4', '':
      with patch.object(util.session, 'get', side_effect=[
          self.unbuffered_response(b'first', content_type),
          requests_response('second'),
      ]):
        with Flask(__name__).test_request_context('/'):
          self.assertEqual(200, util.requests_get('http://xyz', cache=True).status_code,
                           content_type)
          self.assertEqual('second', util.requests_get('http://xyz', cache=True).text,
                           content_type)

  @patch.object(util.session, 'get', side_effect=[
    requests.ConnectionError('nope'),
    requests_response('second'),
  ])
  def test_requests_get_cache_exception(self, mock_get):
    with Flask(__name__).test_request_context('/'):
      for _ in range(2):
        with self.assertRaises(requests.ConnectionError):
          util.requests_get('http://xyz', cache=True)

    self.assertEqual(1, mock_get.call_count)

  @patch.object(util.session, 'get', side_effect=[
    requests.exceptions.InvalidURL(),
    requests_response('ok', url='http://xn--abc-yr2a.de/'),
    requests_response('ok', url='http://xn--abc-yr2a.de/'),
  ])
  def test_requests_get_cache_invalid_url_punycode_retry(self, mock_get):
    """A cached exception is re-raised inside the try, so the retry below still runs.

    The second call skips the doomed request and goes straight to the punycode retry.
    """
    with Flask(__name__).test_request_context('/'):
      for _ in range(2):
        self.assertEqual(200, util.requests_get('http://abc⊙.de/', cache=True).status_code)

    self.assertEqual(3, mock_get.call_count)

  @patch.object(util.session, 'get',
                return_value=requests_response('nope', status=404))
  def test_requests_get_cache_gateway_still_applies(self, mock_get):
    """gateway isn't part of the key, so it has to be re-applied on cache hits."""
    with Flask(__name__).test_request_context('/'):
      self.assertEqual(404, util.requests_get('http://xyz', cache=True).status_code)
      with self.assertRaises(BadGateway):
        util.requests_get('http://xyz', cache=True, gateway=True)

    self.assertEqual(1, mock_get.call_count)

  @patch.object(util.session, 'get', return_value=requests_response('abc'))
  def test_set_user_agent_requests(self, _):
    util.set_user_agent('Fooey')
    self.assertEqual(200, util.requests_get('http://xyz').status_code)

  def test_set_user_agent_session(self):
    req = requests.Request('GET', 'https://example.com/')
    self.assertEqual(ORIG_USER_AGENT,
                     util.session.prepare_request(req).headers['User-Agent'])

    util.set_user_agent('Fooey')
    self.assertEqual('Fooey',
                     util.session.prepare_request(req).headers['User-Agent'])
    self.assertEqual('Fooey',
                     util.make_session().prepare_request(req).headers['User-Agent'])

    req.headers['User-Agent'] = 'explicit'
    self.assertEqual('explicit',
                     util.session.prepare_request(req).headers['User-Agent'])

  @patch.object(util.urllib.request, 'urlopen',
               return_value=UrlopenResult(200, 'abc'))
  def test_set_user_agent_urlopen(self, _):
    util.set_user_agent('Fooey')
    self.assertEqual(200, util.urlopen('http://xyz').status_code)

  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  @patch('socket.getaddrinfo', return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('192.168.1.1', 80)),
  ])
  def test_urlopen_ssrf_blocked(self, _):
    # https://github.com/snarfed/webutil/issues/11
    with self.assertRaises(InvalidIPAddress):
      util.urlopen('http://example.com/')

  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  @patch('socket.getaddrinfo', return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('10.0.0.1', 443)),
  ])
  def test_check_ssrf_blocked(self, _):
    util.check_ssrf.cache_clear()
    with self.assertRaises(InvalidIPAddress):
      util.check_ssrf('private.example.com')

  @patch('urllib3.connectionpool.HTTPConnectionPool.urlopen')
  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  def test_check_ssrf_blocked_ip(self, _):
    with patch('webutil.util.session', util.make_session()):
      with self.assertRaises(InvalidIPAddress):
        util.requests_get('http://169.254.169.254/foo')

      with self.assertRaises(BadRequest):
        resp = util.requests_get('http://169.254.169.254/foo', gateway=True)

  @patch('socket.getaddrinfo', return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('93.184.216.34', 443)),
  ])
  def test_cached_get_ip_address(self, mock_getaddrinfo):
    util.ip_address_cache.clear()

    expected = (ipaddress.ip_address('93.184.216.34'), 443)
    self.assertEqual(expected, util.cached_get_ip_address('example.com', 443, False))
    # repeated call with the same args is served from the cache
    self.assertEqual(expected, util.cached_get_ip_address('example.com', 443, False))
    self.assertEqual(1, mock_getaddrinfo.call_count)

    # a different host re-resolves
    util.cached_get_ip_address('other.example.com', 443, False)
    self.assertEqual(2, mock_getaddrinfo.call_count)

  @patch('socket.getaddrinfo', return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('10.0.0.1', 443)),
  ])
  def test_cached_get_ip_address_doesnt_cache_failures(self, mock_getaddrinfo):
    util.ip_address_cache.clear()

    for _ in range(2):
      with self.assertRaises(InvalidIPAddress):
        util.cached_get_ip_address('private.example.com', 443, False)
    self.assertEqual(2, mock_getaddrinfo.call_count)

  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  @patch('urllib3.connectionpool.HTTPConnectionPool.urlopen')
  @patch('socket.getaddrinfo', return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('93.184.216.34', 443)),
  ])
  def test_requests_get_hardened_session_integration(self, mock_getaddrinfo,
                                                     mock_urlopen):
    """Full prod path: requests_fn => HTTPSession => IPFilterAdapter => DNS cache.

    Mocks below the adapter (socket DNS, urllib3's urlopen) so the adapter, its
    pool-key resolution, and the connection pool all run for real.
    """
    util.ip_address_cache.clear()
    mock_urlopen.side_effect = lambda *args, **kwargs: urllib3.HTTPResponse(
        body=io.BytesIO(b''), headers={}, status=200, reason='OK',
        preload_content=False, decode_content=False)

    session = util.make_session()

    # the prod adapter is mounted, with the bigger connection pool
    adapter = session.get_adapter('https://example.com/')
    self.assertIsInstance(adapter, IPFilterAdapter)
    self.assertEqual(500, adapter._pool_connections)
    self.assertEqual(20, adapter._pool_maxsize)

    for _ in range(2):
      resp = util.requests_get('https://example.com/', session=session)
      self.assertEqual(200, resp.status_code)

    self.assertEqual(2, mock_urlopen.call_count)
    # DNS was resolved once and cached, so both requests reused a single
    # connection pool keyed on the resolved IP, instead of a fresh pool (and
    # TLS handshake) each.
    self.assertEqual(1, mock_getaddrinfo.call_count)
    self.assertEqual(1, len(adapter.poolmanager.pools))

  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  @patch('urllib3.connectionpool.HTTPConnectionPool.urlopen')
  @patch('socket.getaddrinfo', return_value=[
      (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('93.184.216.34', 443)),
  ])
  def test_make_session_shared_ssl_context(self, _, mock_urlopen):
    util.ip_address_cache.clear()
    mock_urlopen.side_effect = lambda *args, **kwargs: urllib3.HTTPResponse(
        body=io.BytesIO(b''), headers={}, status=200, reason='OK',
        preload_content=False, decode_content=False)

    session = util.make_session()
    adapter = session.get_adapter('https://example.com/')

    util.requests_get('https://example.com/', session=session)
    # verify=False gets its own context, since urllib3 modifies it per connection
    util.requests_get('https://example.com/', session=session, verify=False)

    pools = adapter.poolmanager.pools
    conns = [pools[key]._new_conn() for key in pools.keys()]
    self.assertCountEqual([util.SSL_CONTEXT, None], [c.ssl_context for c in conns])
    self.assertEqual([None, None], [c.ca_certs for c in conns])

  @patch.object(util, 'user_agent', 'Fooey')
  @patch('websockets.sync.client.connect')
  def test_websocket_connect_user_agent(self, mock_connect):
    with util.websocket_connect('ws://relay.example.com/'):
      pass
    mock_connect.assert_called_once_with('ws://relay.example.com/',
                                         user_agent_header='Fooey')

    mock_connect.reset_mock()
    with util.websocket_connect('ws://relay.example.com/', user_agent_header='Bar'):
      pass
    mock_connect.assert_called_once_with('ws://relay.example.com/',
                                         user_agent_header='Bar')

  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  @patch('socket.create_connection')
  def test_websocket_connect_ssrf_blocked(self, mock_create_connection):
    sock = mock_create_connection.return_value
    sock.getpeername.return_value = ('10.0.0.1', 80)

    with self.assertRaises(InvalidIPAddress):
      with util.websocket_connect('ws://evil.example.com/'):
        pass

    sock.sendall.assert_not_called()
    sock.close.assert_called_once()

  @patch.multiple('webutil.util', DEBUG=False, TESTING=False, LOCAL_SERVER=False)
  @patch('socket.create_connection')
  @patch('websockets.sync.client.ClientConnection')
  def test_websocket_connect_ssrf_allowed(self, mock_connection,
                                          mock_create_connection):
    sock = mock_create_connection.return_value
    sock.getpeername.return_value = ('93.184.216.34', 80)

    with util.websocket_connect('ws://relay.example.com/') as ws:
      self.assertEqual(mock_connection.return_value.__enter__.return_value, ws)

    self.assertEqual(sock, mock_connection.call_args.args[0])


class GrpcLoggingInterceptorTest(testutil.TestCase):
  """Uses a real in-process gRPC server since webutil has no generated stubs."""

  def setUp(self):
    super().setUp()

    def echo_unary(request, context):
      return request

    def echo_stream(request, context):
      mid = len(request) // 2
      yield request[:mid]
      yield request[mid:]

    str_serializer = lambda s: s.encode()
    str_deserializer = lambda b: b.decode()

    handlers = {
      'EchoUnary': grpc.unary_unary_rpc_method_handler(
        echo_unary, request_deserializer=str_deserializer,
        response_serializer=str_serializer),
      'EchoStream': grpc.unary_stream_rpc_method_handler(
        echo_stream, request_deserializer=str_deserializer,
        response_serializer=str_serializer),
    }

    self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=1))
    self.server.add_generic_rpc_handlers(
      (grpc.method_handlers_generic_handler('test.Echo', handlers),))
    port = self.server.add_insecure_port('localhost:0')
    self.server.start()
    self.target = f'localhost:{port}'

    self.channel = grpc.intercept_channel(
      grpc.insecure_channel(self.target), util.GrpcLoggingInterceptor())
    self.unary_call = self.channel.unary_unary(
      '/test.Echo/EchoUnary', request_serializer=str_serializer,
      response_deserializer=str_deserializer)
    self.stream_call = self.channel.unary_stream(
      '/test.Echo/EchoStream', request_serializer=str_serializer,
      response_deserializer=str_deserializer)

  def tearDown(self):
    self.channel.close()
    self.server.stop(grace=None)
    super().tearDown()

  def test_unary_unary(self):
    with self.assertLogs(util.grpc_logger.name, level='DEBUG') as logs:
      resp = self.unary_call('hello')

    self.assertEqual('hello', resp)
    output = ' '.join(logs.output)
    self.assertIn('/test.Echo/EchoUnary: hello', output)

  def test_unary_stream(self):
    with self.assertLogs(util.grpc_logger.name, level='DEBUG') as logs:
      chunks = list(self.stream_call('hello world'))

    self.assertEqual(['hello', ' world'], chunks)
    output = ' '.join(logs.output)
    self.assertIn('/test.Echo/EchoStream: hello', output)
    self.assertIn('/test.Echo/EchoStream:  world', output)

  def test_unary_unary_custom_logger_and_level(self):
    logger = logging.getLogger('GrpcLoggingInterceptorTest')
    channel = grpc.intercept_channel(
      grpc.insecure_channel(self.target),
      util.GrpcLoggingInterceptor(logger=logger, level=logging.INFO))
    call = channel.unary_unary(
      '/test.Echo/EchoUnary',
      request_serializer=lambda s: s.encode(),
      response_deserializer=lambda b: b.decode())

    with self.assertLogs(logger.name, level='INFO') as logs:
      resp = call('hi')

    self.assertEqual('hi', resp)
    self.assertIn('/test.Echo/EchoUnary: hi', ' '.join(logs.output))

  def test_unary_unary_target(self):
    channel = grpc.intercept_channel(
      grpc.insecure_channel(self.target), util.GrpcLoggingInterceptor(self.target))
    call = channel.unary_unary(
      '/test.Echo/EchoUnary',
      request_serializer=lambda s: s.encode(),
      response_deserializer=lambda b: b.decode())

    with self.assertLogs(util.grpc_logger.name, level='DEBUG') as logs:
      resp = call('hi')

    self.assertEqual('hi', resp)
    output = ' '.join(logs.output)
    self.assertIn(f'{self.target}', output)
    self.assertIn('/test.Echo/EchoUnary: hi', output)
