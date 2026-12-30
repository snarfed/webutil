"""Unit tests for appengine_config.py."""
import logging
import sys
import unittest

from ..appengine_config import MAX_LOG_CHARS, TruncatingFormatter


class TruncatingFormatterTest(unittest.TestCase):
  def format(self, msg, *args, exc_info=None):
    record = logging.LogRecord('foo', logging.INFO, 'foo.py', 1, msg, args, exc_info)
    return TruncatingFormatter().format(record)

  def test_short(self):
    self.assertEqual('foo bar', self.format('foo %s', 'bar'))

  def test_at_limit(self):
    msg = 'x' * MAX_LOG_CHARS
    self.assertEqual(msg, self.format(msg))

  def test_over_limit(self):
    self.assertEqual(
      'x' * MAX_LOG_CHARS + f'... [truncated, was {MAX_LOG_CHARS + 1} chars]',
      self.format('%s', 'x' * (MAX_LOG_CHARS + 1)))

  def test_exception(self):
    try:
      raise ValueError('x' * MAX_LOG_CHARS)
    except ValueError:
      formatted = self.format('foo', exc_info=sys.exc_info())

    self.assertTrue(formatted.startswith('foo\nTraceback '), formatted[:100])
    self.assertRegex(formatted[MAX_LOG_CHARS:], r'^\.\.\. \[truncated, was \d+ chars\]$')
