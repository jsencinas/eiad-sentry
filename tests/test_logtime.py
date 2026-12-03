from datetime import datetime

from sentry.logtime import timestamped

NOW = datetime(2026, 12, 2, 15, 4, 53, 755_123)


def test_time_goes_after_the_tag():
    assert timestamped("[credential] OCR: 0 texts", NOW) == "[credential] 15:04:53.755 OCR: 0 texts"


def test_untagged_message_starts_with_the_time():
    assert timestamped("plain line", NOW) == "15:04:53.755 plain line"
