# -*- coding: utf-8 -*-
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestReportPreferences(TransactionCase):
    """Cada reporte abre como lo dejó el usuario la última vez."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Wizard = cls.env['l10n_ar.financial.report.wizard']

    def _open(self, report_type):
        return self.Wizard.with_context(
            default_report_type=report_type).create({})

    def test_profit_and_loss_opens_year_to_date(self):
        wizard = self._open('profit_loss')
        self.assertEqual(wizard.comparison_mode, 'ytd')
        self.assertEqual(wizard.period_order, 'asc')
        # Mes a mes desde el inicio del ejercicio hasta el mes elegido.
        fy_start = wizard._main_company().compute_fiscalyear_dates(
            wizard.date_to)['date_from']
        periods = wizard._pl_periods()
        self.assertEqual(periods[0][1], fy_start)
        self.assertEqual(periods[-1][1:], (wizard.date_from, wizard.date_to))
        # La Hoja de balance sigue abriendo sin comparación.
        self.assertEqual(self._open('balance_sheet').comparison_mode, 'none')

    def test_filters_are_remembered(self):
        wizard = self._open('aged_receivable')
        wizard.update_filters({
            'period_length': 45, 'based_on': 'date', 'target_move': 'all'})
        again = self._open('aged_receivable')
        self.assertEqual(again.period_length, 45)
        self.assertEqual(again.based_on, 'date')
        self.assertEqual(again.target_move, 'all')
        # Cada reporte recuerda lo suyo.
        self.assertEqual(self._open('aged_payable').period_length, 30)

    def test_period_is_remembered_by_kind_not_by_date(self):
        wizard = self._open('general_ledger')
        wizard.update_filters({
            'date_from': '2020-02-01', 'date_to': '2020-02-29'})
        # Un mes: la próxima vez abre el mes en curso, no febrero de 2020.
        again = self._open('general_ledger')
        current_month = (again.date_from, again.date_to)
        self.assertEqual(again.date_from.day, 1)
        self.assertEqual(
            (again.date_from.year, again.date_from.month),
            (again.date_to.year, again.date_to.month))
        self.assertNotEqual(again.date_from.year, 2020)
        # Fechas personalizadas: no se recuerdan ni pisan lo recordado.
        again.update_filters({
            'date_from': '2020-02-05', 'date_to': '2020-02-20'})
        third = self._open('general_ledger')
        self.assertEqual((third.date_from, third.date_to), current_month)

    def test_hidden_columns_are_remembered(self):
        wizard = self._open('partner_ledger')
        wizard.set_hidden_columns('journal,matching')
        header = self._open('partner_ledger').get_report_data()['header']
        self.assertEqual(header['hidden_column_keys'], 'journal,matching')

    def test_reset_goes_back_to_defaults(self):
        wizard = self._open('aged_receivable')
        wizard.update_filters({'period_length': 45})
        wizard.reset_filters()
        self.assertEqual(wizard.period_length, 30)
        self.assertEqual(self._open('aged_receivable').period_length, 30)

    def test_each_user_remembers_their_own(self):
        wizard = self._open('aged_receivable')
        wizard.update_filters({'period_length': 45})
        Users = self.env['res.users']
        # El campo de grupos cambió de nombre en Odoo 19.
        groups_field = 'group_ids' if 'group_ids' in Users._fields \
            else 'groups_id'
        other = Users.create({
            'name': 'Otro usuario de reportes',
            'login': 'arfr_other_user',
            groups_field: [(6, 0, [
                self.env.ref('account.group_account_manager').id])],
        })
        theirs = self.Wizard.with_user(other).with_context(
            default_report_type='aged_receivable').create({})
        self.assertEqual(theirs.period_length, 30)
