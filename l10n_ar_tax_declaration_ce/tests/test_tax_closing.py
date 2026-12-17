from odoo import Command, fields
from odoo.addons.l10n_ar.tests.common import TestAr
from odoo.exceptions import ValidationError
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestTaxClosing(TestAr):
    """Asistente de Cierre de Impuestos: qué percepciones toma y cómo liquida
    el saldo técnico y la libre disponibilidad (F.2051)."""

    @classmethod
    def setUpClass(cls, chart_template_ref="ar_ri"):
        super().setUpClass(chart_template_ref=chart_template_ref)
        cls.year = fields.Date.today().year
        company = cls.env.company
        cls.sale_journal = cls._create_journal(cls, "preprinted")
        cls.purchase_journal = cls.company_data["default_journal_purchase"]
        cls.misc_journal = cls.company_data["default_journal_misc"]

        cls.tax_21_purchase = cls._search_tax(cls, "iva_21", "purchase")
        cls.tax_perc_vat = cls.env.ref("account.%s_ri_tax_percepcion_iva_sufrida" % company.id)
        cls.tax_perc_iibb_purchase = cls._search_tax(cls, "percepcion_iibb_ba", "purchase")
        (cls.tax_perc_vat | cls.tax_perc_iibb_purchase).write(
            {"active": True, "amount_type": "percent", "amount": 3.0}
        )

        cls.account_perc_vat = cls.env.ref("account.%s_ri_percepcion_iva_sufrida" % company.id)
        cls.account_technical = cls.env.ref("account.%s_ri_iva_saldo_tecnico_favor" % company.id)
        cls.account_free = cls.env.ref(
            "account.%s_ri_iva_saldo_libre_disponibilidad" % company.id
        )
        cls.account_payable = cls.env.ref("account.%s_ri_iva_saldo_a_pagar" % company.id)
        cls.account_iibb = cls.tax_perc_iibb_purchase.invoice_repartition_line_ids.account_id
        cls.bill_number = 0

    # -- helpers ----------------------------------------------------------

    def _date(self, month):
        return fields.Date.to_date("%s-%02d-15" % (self.year, month))

    def _invoice(self, month, amount, taxes, journal, **vals):
        invoice = self.env["account.move"].create(
            dict(
                partner_id=self.partner_mipyme.id,
                journal_id=journal.id,
                invoice_date=self._date(month),
                date=self._date(month),
                invoice_line_ids=[
                    Command.create(
                        {
                            "product_id": self.product_iva_21.id,
                            "quantity": 1,
                            "price_unit": amount,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ],
                **vals,
            )
        )
        invoice.action_post()
        return invoice

    def _bill(self, month, amount, taxes):
        type(self).bill_number += 1
        return self._invoice(
            month,
            amount,
            taxes,
            self.purchase_journal,
            move_type="in_invoice",
            l10n_latam_document_number="1-%08d" % self.bill_number,
        )

    def _sale(self, month, amount):
        return self._invoice(month, amount, self.tax_21, self.sale_journal, move_type="out_invoice")

    def _manual_perception(self, month, amount):
        """Percepción cargada como asiento manual, sin impuesto (ej. tarjeta)."""
        move = self.env["account.move"].create(
            {
                "journal_id": self.misc_journal.id,
                "date": self._date(month),
                "ref": "IVA servicios digitales RG 4240",
                "line_ids": [
                    Command.create({"account_id": self.account_perc_vat.id, "debit": amount}),
                    Command.create(
                        {
                            "account_id": self.company_data["default_account_expense"].id,
                            "credit": amount,
                        }
                    ),
                ],
            }
        )
        move.action_post()
        return move

    def _wizard(self, month, **vals):
        date_from = self._date(month).replace(day=1)
        values = {"date_from": date_from, "date_to": date_from.replace(day=28)}
        values.update(vals)
        return self.env["l10n_ar.tax.closing.wizard"].create(values)

    def _close(self, month, post=False, **vals):
        action = self._wizard(month, **vals).action_generate()
        move = self.env["account.move"].browse(action["res_id"])
        if post:
            move.action_post()
        return move

    def _balance(self, move, account):
        return round(sum(move.line_ids.filtered(lambda x: x.account_id == account).mapped("balance")), 2)

    # -- tests ------------------------------------------------------------

    def test_default_accounts(self):
        wizard = self._wizard(1)
        self.assertEqual(wizard.receivable_account_id, self.account_technical)
        self.assertEqual(wizard.free_balance_account_id, self.account_free)
        self.assertEqual(wizard.payable_account_id, self.account_payable)
        self.assertIn(self.account_perc_vat, wizard.perception_account_ids)
        self.assertNotIn(self.account_iibb, wizard.perception_account_ids)

    def test_only_vat_perceptions(self):
        """La percepción de IIBB no entra en el cierre de IVA; la de IVA sí."""
        self._bill(1, 1000.0, self.tax_21_purchase + self.tax_perc_vat + self.tax_perc_iibb_purchase)

        move = self._close(1)

        self.assertFalse(move.line_ids.filtered(lambda x: x.account_id == self.account_iibb))
        self.assertEqual(self._balance(move, self.account_perc_vat), -30.0)

    def test_manual_perception_entry(self):
        self._bill(1, 1000.0, self.tax_21_purchase + self.tax_perc_vat)
        self._manual_perception(1, 54.32)

        move = self._close(1)

        self.assertEqual(self._balance(move, self.account_perc_vat), -84.32)
        self.assertEqual(self._balance(move, self.account_free), 84.32)

    def test_manual_perception_only_with_perceptions_scope(self):
        self._bill(1, 1000.0, self.tax_21_purchase)
        self._manual_perception(1, 54.32)

        move = self._close(1, scope="vat")

        self.assertFalse(
            move.line_ids.filtered(
                lambda x: x.account_id in (self.account_perc_vat | self.account_free)
            )
        )

    def test_two_balances_in_favor(self):
        """Saldo técnico y libre disponibilidad van en cuentas distintas."""
        self._bill(1, 1000.0, self.tax_21_purchase + self.tax_perc_vat)

        move = self._close(1)

        self.assertEqual(self._balance(move, self.account_technical), 210.0)
        self.assertEqual(self._balance(move, self.account_free), 30.0)
        self.assertFalse(move.line_ids.filtered(lambda x: x.account_id == self.account_payable))

    def test_payable_uses_technical_then_free_balance(self):
        """Enero deja 210 de saldo técnico y 30 de libre disponibilidad.
        Febrero vende 2000 (débito 420) y suma 10 de percepción: se consume el
        saldo técnico (210), la libre disponibilidad (40) y quedan 170 a pagar."""
        self._bill(1, 1000.0, self.tax_21_purchase + self.tax_perc_vat)
        self._close(1, post=True)
        self._sale(2, 2000.0)
        self._manual_perception(2, 10.0)

        move = self._close(2)

        self.assertEqual(self._balance(move, self.account_technical), -210.0)
        self.assertEqual(self._balance(move, self.account_free), -30.0)
        self.assertEqual(self._balance(move, self.account_perc_vat), -10.0)
        self.assertEqual(self._balance(move, self.account_payable), -170.0)

    def _ledger(self, month):
        """Libro IVA del mismo período: al crearse toma el asiento de cierre."""
        date_from = self._date(month).replace(day=1)
        return self.env["account.vat.ledger"].create(
            {
                "type": "sale",
                "date_from": date_from,
                "date_to": date_from.replace(day=28),
                "journal_ids": [Command.set(self.sale_journal.ids)],
                "first_page": 1,
            }
        )

    def test_payable_only_line_is_a_debt(self):
        """La línea del saldo técnico (cuenta a cobrar) no se ofrece para pagar."""
        self._bill(1, 1000.0, self.tax_21_purchase)
        self._close(1, post=True)
        with self.subTest("saldo a favor: sin deuda"):
            self.assertEqual(self._ledger(1).tax_closing_payment_state, "nothing")
        self._sale(2, 2000.0)
        self._close(2, post=True)

        ledger = self._ledger(2)

        self.assertEqual(ledger.tax_closing_payment_state, "to_pay")
        self.assertEqual(ledger._get_tax_closing_open_lines().account_id, self.account_payable)

    def test_technical_balance_is_carried_over(self):
        """Lo que sobra del saldo técnico se sigue arrastrando."""
        self._bill(1, 1000.0, self.tax_21_purchase)
        self._close(1, post=True)
        self._sale(2, 500.0)

        move = self._close(2)

        self.assertEqual(self._balance(move, self.account_technical), -105.0)
        self.assertFalse(move.line_ids.filtered(lambda x: x.account_id == self.account_payable))

    def test_draft_previous_closing_blocks(self):
        self._bill(1, 1000.0, self.tax_21_purchase)
        previous = self._close(1)
        self.assertEqual(previous.state, "draft")
        self._sale(2, 500.0)

        wizard = self._wizard(2)

        self.assertTrue(wizard.draft_closing_warning)
        with self.assertRaisesRegex(ValidationError, "borrador"):
            wizard.action_generate()

    def test_include_draft_closings(self):
        self._bill(1, 1000.0, self.tax_21_purchase + self.tax_perc_vat)
        self._close(1)
        self._sale(2, 2000.0)

        move = self._close(2, include_draft_closings=True)

        self.assertEqual(self._balance(move, self.account_technical), -210.0)
        self.assertEqual(self._balance(move, self.account_free), -30.0)
        self.assertEqual(self._balance(move, self.account_payable), -180.0)

    def test_without_carryover_draft_closings_do_not_block(self):
        self._bill(1, 1000.0, self.tax_21_purchase)
        self._close(1)
        self._bill(2, 1000.0, self.tax_21_purchase)

        move = self._close(2, carryover_favor=False)

        self.assertEqual(self._balance(move, self.account_technical), 210.0)
