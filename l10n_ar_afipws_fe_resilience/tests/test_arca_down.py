from unittest.mock import patch

from odoo.addons.l10n_ar_afipws.models.res_company import ResCompany
from odoo.addons.l10n_ar_afipws_fe.models.account_journal_ws import AccountJournalWs
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from ..arca_availability import BREAKER
from ..models.account_journal import PASSIVE_CTX, STRICT_CTX
from .test_arca_availability import pyafipws_style_error


def _arca_down(*args, **kwargs):
    raise pyafipws_style_error()


@tagged("post_install", "-at_install")
class TestArcaDown(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        vals = {
            "name": "ARCA caído",
            "code": "ARCX",
            "type": "sale",
            "l10n_ar_afip_pos_system": "RAW_MAW",
            "l10n_ar_afip_pos_number": 7,
        }
        # Desde 18.0 el sistema del punto de venta solo se conserva si el
        # diario es "PdV AFIP"; en 17.0 ese campo no existe.
        if "l10n_ar_is_pos" in cls.env["account.journal"]._fields:
            vals["l10n_ar_is_pos"] = True
        cls.journal = cls.env["account.journal"].create(vals)
        cls.document_type = cls.env.ref("l10n_ar.dc_a_f")

    def setUp(self):
        super().setUp()
        BREAKER.reset()
        self.addCleanup(BREAKER.reset)

    def test_journal_uses_wsfe(self):
        self.assertEqual(self.journal.afip_ws, "wsfe")

    def test_passive_query_falls_back_to_local_number(self):
        journal = self.journal.with_context(**{PASSIVE_CTX: True})
        with patch.object(AccountJournalWs, "get_pyafipws_last_invoice", _arca_down):
            self.assertEqual(journal.get_pyafipws_last_invoice(self.document_type), 0)
        self.assertTrue(BREAKER.is_open(self.journal._l10n_ar_arca_breaker_key()))

    def test_passive_query_skips_arca_while_down(self):
        journal = self.journal.with_context(**{PASSIVE_CTX: True})
        BREAKER.trip(self.journal._l10n_ar_arca_breaker_key(), 60)
        with patch.object(AccountJournalWs, "get_pyafipws_last_invoice") as upstream:
            self.assertEqual(journal.get_pyafipws_last_invoice(self.document_type), 0)
            upstream.assert_not_called()

    def test_passive_query_recovers(self):
        journal = self.journal.with_context(**{PASSIVE_CTX: True})
        with patch.object(AccountJournalWs, "get_pyafipws_last_invoice", lambda *a, **k: "41"):
            self.assertEqual(journal.get_pyafipws_last_invoice(self.document_type), "41")
        self.assertFalse(BREAKER.is_open(self.journal._l10n_ar_arca_breaker_key()))

    def test_strict_query_raises_clear_error(self):
        for journal in (self.journal, self.journal.with_context(**{PASSIVE_CTX: True, STRICT_CTX: True})):
            with patch.object(AccountJournalWs, "get_pyafipws_last_invoice", _arca_down):
                with self.assertRaises(UserError) as caught:
                    journal.get_pyafipws_last_invoice(self.document_type)
            self.assertIs(type(caught.exception), UserError)
            self.assertIn("ARCA no está respondiendo", str(caught.exception))
            self.assertIn("RemoteDisconnected", str(caught.exception))

    def test_strict_query_ignores_open_breaker(self):
        BREAKER.trip(self.journal._l10n_ar_arca_breaker_key(), 60)
        with patch.object(AccountJournalWs, "get_pyafipws_last_invoice", lambda *a, **k: "7"):
            self.assertEqual(self.journal.get_pyafipws_last_invoice(self.document_type), "7")

    def test_other_errors_are_not_disguised(self):
        def boom(*args, **kwargs):
            raise UserError("Tiene más de un certificado confirmado")

        with patch.object(AccountJournalWs, "get_pyafipws_last_invoice", boom):
            with self.assertRaises(UserError) as caught:
                self.journal.get_pyafipws_last_invoice(self.document_type)
        self.assertIn("certificado", str(caught.exception))
        self.assertFalse(BREAKER.is_open(self.journal._l10n_ar_arca_breaker_key()))

    def test_dummy_button_reports_outage(self):
        with patch.object(ResCompany, "get_connection", _arca_down):
            action = self.journal.test_pyafipws_dummy()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "danger")
        self.assertIn("ARCA no responde", action["params"]["title"])

    def test_journal_buttons_raise_clear_error(self):
        for method in (
            "action_get_connection",
            "test_pyafipws_point_of_sales",
            "get_pyafipws_cuit_document_classes",
            "get_pyafipws_post_invoice_numbers",
        ):
            with patch.object(ResCompany, "get_connection", _arca_down):
                with self.assertRaises(UserError, msg=method) as caught:
                    getattr(self.journal, method)()
            self.assertIn("ARCA no está respondiendo", str(caught.exception), method)
