from odoo.tests.common import BaseCase, tagged

from ..models.account_vat_ledger import reginfo_rate


@tagged("post_install", "-at_install")
class TestReginfoRate(BaseCase):
    """Tipo de cambio del campo 18 del Libro IVA: pesos por unidad de moneda."""

    def test_inverts_the_odoo_rate(self):
        # invoice_currency_rate guarda dólares por peso; ARCA pide pesos por dólar
        self.assertEqual(reginfo_rate(1 / 1545.5, 1707.48, 2638910.35), 1545.5)

    def test_entry_wins_when_the_field_is_stale(self):
        # el campo dice 1435 pero el asiento se hizo a 1451,4968
        self.assertEqual(reginfo_rate(1 / 1435, 900.0, 1306347.10), 1451.496778)
        self.assertEqual(reginfo_rate(1 / 1400, 1000.0, 1354000.0), 1354.0)

    def test_rounding_of_the_entry_does_not_dirty_the_rate(self):
        # el total del asiento suma redondeos por línea
        self.assertEqual(reginfo_rate(1 / 1475.0, 63.09, 93057.76), 1475.0)

    def test_signs_and_missing_values(self):
        self.assertEqual(reginfo_rate(1 / 1500, -10.0, -15000.0), 1500.0)
        self.assertEqual(reginfo_rate(0, 10.0, 15000.0), 1500.0)
        self.assertEqual(reginfo_rate(1 / 1500, 0, 0), 1500.0)
        self.assertEqual(reginfo_rate(0, 0, 0), 1.0)
