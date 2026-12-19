import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from final_pipeline import collection

START = datetime(2024, 1, 1, tzinfo=timezone.utc)
END = START + timedelta(days=1)


def page(**payload):
    response = Mock(status_code=200)
    response.json.return_value = payload
    return response


@patch.object(collection, "log_ingestion_attempt")
class CollectionTest(unittest.TestCase):
    def collect(self, *pages, key="new"):
        with patch.object(collection.requests, "get", side_effect=pages) as get:
            batch = collection.ingest_policy("p", ["contoh"], START, END, "old",
                                             blipbird_key=key, refetch=True)
        return batch, get

    def test_hitung_sebelum_deduplikasi(self, log):
        tweet = {"id": "1", "text": "contoh"}
        batch, get = self.collect(page(tweets=[tweet, tweet], next_cursor="a+b"), page(tweets=[]))
        self.assertEqual(batch.usage["estimated_credits"], 60)
        self.assertEqual(len(batch.chunks[0][2]), 1)
        self.assertEqual(get.call_args.kwargs["params"]["cursor"], "a+b")
        for call in get.call_args_list:
            self.assertEqual(call.args[0], "https://api.blipbird.com/twitter/tweet/advanced_search")
            self.assertEqual(call.kwargs["headers"]["X-API-Key"], "new")
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_halaman_gagal_tidak_menutup_coverage(self, log):
        batch, get = self.collect(page(tweets=[{"id": "1"}], next_cursor="next"), page(status="error"))
        self.assertTrue(batch.partial)
        self.assertIn("1", batch.chunks[0][2])
        with patch.object(collection, "upsert_tweets"), patch.object(collection, "link_policy_tweets"), \
                patch.object(collection, "add_coverage") as coverage:
            collection.store_ingestion(batch)
            coverage.assert_not_called()

    def test_cursor_berulang(self, log):
        batch, get = self.collect(page(tweets=[], next_cursor="x"), page(tweets=[], next_cursor="x"))
        self.assertEqual(get.call_count, 2)
        self.assertTrue(batch.partial)
        self.assertEqual(batch.usage["estimated_credits"], 0)

    def test_kunci_lama(self, log):
        batch, get = self.collect(page(tweets=[]), key=None)
        self.assertEqual(get.call_args.args[0], collection.API_URL)
        self.assertEqual(get.call_args.kwargs["headers"]["X-API-Key"], "old")
        self.assertEqual(batch.usage["estimated_credits"], 15)
