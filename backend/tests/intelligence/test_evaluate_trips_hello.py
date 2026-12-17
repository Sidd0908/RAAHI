"""Tests for the Phase 1 hello-world in backend/handlers/evaluate_trips.py, with fake AWS clients.

No boto3 or AWS account needed. Run from the repository root:

    python -m pytest backend/tests/intelligence
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from handlers import evaluate_trips  # noqa: E402


class ConditionalCheckFailedException(Exception):
    pass


class FakeDynamo:
    def __init__(self):
        self.items = {}
        self.updates = []

    def put_item(self, TableName, Item, ConditionExpression=None):
        k = (TableName, Item["trip_id"]["S"], Item["sent_at"]["S"])
        if ConditionExpression and k in self.items:
            raise ConditionalCheckFailedException("The conditional request failed")
        self.items[k] = Item

    def delete_item(self, TableName, Key):
        self.items.pop((TableName, Key["trip_id"]["S"], Key["sent_at"]["S"]), None)

    def update_item(self, **kwargs):
        self.updates.append(kwargs)


class FakeSNS:
    def __init__(self, fail=False):
        self.published = []
        self.fail = fail

    def publish(self, **kwargs):
        if self.fail:
            raise RuntimeError("SNS down")
        self.published.append(kwargs)
        return {"MessageId": f"m{len(self.published)}"}


ENV = {"TRIPS_TABLE": "t", "STATUS_TABLE": "s", "ALERTS_TABLE": "a", "ALERT_TOPIC_ARN": "arn:topic"}
NOW = datetime(2026, 12, 17, 20, 0, tzinfo=timezone.utc)   # 18 Dec 01:30 IST


class HelloWorldTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        os.environ.update(ENV)
        self.dynamo, self.sns = FakeDynamo(), FakeSNS()
        evaluate_trips._clients.clear()
        evaluate_trips._clients.update({"dynamodb": self.dynamo, "sns": self.sns})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        evaluate_trips._clients.clear()

    def test_sends_once_per_ist_day(self):
        first = evaluate_trips.run_hello_world(NOW, "eventbridge")
        second = evaluate_trips.run_hello_world(NOW, "eventbridge")
        self.assertTrue(first["sent"])
        self.assertEqual(first["day"], "2026-12-18")            # IST date, not UTC
        self.assertEqual((second["sent"], second["reason"]), (False, "already_sent_today"))
        self.assertEqual(len(self.sns.published), 1)
        self.assertEqual(self.sns.published[0]["TopicArn"], "arn:topic")
        self.assertIn("not a train alert", self.sns.published[0]["Message"])
        self.assertEqual(self.dynamo.updates[0]["ExpressionAttributeValues"][":s"], {"S": "published"})

    def test_failed_publish_releases_slot_for_retry(self):
        evaluate_trips._clients["sns"] = FakeSNS(fail=True)
        with self.assertRaises(RuntimeError):
            evaluate_trips.run_hello_world(NOW, "eventbridge")
        self.assertEqual(self.dynamo.items, {})
        evaluate_trips._clients["sns"] = self.sns
        self.assertTrue(evaluate_trips.run_hello_world(NOW, "eventbridge")["sent"])

    def test_health_route_sends_nothing(self):
        resp = evaluate_trips.handler({"requestContext": {"http": {"method": "GET", "path": "/health"}}})
        self.assertEqual(resp["statusCode"], 200)
        self.assertEqual(json.loads(resp["body"])["status"], "ok")
        self.assertEqual(self.sns.published, [])

    def test_schedule_event_source(self):
        out = evaluate_trips.handler({"source": "aws.events", "detail-type": "Scheduled Event"})
        self.assertTrue(out["sent"])
        self.assertEqual(self.dynamo.items[("a", "hello-world", out["day"])]["source"], {"S": "eventbridge"})


if __name__ == "__main__":
    unittest.main()
