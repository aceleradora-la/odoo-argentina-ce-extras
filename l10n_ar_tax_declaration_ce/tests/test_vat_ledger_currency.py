from odoo import fields
from odoo.addons.l10n_ar.tests.common import TestArCommon
from odoo.tests import tagged

# Registro de ventas del archivo de comprobantes (RG 3685): campo y ancho.
SALE_CBTE = [
    ("fecha", 8), ("tipo", 3), ("pv", 5), ("nro", 20), ("nro_hasta", 20), ("coddoc", 2),
    ("nrodoc", 20), ("nombre", 30), ("total", 15), ("no_grav", 15), ("perc_no_cat", 15),
    ("exento", 15), ("perc_nac", 15), ("perc_iibb", 15), ("perc_mun", 15), ("internos", 15),
    ("moneda", 3), ("tc", 10), ("cant_alic", 1), ("cod_op", 1), ("otros_trib", 15), ("vto", 8),
]
SALE_ALIC = [("tipo", 3), ("pv", 5), ("nro", 20), ("neto", 15), ("alic", 4), ("iva", 15)]
COMPONENTS = ("no_grav", "perc_no_cat", "exento", "perc_nac", "perc_iibb", "perc_mun", "internos", "otros_trib")


def parse(line, layout):
    values, position = {}, 0
    for name, width in layout:
        values[name] = line[position : position + width]
        position += width
    return values


@tagged("post_install", "-at_install")
class TestVatLedgerCurrency(TestArCommon):
    """Comprobantes en moneda extranjera en el TXT del Libro IVA.

    La referencia es lo que exporta Odoo Enterprise: importes en la moneda del
    comprobante, código de moneda del comprobante y tipo de cambio en pesos por
    unidad.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.today()
        cls.journal = cls._create_journal("preprinted")
        cls.usd = cls.env.ref("base.USD")
        cls.usd.active = True

    def setUp(self):
        super().setUp()
        self._prepare_multicurrency_values()  # 1 USD = 162,013 ARS
        self.tax_perc_iibb.write({"amount_type": "percent", "amount": 3.0})
        self.invoice = self._create_invoice_ar(
            journal_id=self.journal,
            partner_id=self.res_partner_adhoc,
            invoice_date=self.today,
            currency_id=self.usd,
            invoice_line_ids=[
                self._prepare_invoice_line(
                    price_unit=1000.0,
                    product_id=self.product_iva_21,
                    tax_ids=self.tax_21 + self.tax_perc_iibb,
                )
            ],
        )
        self.invoice.action_post()
        self.ledger = self.env["account.vat.ledger"].create(
            {
                "type": "sale",
                "date_from": self.today,
                "date_to": self.today,
                "journal_ids": [(6, 0, self.journal.ids)],
                "first_page": 1,
            }
        )

    def _files(self):
        self.ledger.compute_txt_data()
        voucher = parse(self.ledger.REGINFO_CV_CBTE.split("\r\n")[0], SALE_CBTE)
        aliquots = [parse(line, SALE_ALIC) for line in self.ledger.REGINFO_CV_ALICUOTAS.split("\r\n")]
        return voucher, aliquots

    def assertTotalIsTheSumOfItsParts(self, voucher, aliquots):
        parts = sum(int(aliquot["neto"]) + int(aliquot["iva"]) for aliquot in aliquots)
        parts += sum(int(voucher[name]) for name in COMPONENTS)
        self.assertEqual(int(voucher["total"]), parts)

    def test_invoice_currency_mode(self):
        """Modo por defecto: todo en dólares, con el tipo de cambio en pesos por dólar."""
        voucher, aliquots = self._files()

        self.assertEqual(voucher["moneda"], "DOL")
        self.assertEqual(voucher["tc"], "0162013000")
        self.assertEqual(voucher["total"], "000000000124000")  # 1000 + 210 + 30
        with self.subTest("la percepción ya no sale en cero"):
            self.assertEqual(voucher["perc_iibb"], "000000000003000")
        self.assertEqual((aliquots[0]["neto"], aliquots[0]["iva"]), ("000000000100000", "000000000021000"))
        self.assertTotalIsTheSumOfItsParts(voucher, aliquots)

    def test_company_currency_mode(self):
        """Modo 'Pesos': los importes son los del asiento y el total cierra."""
        self.ledger.libro_iva_currency_mode = "company_currency"
        voucher, aliquots = self._files()

        self.assertEqual(int(voucher["total"]), round(abs(self.invoice.amount_total_signed) * 100))
        self.assertGreater(int(voucher["perc_iibb"]), 0)
        self.assertEqual(voucher["tc"], "0162013000")
        self.assertTotalIsTheSumOfItsParts(voucher, aliquots)

    def test_rate_comes_from_the_entry_when_the_field_drifted(self):
        """Si el campo de la factura dejó de coincidir con el asiento, manda el asiento."""
        self.env.cr.execute(
            "UPDATE account_move SET invoice_currency_rate = %s WHERE id = %s", (1 / 100.0, self.invoice.id)
        )
        self.invoice.invalidate_recordset(["invoice_currency_rate"])
        voucher, _aliquots = self._files()
        self.assertEqual(voucher["tc"], "0162013000")
