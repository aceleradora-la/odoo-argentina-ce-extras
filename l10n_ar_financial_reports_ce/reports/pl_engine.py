# -*- coding: utf-8 -*-
# Lógica de cálculo de los reportes estructurados. Python puro (sin Odoo)
# para poder probarla aislada.

import ast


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
