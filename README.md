webutil [![Circle CI](https://circleci.com/gh/snarfed/webutil.svg?style=svg)](https://circleci.com/gh/snarfed/webutil) [![Coverage Status](https://coveralls.io/repos/github/snarfed/webutil/badge.svg?branch=main)](https://coveralls.io/github/snarfed/webutil?branch=main)
===

Common utilities and handler code for Python web apps.

* Install with `pip install pywebutil`
* Supports Python 3.11+
* [Documentation](https://webutil.readthedocs.io/)

webutil is dedicated to the public domain. You may also use it under the [CC0 public domain dedication](https://creativecommons.org/share-your-work/public-domain/cc0/).


Contents
---
* [`flask_util`](https://webutil.readthedocs.io/en/stable/source/webutil.html#module-webutil.flask_util): [Flask](https://flask.palletsprojects.com/) decorators and handlers for caching, exception handling, regular expression URL routing, domain-wide redirects, rate limiting, headers, and serving XRD and JRD templates.
* [`logs`](https://webutil.readthedocs.io/en/stable/source/webutil.html#module-webutil.logs): Flask request handler that collects full trace logs from [Google Cloud Logging](https://cloud.google.com/logging/docs), formats them nicely, and serves them
* [`models`](https://webutil.readthedocs.io/en/stable/source/webutil.html#module-webutil.models): minor utility [Model classes](https://googleapis.dev/python/python-ndb/latest/model.html) for the [Google Cloud Datastore](https://console.cloud.google.com/datastore/) [ndb library](https://github.com/googleapis/python-ndb)
* [`testutil`](https://webutil.readthedocs.io/en/stable/source/webutil.html#module-webutil.testutil): misc utilities and helpers for [unittest](https://docs.python.org/3.11/library/unittest.html), [requests](http://python-requests.org), and [urllib](https://docs.python.org/3.11/library/urllib.html)
* [`util`](https://webutil.readthedocs.io/en/stable/source/webutil.html#module-webutil.util): wide variety of utilities for data structures, web code, etc.
* [`webmention`](https://webutil.readthedocs.io/en/stable/source/webutil.html#module-webutil.webmention): [Webmention](https://webmention.net/) endpoint discovery and sending


Changelog
---

### 5.0 - unreleased

_Breaking changes:_

* Drop support for Python 3.9 and 3.10. Python 3.11 is now the minimum.

_Non-breaking changes:_

* `appengine_config`:
  * On App Engine and Cloud Run, truncate log messages to 50k characters. Cloud Logging drops log entries over 256KB.
* `flask_util`:
  * Add `no_cache_sessions`, an `after_request` handler that prevents caching `Cache-Control: public` responses to requests with cookies.
  * Add `send_static`, serves a static file with an `ETag` based on its contents instead of its modified time and size.
  * `headers`: bug fix, only add headers to returned 4xx and 5xx responses if they're in `error_codes`, like we already do for raised exceptions.
* `util`:
  * Add `is_temporary_failure`, returns whether an exception from an HTTP request is a connection failure, timeout, or HTTP 429 or 5xx.
* `webmention`:
  * `discover` bug fixes ([#12](https://github.com/snarfed/webutil/issues/12)):
    * Resolve relative URLs against the final URL after redirects, not the original URL.
    * Support empty `href`, ie the page is its own endpoint.
    * Support `rel="https://webmention.org/"` in HTML, and both `http` and `https` without the trailing slash.

### 4.0 - 2026-12-26

_Breaking changes:_

* `logs`:
  * `maybe_link`: return `markupsafe.Markup` instead of `str`.
* `util`:
  * `pretty_link`: return `markupsafe.Markup` instead of `str`.
  * `linkify`: only accept plain text, not HTML. HTML-escape the non-link text, and return `markupsafe.Markup` instead of `str`. HTML links in the input are no longer skipped.
* `flask_util`:
  * `cached`: replace the `http_5xx` kwarg with `status_codes`, a collection of all HTTP status codes to cache. Defaults to `range(200, 500)`.
  * `flash`: remove the `escape` kwarg. Messages are now always `markupsafe.Markup`: plain strings are escaped with `markupsafe.escape`, `Markup` is passed through as is. Templates can render flashed messages without `|safe`.
  * `canonicalize_domain`, `canonicalize_request_domain`: swap argument order to `(to_domain, from_domains=None)`. `from_domains=None` redirects all domains except `localhost` and `127.0.0.1`, on any port.
  * `XrdOrJrd`: use real content negotiation, with quality values, via Werkzeug's `MIMEAccept.best_match`. When a request accepts JRD and XRD equally, return the handler's `DEFAULT_TYPE`, not whichever comes first in `Accept`. Other types, eg `application/activity+json`, no longer match JRD.

_Non-breaking changes:_

* `appengine_config`:
  * On Cloud Run, include the project id in log entries' trace ids so that Cloud Logging links them to their requests and traces.
* `flask_util`:
  * Make `google-cloud-ndb` import optional, so that this module can be used without the `google-cloud` extra.
  * `cached`:
    * Support evicting responses with flask-caching 2.5's `Cache.delete_cached`.
    * Skip the cache for requests with a session, and add `Vary: Cookie` to responses.
    * Hash cache keys so that they fit in memcached.
    * Add `extra_key` kwarg for including extra values in the cache key.
  * Add new `block_cross_origin` `before_request` handler for CSRF protection based on Fetch Metadata headers, with `exempt_paths` and a `report_only` mode.
* `util`:
  * `requests_fn` etc: with `gateway=True`, attach the underlying `requests.Response` to raised `BadGateway`s as `requests_response`.
  * `requests_fn` etc: with `gateway=True`, when the punycode retry for an invalid IDNA 2008 domain also fails, raise `BadRequest` (HTTP 400) instead of the raw `InvalidURL`.
  * `GrpcLoggingInterceptor` is now only defined if `grpcio` is installed.
  * `is_web`: return False for URLs without a host, eg `http://` or `https:///foo`.
  * `interpret_http_exception`: support `requests_oauth2client.OAuth2Error`. Map `InvalidGrant` to HTTP 401.
  * Add new `content_type` function that returns a response's lower case media type, without parameters.
  * Add new `redact` function and `REDACT_KEYS` constant for redacting secrets in logs, including in dicts, other mappings, and HTTP headers. Only redacts in prod.
  * `requests_fn` etc, `urlopen`: redact `REDACT_KEYS` in logged `data`, `json`, and `params` dicts.
  * `fetch_mf2`: include links from HTTP `Link` headers in the returned `rels` and `rel-urls`, before links in the HTML.
  * `session`, `make_session`: send webutil's user agent by default instead of `requests`'s. `set_user_agent` now applies to `session` too.
  * `session`, `make_session`: optimization: load the CA bundle once, into a shared SSL context, instead of on every new HTTPS connection.
  * `websocket_connect`:
    * Check the IP address that the connection actually connected to, instead of resolving the hostname separately beforehand, to prevent DNS rebinding.
    * Send webutil's user agent by default instead of `websockets`'s.
* `webmention`:
  * `discover`: improvements for parsing `Link` headers, including URLs with commas and multiple `rel` values. Match `Content-Type` case-insensitively.
* Drop `grpcio` dependency.


### 3.0 - 2026-10-14

_Breaking changes:_

* `util`:
  * Remove `if_changed`.
  * `pretty_link`: only link `http` and `https` URLs. For other URLs, return just the link text.


_Non-breaking changes:_

* `flask_util`:
  * Add `bool_param` for getting boolean query params/form arguments.
  * Add `csp_report` handler for logging `Content-Security-Policy` violation reports.
  * `MODERN_HEADERS`: tighten `Content-Security-Policy` significantly.
* `models`:
  * Fix missing import in `Cache.get`/`Cache.put`.
* `testutil`:
  * Add `assert_html_equals`, which compares HTML strings and ignores insignificant whitespace and attribute order.
  * `requests_response`: back the returned response with a `urllib3.HTTPResponse` instead of a bare `BytesIO`, so that `resp.raw.stream()` works for code that streams responses.
* `util`:
  * `requests_*`: add `cache` kwarg, an opt-in Flask-request-local cache of GET/HEAD responses and exceptions, keyed on method, URL, and `Accept` header.
  * `encode`: fix `encoding` kwarg, it was ignored for nested values and always used UTF-8.
  * `is_connection_failure`: make `prawcore` import optional.
  * `linkify`, `tokenize_links`: fix duplicated trailing punctuation after a link, eg `http://foo.com/a).. ` became `http://foo.com/a)..... `.
  * `clean_url`: fix query params with escaped delimiters, eg `?a=b%26c` lost the `%26c`. The query string was unescaped before it was parsed.
  * `maybe_iso8601_to_rfc3339`: return non-string inputs unchanged instead of raising `AttributeError`.
  * `pretty_link`: HTML-escape the URL in `href` and the `attrs` values.
  * `to_utc_timestamp`: fix timezone aware datetimes, they were read as wall clock time and their UTC offset was ignored.
  * `trim_nulls`: add `keep_empty_values_in` kwarg.


### 2.0 - 2026-06-29

* `appengine_info`:
  * Add [Cloud Run](https://docs.cloud.google.com/run/docs/) support.
* `flask_util`:
  * Add `block`, a `before_request` handler that blocks requests by client IP CIDR and/or `User-Agent`.
* `models`:
  * Add new `WriteOnce`, `WriteOnceBlobProperty` ndb property classes. (Moved here from [arroba](https://github.com/snarfed/arroba/).)
  * Add support for `$ENCRYPTED_PROPERTY_KEY` environment variable.
* `testutil`:
  * Add new `@head_returns_200` decorator.
  * Drop `mox` from `TestCase`.
  * Add new `unittest.mock` and `requests` helpers to `TestCase`.
* `util`:
  * `requests_*`: add new `log_data` boolean kwarg.


### 1.0 - 2026-05-27

Initial PyPI release. Moved out of oauth-dropins, where it's been maintained for the last 10+ years, into its own dedicated package, `pywebutil`.


Release instructions
---
Here's how to package, test, and ship a new release.

1. Pull from remote to make sure we're at head.
    ```sh
    git checkout main
    git pull
    ```
1. Run the unit tests.
    ```sh
    source .venv/bin/activate.csh
    gcloud emulators firestore start --host-port=:8089 --database-mode=datastore-mode < /dev/null >& /dev/null &
    python -m unittest discover
    python -m unittest webutil/tests/hypothesis/*.py
    ```
1. Bump the version number in `pyproject.toml` and `docs/conf.py`. `git grep` the old version number to make sure it only appears in the changelog. Change the current changelog entry in `README.md` for this new version from _unreleased_ to the current date.
1. Build the docs. If you added any new modules, add them to the appropriate file(s) in `docs/source/`. Then run `./docs/build.sh`.
1. ```sh
   setenv ver X.Y
   git commit -am "release v$ver"
   ```
1. Upload to [test.pypi.org](https://test.pypi.org/) for testing.
    ```sh
    uv build
    twine upload -r pypitest dist/pywebutil-$ver.tar.gz dist/pywebutil-$ver-py3-none-any.whl
    ```
1. Install from test.pypi.org.
    ```sh
    cd /tmp
    python3 -m venv .venv
    source .venv/bin/activate.csh
    'pip' install -i https://test.pypi.org/simple --extra-index-url https://pypi.org/simple pywebutil
    ```
1. Smoke test that the code trivially loads and runs.
    ```sh
    python
    # run test code below
    ```
    Test code to paste into the interpreter:
    ```py
    from webutil import util
    util.__file__
    util.UrlCanonicalizer()('http://asdf.com')
    # should print 'https://asdf.com'
    exit()
    ```
1. Tag the release in git. In the tag message editor, delete the generated comments at bottom, leave the first line blank (to omit the release "title" in github), put `### Notable changes` on the second line, then copy and paste this version's changelog contents below it.
    ```sh
    git tag -a v$ver --cleanup=verbatim
    git push
    git push --tags
    ```
1. [Click here to draft a new release on GitHub.](https://github.com/snarfed/webutil/releases/new) Enter `vX.Y` in the _Tag version_ box. Leave _Release title_ empty. Copy `### Notable changes` and the changelog contents into the description text box.
1. Upload to [pypi.org](https://pypi.org/)!
    ```sh
    twine upload dist/pywebutil-$ver-* dist/pywebutil-$ver.*
    ```
