"""Test offline del parser e della logica di stato (nessuna richiesta di rete reale)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("NTFY_TOPIC", "test-topic-123")
import monitor  # noqa: E402

SKU = monitor.EXPECTED_SKU


def page(*ctas, sku_meta=SKU, escaped=True, extra=""):
    """Pagina sintetica che imita la struttura reale (meta skus + cache Apollo nel payload RSC)."""
    q = '\\"' if escaped else '"'
    entries = ",".join(
        f'{q}GameCTA:{t}:{a}:{SKU}{q}:{{{q}type{q}:{q}{t}{q}}}' for t, a in ctas
    )
    meta = f'<meta name="skus" content="{sku_meta}"/>' if sku_meta is not None else ""
    ld = '<script type="application/ld+json">{"offers":{"availability":"https://schema.org/InStock"}}</script>'
    return f"<html><head>{meta}</head><body>{ld}<script>self.__next_f.push([1,\"{entries}\"])</script>{extra}</body></html>"


class ParseTests(unittest.TestCase):
    def test_unavailable(self):
        status, d = monitor.parse_availability(page(("UNAVAILABLE", "OPEN_ERROR_DIALOG")))
        self.assertEqual(status, "unavailable")
        self.assertEqual(d["cta"], ["UNAVAILABLE:OPEN_ERROR_DIALOG"])

    def test_available(self):
        status, _ = monitor.parse_availability(page(("ADD_TO_CART", "ADD_TO_CART")))
        self.assertEqual(status, "available")

    def test_unescaped_json_also_parsed(self):
        status, _ = monitor.parse_availability(page(("UNAVAILABLE", "X"), escaped=False))
        self.assertEqual(status, "unavailable")

    def test_jsonld_instock_alone_is_not_availability(self):
        with self.assertRaises(monitor.CheckError):
            monitor.parse_availability(page())

    def test_conflicting_types_is_error(self):
        with self.assertRaisesRegex(monitor.CheckError, "ambiguo"):
            monitor.parse_availability(page(("UNAVAILABLE", "A"), ("ADD_TO_CART", "B")))

    def test_unknown_type_is_error(self):
        with self.assertRaisesRegex(monitor.CheckError, "sconosciuto"):
            monitor.parse_availability(page(("SOMETHING_NEW", "A")))

    def test_missing_meta_is_error(self):
        with self.assertRaises(monitor.CheckError):
            monitor.parse_availability(page(("ADD_TO_CART", "A"), sku_meta=None))

    def test_wrong_sku_is_error(self):
        with self.assertRaisesRegex(monitor.CheckError, "non presente"):
            monitor.parse_availability(page(("ADD_TO_CART", "A"), sku_meta="OTHER-SKU"))

    def test_block_page_hint(self):
        html = '<html><title>Access Denied</title><meta name="skus" content="%s"/></html>' % SKU
        with self.assertRaisesRegex(monitor.CheckError, "blocco"):
            monitor.parse_availability(html)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.dir.name, "state.json")
        self.sent = []
        self.p_notify = mock.patch.object(
            monitor, "notify", side_effect=lambda *a, **k: self.sent.append(a[0])
        )
        self.p_notify.start()

    def tearDown(self):
        self.p_notify.stop()
        self.dir.cleanup()

    def run_with(self, html=None, error=None):
        fetch = mock.Mock(return_value=html, side_effect=error)
        with mock.patch.object(monitor, "fetch", fetch):
            return monitor.run(self.state)

    def read(self):
        with open(self.state) as f:
            return json.load(f)

    def test_notifies_only_on_transition_to_available(self):
        unav = page(("UNAVAILABLE", "A"))
        av = page(("ADD_TO_CART", "A"))
        self.assertEqual(self.run_with(unav), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.run_with(av), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.run_with(av), 0)  # resta disponibile: nessuna nuova notifica
        self.assertEqual(len(self.sent), 1)
        self.run_with(unav)
        self.run_with(av)  # torna disponibile: nuova notifica
        self.assertEqual(len(self.sent), 2)

    def test_error_keeps_last_status_and_never_notifies(self):
        self.run_with(page(("UNAVAILABLE", "A")))
        rc = self.run_with(error=monitor.CheckError("HTTP 403 Forbidden"))
        self.assertEqual(rc, 1)
        st = self.read()
        self.assertEqual(st["status"], "unavailable")
        self.assertIn("403", st["error"])
        self.assertEqual(self.sent, [])

    def test_repeated_errors_do_not_change_state_file(self):
        self.run_with(error=monitor.CheckError("timeout"))
        first = self.read()
        self.run_with(error=monitor.CheckError("HTTP 503"))
        self.assertEqual(self.read(), first)

    def test_available_after_error_notifies(self):
        self.run_with(page(("UNAVAILABLE", "A")))
        self.run_with(error=monitor.CheckError("timeout"))
        self.assertEqual(self.run_with(page(("ADD_TO_CART", "A"))), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.read()["error"])

    def test_failed_notification_does_not_record_available(self):
        self.run_with(page(("UNAVAILABLE", "A")))
        with mock.patch.object(monitor, "notify", side_effect=monitor.CheckError("ntfy giù")):
            self.assertEqual(self.run_with(page(("ADD_TO_CART", "A"))), 1)
        self.assertEqual(self.read()["status"], "unavailable")
        self.run_with(page(("ADD_TO_CART", "A")))  # ritenta alla prossima esecuzione
        self.assertEqual(len(self.sent), 1)

    def test_corrupt_state_is_config_error(self):
        with open(self.state, "w") as f:
            f.write("{non json")
        with self.assertRaises(monitor.ConfigError):
            self.run_with(page(("ADD_TO_CART", "A")))
        self.assertEqual(self.sent, [])


class ChannelTests(unittest.TestCase):
    def patch_cfg(self, **kw):
        defaults = {"NTFY_TOPIC": "", "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}
        defaults.update(kw)
        p = mock.patch.multiple(monitor, **defaults)
        p.start()
        self.addCleanup(p.stop)

    def test_no_channel_is_config_error(self):
        self.patch_cfg()
        with self.assertRaisesRegex(monitor.ConfigError, "nessun canale"):
            monitor.check_config()

    def test_telegram_only_is_valid(self):
        self.patch_cfg(TELEGRAM_BOT_TOKEN="123456:ABC-def_g", TELEGRAM_CHAT_ID="42")
        monitor.check_config()

    def test_telegram_needs_chat_id(self):
        self.patch_cfg(TELEGRAM_BOT_TOKEN="123456:ABC")
        with self.assertRaises(monitor.ConfigError):
            monitor.check_config()

    def test_notify_fans_out_and_reports_partial_failure(self):
        self.patch_cfg(NTFY_TOPIC="t", TELEGRAM_BOT_TOKEN="1:x", TELEGRAM_CHAT_ID="42")
        with mock.patch.object(monitor, "send_ntfy") as n, mock.patch.object(
            monitor, "send_telegram", side_effect=monitor.CheckError("invio Telegram fallito")
        ) as t:
            with self.assertRaisesRegex(monitor.CheckError, "Telegram"):
                monitor.notify("T", "M", "urgent", "x")
        n.assert_called_once()
        t.assert_called_once()

    def test_telegram_request_and_token_not_leaked(self):
        self.patch_cfg(TELEGRAM_BOT_TOKEN="999:SECRET", TELEGRAM_CHAT_ID="42")
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b'{"ok": false, "description": "chat not found"}'
        with mock.patch.object(monitor.urllib.request, "urlopen", return_value=resp) as uo:
            with self.assertRaises(monitor.CheckError) as cm:
                monitor.send_telegram("Titolo", "Testo")
        req = uo.call_args[0][0]
        self.assertTrue(req.full_url.endswith("/bot999:SECRET/sendMessage"))
        self.assertEqual(json.loads(req.data)["chat_id"], "42")
        self.assertIn("chat not found", str(cm.exception))
        self.assertNotIn("SECRET", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
