from unittest.mock import patch

from odoo.addons.l10n_ar_fiscal_ws.models.exceptions import FiscalWsError
from odoo.addons.l10n_ar_fiscal_ws.models.fiscal_ws_mapping import L10nArFiscalWsMapping as BaseMapping
from odoo.addons.l10n_ar_fiscal_ws.tests.common import TestFiscalWsCommon
from odoo.tests import tagged

from ..arca_availability import BREAKER
from ..models.account_move import NEXT_NUMBER_CACHE
from ..models.fiscal_ws_mapping import STRICT_CTX


def _arca_down(*args, **kwargs):
    """Lo que levanta call_service del módulo base cuando ARCA corta la conexión."""
    try:
        raise ConnectionResetError(104, "Connection reset by peer")
    except OSError as error:
        raise FiscalWsError(error) from error


def _arca_refuses(*args, **kwargs):
    raise FiscalWsError("(600) ValidacionDeToken: No apareció CUIT en lista de relaciones")


@tagged("post_install", "-at_install")
class TestArcaDown(TestFiscalWsCommon):
    def setUp(self):
        super().setUp()
        BREAKER.reset()
        self.addCleanup(BREAKER.reset)
        self.invoice = self._new_invoice(self.journal_wsfe)
        self.invoice._l10n_ar_forget_numbering()

    def _down(self):
        return patch.object(BaseMapping, "_call_payload", side_effect=_arca_down)

    # ---------------------------------------------------------- abrir factura

    def test_reading_the_sequence_does_not_need_arca(self):
        with self._down():
            last = self.invoice._get_last_sequence()
            self.invoice.highest_name  # pylint: disable=pointless-statement
        # sin comprobantes validados en el diario, el respaldo local es el número 0
        self.assertEqual(last, self.invoice._get_formatted_sequence(0))
        self.assertTrue(BREAKER.is_open(self.journal_wsfe._l10n_ar_arca_breaker_key()))

    def test_arca_is_not_asked_again_while_down(self):
        with self._down() as call:
            self.invoice._get_last_sequence()
            self.invoice._get_last_sequence()
            self.invoice._get_starting_sequence()
        self.assertEqual(call.call_count, 1)

    def test_local_fallback_is_not_remembered_for_posting(self):
        with self._down():
            self.invoice._get_last_sequence()
        key = (self.journal_wsfe.id, self.invoice.l10n_latam_document_type_id.id)
        self.assertNotIn(key, self.env.cr.cache.get(NEXT_NUMBER_CACHE, {}))

    def test_other_errors_do_not_block_the_form_either(self):
        with patch.object(BaseMapping, "_call_payload", side_effect=_arca_refuses):
            self.assertTrue(self.invoice._get_last_sequence())
        self.assertFalse(BREAKER.is_open(self.journal_wsfe._l10n_ar_arca_breaker_key()))

    # --------------------------------------------------------------- validar

    def test_numbering_while_posting_never_falls_back(self):
        """Dentro de _post el número lo da ARCA o no hay número."""
        strict = self.invoice.with_context(**{STRICT_CTX: True})
        BREAKER.trip(self.journal_wsfe._l10n_ar_arca_breaker_key(), 60)
        with self._down() as call:
            with self.assertRaises(FiscalWsError) as caught:
                strict._get_last_sequence()
        self.assertEqual(call.call_count, 1)
        self.assertIn("ARCA no está respondiendo", str(caught.exception))

    def test_direct_number_request_is_strict(self):
        with self._down():
            with self.assertRaises(FiscalWsError):
                self.invoice._l10n_ar_get_next_number()

    # --------------------------------------------------------------- mensajes

    def test_outage_is_explained(self):
        with self._down():
            with self.assertRaises(FiscalWsError) as caught:
                self.journal_wsfe.l10n_ar_action_check_service()
        # mismo tipo que el módulo base: es el que el cliente muestra como diálogo
        self.assertIs(type(caught.exception), FiscalWsError)
        self.assertIn("ARCA no está respondiendo", str(caught.exception))
        self.assertIn("ConnectionResetError", str(caught.exception))

    def test_answers_of_arca_are_shown_as_they_come(self):
        with patch.object(BaseMapping, "_call_payload", side_effect=_arca_refuses):
            with self.assertRaises(FiscalWsError) as caught:
                self.journal_wsfe.l10n_ar_action_check_service()
        self.assertIn("ValidacionDeToken", str(caught.exception))
        self.assertNotIn("ARCA no está respondiendo", str(caught.exception))
        self.assertFalse(BREAKER.is_open(self.journal_wsfe._l10n_ar_arca_breaker_key()))
