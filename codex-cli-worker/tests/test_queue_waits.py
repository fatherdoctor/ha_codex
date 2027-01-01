"""The chat list says what a queued chat waits for, also when its page does not hold that chat."""
from __future__ import annotations

import unittest

from test_queue import QueueCase, server


class QueueWaitTests(QueueCase, unittest.TestCase):
    """Each queue entry of the list carries the status and the permission wait of its chat."""

    def test_a_queued_entry_outside_the_page_carries_the_wait_of_its_chat(self):
        """A chat past the loaded page, or outside the archived view, still tells its wait through its queue entry."""
        pinned = self.create("Pinned chat")
        self.finish(pinned)
        self.assertEqual(self.post(f"/tasks/{pinned}/pin", {"pinned": True}).status_code, 200)
        chat = self.create("Chat with a waiting message")
        queued = self.post(f"/tasks/{chat}/continue", {"message": "Next thought", "queue": True})
        self.assertEqual(queued.status_code, 202)
        request = {"approval_id": "a1", "kind": "command", "status": "pending", "reason": "List the folder"}
        cases = (
            ("works", {"status": "running", "approvals": []}, ("running", False)),
            ("permission", {"status": "running", "approvals": [request]}, ("running", True)),
            ("answer", {"status": "waiting_for_input", "approvals": []}, ("waiting_for_input", False)),
        )
        views = (("past the page", "archived=false&limit=1", [pinned]), ("archived view", "archived=true&limit=20", []))
        for wait, fields, expected in cases:
            server.update_task(chat, **fields)
            for view, query, listed in views:
                with self.subTest(wait=wait, view=view):
                    listing = self.get(f"/tasks?summary=true&order=pinned_first&{query}")
                    self.assertEqual([task["task_id"] for task in listing["tasks"]], listed)
                    self.assertEqual(
                        [(entry["task_id"], entry.get("status"), entry.get("permission_required"))
                         for entry in listing["queue"]],
                        [(chat, *expected)])


if __name__ == "__main__":
    unittest.main()
