import unittest

from yt_tier1_engine.review import ReviewResponse, check_review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {"url": "https://a.test/1", "text": "Accuracy rose by 13.8 percentage points in 2024."},
            {"url": "https://b.test/2", "text": "Accuracy rose by 13.8% in 2024."},
        ]
        self.facts = {"fact_1": {"source_url": self.sources[0]["url"], "supporting_source_urls": []}}
        self.item = {"scene_id": 1, "refs": ["fact_1"], "narration": self.sources[0]["text"]}
        self.citation = {"fact_ref": "fact_1", "source_id": 0, "quote": self.sources[0]["text"]}
        self.finding = {"scene_id": 1, "verdict": "supported", "reason": "Matches study.",
                        "citations": [self.citation]}

    def check(self, *findings):
        return check_review(ReviewResponse(findings=list(findings)), [self.item],
                            self.facts, self.sources, "reviewer")

    def test_only_matching_evidence_is_displayed(self):
        self.assertEqual(self.check(self.finding).status, "checked")
        for source, quote in [(0, "Invented excerpt"), (1, self.sources[1]["text"]), (-1, "No match")]:
            self.citation.update(source_id=source, quote=quote)
            result = self.check(self.finding)
            self.assertEqual(result.status, "needs_review")
            self.assertEqual(result.findings[0].citations, [])

    def test_unit_mismatch_overrides_model(self):
        self.item["narration"] = "Accuracy rose by 13.8% in 2024."
        self.assertEqual(self.check(self.finding).findings[0].verdict, "uncertain")

    def test_incomplete_or_duplicate_review_cannot_pass(self):
        for responses in ([], [self.finding] * 2):
            with self.assertRaises(ValueError):
                self.check(*responses)
        self.finding["citations"] = []
        self.assertEqual(self.check(self.finding).status, "needs_review")
        self.finding["verdict"] = "contradicted"
        self.assertEqual(self.check(self.finding).findings[0].verdict, "contradicted")
