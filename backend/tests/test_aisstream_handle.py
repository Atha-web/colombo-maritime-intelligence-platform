import json

import pytest

from app.providers.aisstream import _handle
from app.services.feed import FeedWriter


def test_subscription_confirmation_is_not_a_rejected_record():
    w = FeedWriter("AISstream", "ais_stream")
    raw = json.dumps({"MessageType": "SubscriptionConfirmation", "Message": {"CompressionEnabled": True}}).encode()
    assert _handle(raw, w) is True
    assert w.rejected == 0


def test_unusable_and_unreadable_frames_are_counted_with_reasons():
    w = FeedWriter("AISstream", "ais_stream")
    assert _handle(b"not json", w) is False
    assert _handle(json.dumps({"MessageType": "BaseStationReport", "MetaData": {}, "Message": {}}), w) is False
    assert w.rejected == 2 and dict(w._reasons) == {"unparseable_json": 1, "unusable_message": 1}


def test_error_frame_raises_so_the_status_page_shows_it():
    with pytest.raises(RuntimeError, match="Invalid API key"):
        _handle(json.dumps({"error": "Invalid API key"}), FeedWriter("AISstream", "ais_stream"))
