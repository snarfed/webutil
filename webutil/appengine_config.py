"""App Engine config. local vs prod, logging, Google API clients, etc."""
import logging
import os
import sys
import threading

from .appengine_info import DEBUG, LOCAL_SERVER, GAE, CLOUD_RUN

# Use lxml for BeautifulSoup explicitly.
from . import util
util.beautifulsoup_parser = 'lxml'

# Cloud Logging rejects log entries over 256KB. UTF-8 is at most 4 bytes per char.
# https://docs.cloud.google.com/logging/quotas#log-limits
# https://github.com/googleapis/python-logging/issues/53
# https://stackoverflow.com/questions/59398479/why-is-my-app-engine-app-hitting-the-stackdriver-logging-256kb-limit
MAX_LOG_CHARS = 50_000

thread_local = threading.local()


class TruncatingFormatter(logging.Formatter):
  """Truncates log messages, including stack traces, to :const:`MAX_LOG_CHARS`."""
  def format(self, record):
    msg = super().format(record)
    if len(msg) <= MAX_LOG_CHARS:
      return msg

    return f'{msg[:MAX_LOG_CHARS]}... [truncated, was {len(msg)} chars]'


# make oauthlib let us use non-SSL http://localhost when running locally
# https://oauthlib.readthedocs.io/en/latest/oauth2/security.html#envvar-OAUTHLIB_INSECURE_TRANSPORT
os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = 'true'

#
# Google API clients
#
if DEBUG:
  os.environ['GOOGLE_APPLICATION_CREDENTIALS'] = os.path.join(
    os.path.dirname(__file__), 'fake_user_account.json')
  os.environ.setdefault('CLOUDSDK_CORE_PROJECT', 'app')
  os.environ.setdefault('DATASTORE_DATASET', 'app')
  os.environ.setdefault('GOOGLE_CLOUD_PROJECT', 'app')
  os.environ.setdefault('DATASTORE_EMULATOR_HOST', 'localhost:8089')

client_options = {'api_endpoint': 'localhost:9999'} if DEBUG or LOCAL_SERVER else None

# Logging
# https://docs.cloud.google.com/python/docs/reference/logging/latest/google.cloud.logging_v2.client.Client
try:
  import google.auth
  import google.cloud.logging
  from google.cloud.logging_v2.handlers.structured_log import StructuredLogHandler
  logging_client = thread_local.logging_client = None

  if CLOUD_RUN:
    # Cloud Run captures stdout and parses JSON structured logs automatically.
    # https://docs.cloud.google.com/run/docs/logging#container-logs
    #
    # the handler needs the project id to write the trace as the full
    # projects/[PROJECT]/traces/[TRACE_ID], which Cloud Logging requires to link
    # log entries to their request and trace
    # https://docs.cloud.google.com/logging/docs/structured-logging#structured_logging_special_fields
    _, project = google.auth.default()
    handler = StructuredLogHandler(stream=sys.stdout, project_id=project)
    handler.setFormatter(TruncatingFormatter())
    logging.basicConfig(handlers=[handler], level=logging.DEBUG)
  elif GAE:
    logging_client = thread_local.logging_client = google.cloud.logging.Client()
    logging_client.setup_logging(log_level=logging.DEBUG)
    # calling setup_logging again replaces this handler, and loses this formatter
    for handler in logging.getLogger().handlers:
      handler.setFormatter(TruncatingFormatter())
  else:
    # plain text for local dev
    logging.basicConfig()
    logging.getLogger().setLevel(logging.DEBUG)
except ImportError:
  logging.basicConfig()
  logging.getLogger().setLevel(logging.DEBUG)

for logger in ('charset_normalizer', 'google.cloud', 'oauthlib', 'requests',
               'requests_cache', 'requests_oauthlib', 'urllib3'):
  logging.getLogger(logger).setLevel(logging.INFO)

logger = logging.getLogger(__name__)


# NDB (Cloud Datastore)
try:
  # https://googleapis.dev/python/python-ndb/latest/migrating.html#setting-up-a-connection
  from google.cloud import ndb
  db = os.environ.get('DATASTORE_DB')
  ndb_client = thread_local.ndb_client = \
    ndb.Client(database=db) if db else ndb.Client()
  logger.info(f'Connecting to Datastore for {ndb_client.project} db {ndb_client.database} at {ndb_client.host}')
except ImportError:
  pass


# Tasks
# https://docs.cloud.google.com/python/docs/reference/cloudtasks/latest/google.cloud.tasks_v2.services.cloud_tasks.CloudTasksClient
try:
  from google.cloud import tasks_v2
  tasks_client = tasks_v2.CloudTasksClient(client_options=client_options)
  logger.info(f'Connecting to Cloud Tasks at {tasks_client.api_endpoint}')
except ImportError:
  pass


# Error Reporting
# https://docs.cloud.google.com/python/docs/reference/clouderrorreporting/latest/client
try:
  from google.cloud import error_reporting
  error_reporting_client = error_reporting.Client(client_options=client_options)
  logger.info(f'Connecting to Error Reporting for {error_reporting_client.project} at {client_options.get("api_endpoint") if client_options else "[prod]"}')
except ImportError:
  pass

