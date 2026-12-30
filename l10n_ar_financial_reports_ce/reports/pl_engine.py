# -*- coding: utf-8 -*-
# Lógica de cálculo de los reportes estructurados. Python puro (sin Odoo)
# para poder probarla aislada.

import ast
from datetime import date, timedelta

# Tope de períodos comparados, por si el rango base es de pocos días.
MAX_PREVIOUS_PERIODS = 60


def _first_of_month(day, months):
    """Primer día del mes que está `months` meses después (o antes)."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


def previous_periods(date_from, date_to, count=None, not_before=None):
    """Períodos anteriores y contiguos a un rango, del mismo largo, del más
    reciente al más antiguo.

    Un rango de meses completos retrocede por meses (marzo -> febrero, un
    trimestre -> el trimestre anterior); cualquier otro, por días.

    :param count: cuántos devolver ("N períodos anteriores").
    :param not_before: no devolver períodos que empiecen antes de esa fecha
        ("año a la fecha": los anteriores dentro del mismo ejercicio).
    """
    limit = MAX_PREVIOUS_PERIODS if count is None \
        else min(max(count, 0), MAX_PREVIOUS_PERIODS)
    one_day = timedelta(days=1)
    whole_months = date_from.day == 1 and (date_to + one_day).day == 1
    months = (date_to.year - date_from.year) * 12 \
        + (date_to.month - date_from.month) + 1
    span = (date_to - date_from).days + 1
    periods = []
    for i in range(1, limit + 1):
        if whole_months:
            start = _first_of_month(date_from, -months * i)
            end = _first_of_month(date_from, -months * (i - 1)) - one_day
        else:
            end = date_from - timedelta(days=span * (i - 1) + 1)
            start = end - timedelta(days=span - 1)
        if not_before and start < not_before:
            break
        periods.append((start, end))
    return periods


def formula_names(expression):
    """Nombres referenciados por una fórmula. Vacío si no se puede parsear
    (el error aparece después, al evaluarla)."""
    try:
        tree = ast.parse((expression or '').strip(), mode='eval')
    except (SyntaxError, ValueError):
        return set()
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def evaluate_formulas(formulas, values_by_code, keys, evaluate, rounders):
    """Evalúa las líneas fórmula en orden de dependencias, como los reportes
    de Enterprise: una fórmula puede usar líneas que están más arriba o más
    abajo (ej. un total que encabeza su sección).

    :param formulas: {code: expresión}
    :param values_by_code: {code: {col_key: valor}} de las líneas que no son
        fórmula. No se modifica.
    :param keys: claves de columna a calcular.
    :param evaluate: callable(expresión, scope) -> número.
    :param rounders: {code: callable(valor) -> valor redondeado}
    :returns: {code: {col_key: valor | None}}. None = sin resultado (división
        por cero, código inexistente, referencia circular o error de
        sintaxis). Quien depende de una celda sin resultado la toma como 0.
    """
    known = {
        code: {key: (vals.get(key) or 0.0) for key in keys}
        for code, vals in values_by_code.items()
    }
    results = {}
    pending = dict(formulas)
    depends = {
        code: formula_names(expr) & set(formulas)
        for code, expr in formulas.items()
    }
    while pending:
        ready = [code for code in pending
                 if not (depends[code] & set(pending))]
        if not ready:
            # Referencia circular: lo que queda no se puede calcular. Las
            # que solo dependen del ciclo también quedan sin resultado.
            for code in pending:
                results[code] = {key: None for key in keys}
            break
        for code in ready:
            expression = pending.pop(code)
            row = {}
            for key in keys:
                scope = {name: vals[key] for name, vals in known.items()}
                try:
                    raw = float(evaluate(expression or '0', scope))
                    row[key] = rounders[code](raw)
                except Exception:
                    row[key] = None
            results[code] = row
            known[code] = {key: (row[key] or 0.0) for key in keys}
    return results


def matching_lines(rules, code, account_id, tag_ids):
    """Líneas que toman una cuenta: la primera (por secuencia) que coincide
    **en cada modo de saldo**.

    Dos líneas con el mismo modo no pueden contar la misma cuenta (evita
    duplicar importes). Con modos distintos sí: en la Hoja de balance,
    "Resultados no asignados" (anterior al ejercicio) y "Resultado del
    ejercicio" (del ejercicio) usan las mismas cuentas 4 y 5.

    :param rules: iterable ordenado de dicts con las claves id, mode,
        prefixes, account_ids y tag_ids.
    """
    claimed = set()
    result = []
    for rule in rules:
        if rule['mode'] in claimed:
            continue
        # Unión de criterios: prefijo, cuenta puntual o etiqueta.
        if (any(code.startswith(prefix) for prefix in rule['prefixes'])
                or account_id in rule['account_ids']
                or rule['tag_ids'] & tag_ids):
            claimed.add(rule['mode'])
            result.append(rule['id'])
    return result


def top_level_ids(chains):
    """Ids que no tienen ningún superior dentro de la misma selección.

    Cada empresa se consulta junto con sus sucursales (child_of): si además
    se recorriera una sucursal seleccionada, sus asientos se sumarían de
    nuevo.

    :param chains: {id: ids de la empresa y de todos sus superiores}
    """
    selected = set(chains)
    return {
        company_id for company_id, chain in chains.items()
        if not (set(chain) - {company_id}) & selected
    }


def total_specs(period_count, analytic_ids):
    """Columnas del Total que suma los períodos comparados.

    :returns: {clave_total: [claves de columna que suma]}. Sin analíticas,
        una sola ('pt'); con ellas, una por cuenta y la del total ('pt_t').
    """
    if not analytic_ids:
        return {'pt': ['p%d' % i for i in range(period_count)]}
    suffixes = ['_a%d' % a for a in analytic_ids] + ['_t']
    return {
        'pt' + suffix: ['p%d%s' % (i, suffix) for i in range(period_count)]
        for suffix in suffixes
    }


def share_of_base(value, base):
    """% que representa un importe sobre la línea base (ej. ventas).

    Conserva el signo con el que se muestra el importe: un gasto en negativo
    da un porcentaje negativo. None si no hay importe o la base es cero.
    """
    if value is None or base is None or abs(base) < 0.005:
        return None
    return round(value / base * 100.0, 4)


# Estructura "Estado de Resultados (AR)" que se distribuía antes: los
# prefijos 5.1.x no coinciden con el plan argentino de Odoo, donde los gastos
# comerciales son 5.2, los administrativos 5.3, etc.
# {código de línea: (prefijos anteriores, prefijos corregidos)}
AR_PREFIXES = {
    'VN': ('4.1', '4.1'),
    'CV': ('5.1.1', '5.1'),
    'GC': ('5.1.2', '5.2'),
    'GA': ('5.1.3', '5.3'),
    'OG': ('5.1.4', '5.4,5.5'),
    'RF': ('5.1.5', '5.6'),
    'OI': ('4.2', '4.2'),
}


def ar_prefix_updates(current):
    """Prefijos a corregir en una estructura AR que nadie modificó.

    :param current: {código de línea: prefijos actuales}
    :returns: {código: prefijos nuevos}. Vacío si falta alguna línea o si
        alguna fue modificada: en ese caso no se toca nada.
    """
    untouched = all(
        (current.get(code) or '') == old
        for code, (old, _new) in AR_PREFIXES.items())
    if not untouched:
        return {}
    return {
        code: new for code, (old, new) in AR_PREFIXES.items() if old != new
    }


def selected_share(parts, plan_of):
    """Fracción (0 a 1) de un apunte asignada a las cuentas analíticas
    elegidas, para el Total de las subcolumnas.

    Cada plan analítico reparte el apunte completo por su cuenta: si se
    eligen cuentas de dos planes y el apunte está 100 % en cada una, cuenta
    una sola vez. Por eso se suma dentro de cada plan y se toma el plan que
    más cubre, sin pasar del 100 %.

    :param parts: iterable de (ids de la clave de analytic_distribution, %).
        Una clave puede combinar cuentas de varios planes.
    :param plan_of: {id de cuenta elegida: id de su plan}
    """
    per_plan = {}
    for ids, percentage in parts:
        for plan in {plan_of[i] for i in ids if i in plan_of}:
            per_plan[plan] = per_plan.get(plan, 0.0) + (percentage or 0.0)
    return min(max(per_plan.values(), default=0.0), 100.0) / 100.0


def pick_structure(candidates, company_chain):
    """Estructura por defecto para una empresa.

    :param candidates: lista ordenada de (id, set de company_ids). Un set
        vacío significa "todas las empresas".
    :param company_chain: ids desde la empresa activa hasta su raíz.
    :returns: la asignada a la empresa más cercana de la cadena; si no hay,
        la primera sin empresas asignadas; si tampoco, False.
    """
    for company_id in company_chain:
        for structure_id, company_ids in candidates:
            if company_id in company_ids:
                return structure_id
    for structure_id, company_ids in candidates:
        if not company_ids:
            return structure_id
    return False
