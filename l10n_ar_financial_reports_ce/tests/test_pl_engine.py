# -*- coding: utf-8 -*-
from datetime import date

from odoo.tests.common import BaseCase, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.l10n_ar_financial_reports_ce.reports.pl_engine import (
    AR_PREFIXES,
    ar_prefix_updates,
    share_of_base,
    total_specs,
    evaluate_formulas,
    matching_lines,
    pick_structure,
    previous_periods,
    selected_share,
    top_level_ids,
)


def _evaluate(expression, scope):
    # Misma llamada que el wizard: la firma de safe_eval cambió en 19.
    return safe_eval(expression, scope)


def _money(value):
    return round(value, 2)


def _ratio(value):
    return round(value, 4)


def _rule(line_id, mode, prefixes=(), accounts=(), tags=()):
    return {'id': line_id, 'mode': mode, 'prefixes': list(prefixes),
            'account_ids': set(accounts), 'tag_ids': set(tags)}


@tagged('post_install', '-at_install')
class TestPlEngine(BaseCase):

    def _run(self, formulas, values, ratios=()):
        rounders = {code: _ratio if code in ratios else _money
                    for code in formulas}
        return evaluate_formulas(
            formulas, values, ['p0', 'p1'], _evaluate, rounders)

    def test_total_above_its_lines(self):
        results = self._run(
            {'ING': 'ALO + AYB', 'GOI': 'ING + COS'},
            {'ALO': {'p0': 600.0, 'p1': 100.0},
             'AYB': {'p0': 400.0, 'p1': 50.0},
             'COS': {'p0': -300.0, 'p1': -150.0}})
        self.assertEqual(results['ING'], {'p0': 1000.0, 'p1': 150.0})
        self.assertEqual(results['GOI'], {'p0': 700.0, 'p1': 0.0})

    def test_percentage_uses_a_formula_defined_later(self):
        results = self._run(
            {'PORC': 'GOP / ING * 100', 'GOP': 'ING + GAS'},
            {'ING': {'p0': 3.0, 'p1': 0.0}, 'GAS': {'p0': -1.0, 'p1': -5.0}},
            ratios=('PORC',))
        self.assertEqual(results['PORC']['p0'], 66.6667)
        # División por cero: sin resultado, no un error.
        self.assertIsNone(results['PORC']['p1'])
        self.assertEqual(results['GOP']['p1'], -5.0)

    def test_cycle_and_unknown_code_leave_cells_empty(self):
        results = self._run(
            {'A': 'B + 1', 'B': 'A + 1', 'C': 'NOEXISTE + 1',
             'D': 'X * 2', 'E': 'C + X', 'F': 'X +'},
            {'X': {'p0': 10.0, 'p1': 10.0}})
        for code in ('A', 'B', 'C', 'F'):
            self.assertIsNone(results[code]['p0'], code)
        self.assertEqual(results['D']['p0'], 20.0)
        # Quien depende de una celda vacía la toma como cero.
        self.assertEqual(results['E']['p0'], 10.0)

    def test_values_are_not_modified(self):
        values = {'X': {'p0': 1.0, 'p1': None}}
        results = self._run({'Y': 'X + 1'}, values)
        self.assertEqual(values, {'X': {'p0': 1.0, 'p1': None}})
        self.assertEqual(results['Y'], {'p0': 2.0, 'p1': 1.0})

    def test_same_mode_first_line_wins(self):
        rules = [_rule(1, 'period', prefixes=['5.01']),
                 _rule(2, 'period', tags=[7])]
        self.assertEqual(matching_lines(rules, '5.01.101', 1, {7}), [1])
        self.assertEqual(matching_lines(rules, '4.01.101', 1, {7}), [2])
        self.assertEqual(matching_lines(rules, '4.01.101', 1, set()), [])

    def test_different_modes_share_accounts(self):
        rules = [_rule(1, 'cumulative', prefixes=['1']),
                 _rule(2, 'before_fy', prefixes=['4', '5']),
                 _rule(3, 'fy', prefixes=['4', '5'])]
        self.assertEqual(matching_lines(rules, '4.01.101', 9, set()), [2, 3])

    def test_total_columns(self):
        self.assertEqual(total_specs(3, []), {'pt': ['p0', 'p1', 'p2']})
        self.assertEqual(total_specs(2, [7]), {
            'pt_a7': ['p0_a7', 'p1_a7'], 'pt_t': ['p0_t', 'p1_t']})

    def test_share_of_base(self):
        self.assertEqual(share_of_base(-250.0, 1000.0), -25.0)
        self.assertEqual(share_of_base(1000.0, 1000.0), 100.0)
        self.assertEqual(share_of_base(0.0, 1000.0), 0.0)
        self.assertIsNone(share_of_base(10.0, 0.0))
        self.assertIsNone(share_of_base(None, 1000.0))

    def test_default_structure_is_fixed_only_if_untouched(self):
        old = {code: pair[0] for code, pair in AR_PREFIXES.items()}
        self.assertEqual(ar_prefix_updates(old), {
            'CV': '5.1', 'GC': '5.2', 'GA': '5.3',
            'OG': '5.4,5.5', 'RF': '5.6'})
        self.assertEqual(ar_prefix_updates(dict(old, VN='4.01')), {})
        self.assertEqual(ar_prefix_updates({'VN': '4.1'}), {})

    def test_total_of_the_selected_analytics(self):
        # Elegidas: 1 y 2 (plan 10) y 3 (plan 20).
        plan_of = {1: 10, 2: 10, 3: 20}
        self.assertEqual(selected_share([], plan_of), 0.0)
        self.assertEqual(selected_share([([9], 100.0)], plan_of), 0.0)
        # Solo la parte asignada a las elegidas.
        self.assertEqual(
            selected_share([([1], 30.0), ([9], 70.0)], plan_of), 0.3)
        self.assertEqual(
            selected_share([([1], 30.0), ([2], 50.0)], plan_of), 0.8)
        # 100 % en una cuenta de cada plan: cuenta una vez.
        self.assertEqual(
            selected_share([([1], 100.0), ([3], 100.0)], plan_of), 1.0)
        # Clave que combina dos planes.
        self.assertEqual(selected_share([([1, 3], 40.0)], plan_of), 0.4)

    def test_branches_are_not_walked_twice(self):
        # 1 es raíz de 5, y 5 de 38; 71 es otra raíz.
        chains = {1: [1], 5: [1, 5], 38: [1, 5, 38], 71: [71]}
        self.assertEqual(top_level_ids(chains), {1, 71})
        # Sin la raíz seleccionada, manda el superior que sí está.
        self.assertEqual(
            top_level_ids({5: [1, 5], 38: [1, 5, 38], 3: [1, 2, 3]}), {5, 3})

    def test_structure_of_the_closest_company(self):
        candidates = [(10, set()), (20, {1}), (30, {5})]
        # cadena: empresa activa -> raíz
        self.assertEqual(pick_structure(candidates, [38, 35, 5, 1]), 30)
        self.assertEqual(pick_structure(candidates, [3, 2, 1]), 20)
        self.assertEqual(pick_structure(candidates, [71]), 10)
        self.assertFalse(pick_structure([(20, {1})], [71]))

    def test_previous_periods(self):
        # Meses completos: retrocede por meses, también cruzando de año.
        self.assertEqual(
            previous_periods(date(2026, 1, 1), date(2026, 1, 31), count=2),
            [(date(2025, 12, 1), date(2025, 12, 31)),
             (date(2025, 11, 1), date(2025, 11, 30))])
        # Un trimestre retrocede por trimestres.
        self.assertEqual(
            previous_periods(date(2026, 7, 1), date(2026, 9, 30), count=1),
            [(date(2026, 4, 1), date(2026, 6, 30))])
        # Cualquier otro rango, por días.
        self.assertEqual(
            previous_periods(date(2026, 3, 5), date(2026, 3, 14), count=1),
            [(date(2026, 2, 23), date(2026, 3, 4))])
        self.assertEqual(
            previous_periods(date(2026, 3, 1), date(2026, 3, 31), count=0),
            [])

    def test_year_to_date_periods(self):
        # Diciembre: los once meses anteriores del ejercicio.
        periods = previous_periods(
            date(2026, 12, 1), date(2026, 12, 31),
            not_before=date(2026, 1, 1))
        self.assertEqual(len(periods), 11)
        self.assertEqual(periods[-1], (date(2026, 1, 1), date(2026, 1, 31)))
        # El primer mes del ejercicio no tiene anteriores.
        self.assertEqual(previous_periods(
            date(2026, 1, 1), date(2026, 1, 31),
            not_before=date(2026, 1, 1)), [])
        # Ejercicio que empieza en julio.
        self.assertEqual(
            [start for start, _end in previous_periods(
                date(2026, 9, 1), date(2026, 9, 30),
                not_before=date(2026, 7, 1))],
            [date(2026, 8, 1), date(2026, 7, 1)])
        # Un período que ya es el ejercicio entero.
        self.assertEqual(previous_periods(
            date(2026, 1, 1), date(2026, 12, 31),
            not_before=date(2026, 1, 1)), [])
