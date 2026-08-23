"""Quick verification script for the notification system changes."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DB_PATH"] = ":memory:"

import config
config.DB_PATH = ":memory:"

from storage.database import Database
from tools import helpers
from tools.alert import create_alert

db = Database(":memory:")

# Test: notification_logs table exists and insert works
db.insert_notification_log(
    alert_id=1, product_id="p1", channel="feishu",
    success=True, message="test message",
)
db.insert_notification_log(
    alert_id=1, product_id="p1", channel="dingtalk",
    success=False, error="timeout", message="test message",
)

summary = db.notification_summary(7)
assert summary["total_attempts"] == 2
assert summary["successful"] == 1
assert summary["failed"] == 1
print("Test 6 PASSED: notification_logs table works")
print("  summary:", summary)

# Test: create_alert returns current_severity when escalated
helpers._db = db  # point singleton to our test DB

r1 = create_alert("github:test/repo", "warning", "first", "version_drop")
assert r1["created"] is True
assert r1["escalated"] is False
print("Test 7a: first alert created, id=%d" % r1["alert_id"])

r2 = create_alert("github:test/repo", "warning", "second", "version_drop")
assert r2["suppressed"] is True
assert r2["escalated"] is True
assert r2["current_severity"] == "critical"
print("Test 7b PASSED: duplicate escalated, current_severity=critical")
print("  response:", r2)

# Test: non-escalated duplicate returns original severity
r3 = create_alert("github:test/repo2", "info", "first info", "info_type")
r4 = create_alert("github:test/repo2", "info", "second info", "info_type")
assert r4["suppressed"] is True
assert r4["escalated"] is False
assert r4["current_severity"] == "info"
print("Test 7c PASSED: info duplicate not escalated, severity=info")

print()
print("ALL DB + ALERT TESTS PASSED")
db.close()
