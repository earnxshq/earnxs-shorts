import datetime as dt
import unittest
from unittest import mock

import post as autopost


class DeliveryReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.fixed_now = dt.datetime(2026, 12, 30, 22, 0)
        autopost.FAILED_HARD.clear()
        autopost.CURRENT_SLOT.clear()
        self.now_patch = mock.patch.object(autopost, "now", return_value=self.fixed_now)
        self.now_patch.start()
        self.log_patch = mock.patch.object(autopost, "log")
        self.log_patch.start()
        self.write_patch = mock.patch.object(autopost, "write_plan")
        self.write_patch.start()

    def tearDown(self):
        self.write_patch.stop()
        self.log_patch.stop()
        self.now_patch.stop()
        autopost.FAILED_HARD.clear()
        autopost.CURRENT_SLOT.clear()

    def row(self, platform="tiktok", status="submitted"):
        return {
            "date": "2026-12-30",
            "time": "21:00",
            "platform": platform,
            "short": "Example_Short",
            "status": status,
            "post_id": "provider-post-123",
            "posted_at": "2026-12-30T18:00:00",
            "attempts": "1",
            "last_try": "",
            "note": "",
        }

    def reconcile_with(self, row, provider_status, details):
        with mock.patch.object(autopost, "_provider_post_status", return_value=(provider_status, details)):
            autopost.reconcile_submitted([row])

    def test_buffer_sent_becomes_posted(self):
        row = self.row("tiktok")
        self.reconcile_with(row, "sent", {"externalLink": "https://example.com/post"})
        self.assertEqual(row["status"], "posted")
        self.assertEqual(row["note"], "")

    def test_snapchat_requires_published_platform_state(self):
        row = self.row("snapchat")
        self.reconcile_with(row, "posted", {"externalData": {"SNAPCHAT": {"status": "PUBLISHED"}}})
        self.assertEqual(row["status"], "posted")

    def test_snapchat_api_uppercase_posted_state_is_normalized(self):
        row = self.row("snapchat")
        response = {"data": {"status": "POSTED", "externalData": {"SNAPCHAT": {"status": "PUBLISHED"}}}}
        with mock.patch.object(autopost, "bsocial_req", return_value=response):
            autopost.reconcile_submitted([row])
        self.assertEqual(row["status"], "posted")

    def test_snapchat_real_response_with_content_in_data(self):
        row = self.row("snapchat")
        response = {"status": "POSTED", "data": {"SNAPCHAT": {"type": "SPOTLIGHT"}},
                    "externalData": {"SNAPCHAT": {"status": "PUBLISHED"}}}
        with mock.patch.object(autopost, "bsocial_req", return_value=response):
            autopost.reconcile_submitted([row])
        self.assertEqual(row["status"], "posted")

    def test_snapchat_media_processing_stays_submitted(self):
        row = self.row("snapchat")
        self.reconcile_with(row, "posted", {"externalData": {"SNAPCHAT": {"status": "MEDIA_PROCESSING"}}})
        self.assertEqual(row["status"], "submitted")
        self.assertIn("processing", row["note"])

    def test_provider_error_alerts_and_moves_to_next_day(self):
        row = self.row("linkedin")
        with mock.patch.object(autopost, "load_state", return_value={}), mock.patch.object(autopost, "save_state"):
            self.reconcile_with(row, "error", {"error": {"message": "Publishing rejected"}})
        self.assertEqual((row["status"], row["date"], row["post_id"]), ("planned", "2026-12-31", ""))
        self.assertTrue(autopost.FAILED_HARD)

    def test_provider_error_after_two_moves_is_failed(self):
        row = self.row("linkedin")
        with mock.patch.object(autopost, "load_state", return_value={"moved": {"linkedin|Example_Short": 2}}):
            self.reconcile_with(row, "error", {})
        self.assertEqual(row["status"], "failed")

    def test_overdue_but_still_scheduled_is_not_falsely_marked_failed(self):
        row = self.row("tiktok")
        self.reconcile_with(row, "scheduled", {})
        self.assertEqual(row["status"], "submitted")
        self.assertIn("60 minutes", row["note"])
        self.assertTrue(autopost.FAILED_HARD)

    def test_snapchat_reference_key_is_stable_for_same_slot(self):
        autopost.CURRENT_SLOT["slot"] = dt.datetime(2026, 12, 31, 21, 0)
        first = autopost._snap_reference_key("Example_Short")
        second = autopost._snap_reference_key("Example_Short")
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("earnxs-"))


if __name__ == "__main__":
    unittest.main()
