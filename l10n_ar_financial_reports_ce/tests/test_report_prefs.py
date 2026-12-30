# -*- coding: utf-8 -*-
from datetime import date

from odoo.tests.common import BaseCase, tagged

from odoo.addons.l10n_ar_financial_reports_ce.reports.report_prefs import (
    clean_column_keys,
    clean_ids,
    clean_simple_values,
    merge_snapshot,
    period_kind,
    period_range,
)

FY_2026 = (date(2026, 1, 1), date(2026, 12, 31))
FY_JULY = (date(2026, 7, 1), date(2027, 6, 30))
SELECTIONS = {
    'target_move': ('posted', 'all'),
    'comparison_mode': ('none', 'ytd', 'previous_period', 'same_last_year',
                        'custom'),
    'period_order': ('desc', 'asc'),
    'based_on': ('date_maturity', 'date'),
    'account_type_filter': ('both', 'receivable', 'payable'),
}


@tagged('post_install', '-at_install')
class TestReportPrefs(BaseCase):

    def test_period_kind(self):
        self.assertEqual(
            period_kind(date(2026, 3, 1), date(2026, 3, 31), FY_2026), 'month')
        self.assertEqual(
            period_kind(date(2026, 10, 1), date(2026, 12, 31), FY_2026),
            'quarter')
        self.assertEqual(
            period_kind(date(2026, 1, 1), date(2026, 12, 31), FY_2026),
            'fiscal_year')
        self.assertEqual(
            period_kind(date(2026, 7, 1), date(2027, 6, 30), FY_JULY),
            'fiscal_year')
        # Año calendario con un ejercicio que no coincide con él.
        self.assertEqual(
            period_kind(date(2026, 1, 1), date(2026, 12, 31),
                        (date(2025, 7, 1), date(2026, 6, 30))),
            'calendar_year')
        self.assertEqual(
            period_kind(date(2026, 3, 5), date(2026, 3, 31), FY_2026),
            'custom')
        self.assertEqual(
            period_kind(date(2026, 3, 1), date(2026, 4, 30), FY_2026),
            'custom')
        self.assertEqual(period_kind(False, False, FY_2026), 'custom')

    def test_period_range_is_the_current_one(self):
        today = date(2026, 12, 30)
        self.assertEqual(period_range('month', today, FY_2026),
                         (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(period_range('quarter', today, FY_2026),
                         (date(2026, 10, 1), date(2026, 12, 31)))
        self.assertEqual(period_range('fiscal_year', today, FY_JULY), FY_JULY)
        self.assertEqual(period_range('calendar_year', today, FY_JULY),
                         (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertIsNone(period_range('custom', today, FY_2026))
        self.assertIsNone(period_range(None, today, FY_2026))

    def test_custom_choices_do_not_replace_what_was_remembered(self):
        saved = {'period_kind': 'quarter',
                 'comparison_mode': 'previous_period',
                 'comparison_periods': 12}
        merged = merge_snapshot(saved, {
            'period_kind': 'custom', 'comparison_mode': 'custom',
            'comparison_periods': 1, 'show_variation': True})
        self.assertEqual(merged, {
            'period_kind': 'quarter', 'comparison_mode': 'previous_period',
            'comparison_periods': 1, 'show_variation': True})
        self.assertEqual(saved['comparison_periods'], 12)
        self.assertEqual(
            merge_snapshot(saved, {'period_kind': 'month'})['period_kind'],
            'month')

    def test_only_valid_values_come_back(self):
        self.assertEqual(
            clean_simple_values('profit_loss', {
                'target_move': 'all', 'comparison_mode': 'ytd',
                'comparison_periods': 999, 'period_order': 'gone',
                'show_variation': 'yes', 'show_details': False,
                'period_length': 45, 'unknown': 1,
            }, SELECTIONS),
            {'target_move': 'all', 'show_details': False,
             'comparison_mode': 'ytd', 'comparison_periods': 60})
        self.assertEqual(
            clean_simple_values(
                'profit_loss', {'comparison_mode': 'custom'}, SELECTIONS), {})
        self.assertEqual(
            clean_simple_values('aged_payable', {
                'period_length': 0, 'based_on': 'date',
                'comparison_mode': 'ytd'}, SELECTIONS),
            {'period_length': 1, 'based_on': 'date'})
        self.assertEqual(
            clean_simple_values(
                'aged_payable', {'period_length': True}, SELECTIONS), {})
        self.assertEqual(clean_simple_values('general_ledger', None, {}), {})

    def test_ids_and_columns(self):
        self.assertEqual(clean_ids([1, '2', True, 3, None]), [1, 3])
        self.assertEqual(clean_ids('1,2'), [])
        columns = ['journal', 'account', 'matching']
        self.assertEqual(
            clean_column_keys('journal,gone,matching', columns),
            'journal,matching')
        # Nunca se abre un reporte sin ninguna columna.
        self.assertEqual(
            clean_column_keys('journal,account,matching', columns), '')
        self.assertEqual(clean_column_keys(None, columns), '')
