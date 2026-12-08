from django.test import SimpleTestCase

from core.hq_runtime import _topic_line


class TopicMemoryTests(SimpleTestCase):
    def test_follow_up_keeps_the_subject(self):
        topic = _topic_line([
            "I need the whole commission in 2026 for Progressive insurance",
            "what about the expenses",
        ])
        self.assertIn("Insurance", topic)
        self.assertIn("Progressive", topic)
        self.assertIn("2026", topic)
        self.assertIn("expenses", topic)
        self.assertNotIn("User:", topic)

    def test_short_follow_up_does_not_replace_the_subject(self):
        topic = _topic_line([
            "Show DMV payments for National General",
            "do it",
        ])
        self.assertIn("DMV", topic)
        self.assertIn("National General", topic)
        self.assertIn("payments", topic)
        self.assertIn("Show DMV payments for National General", topic)

    def test_inactive_premium_is_its_own_topic(self):
        topic = _topic_line(["I want the inactive policies premium all over 2026"])
        self.assertIn("inactive premium", topic)
        self.assertIn("2026", topic)
        self.assertNotIn("payments", topic)
