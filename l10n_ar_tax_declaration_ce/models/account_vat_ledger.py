import inspect

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# Códigos de IVA de l10n_ar que no son una alícuota: no corresponde (0),
# no gravado (1) y exento (2).
NOT_TAXABLE_VAT_CODES = ("0", "1", "2")

# Diferencia relativa máxima entre la cotización guardada en la factura y la
# que surge del asiento para considerar que son la misma (ver reginfo_rate).
RATE_TOLERANCE = 0.0001


def reginfo_rate(invoice_currency_rate, total_currency, total_company):
    """Pesos por unidad de moneda extranjera, para el campo 18 del TXT.

    Desde Odoo 18 `invoice_currency_rate` es la inversa de lo que pide ARCA
    (unidades de moneda extranjera por peso), así que se invierte.

    Si esa cotización no explica el total en pesos del asiento, manda el
    asiento: es lo que quedó registrado contablemente. Pasa en comprobantes
    anteriores a una migración de versión, donde el campo se recalculó con la
    cotización de la tabla y dejó de coincidir con la que se usó al validar.
    """
    total_currency = abs(total_currency or 0.0)
    total_company = abs(total_company or 0.0)
    rate = 1.0 / invoice_currency_rate if invoice_currency_rate else 0.0
    if total_currency and total_company:
        tolerance = max(1.0, total_company * RATE_TOLERANCE)
        if not rate or abs(total_currency * rate - total_company) > tolerance:
            rate = total_company / total_currency
    return round(rate, 6) or 1.0


class AccountVatLedger(models.Model):
    """Extensión del Libro IVA de ingadhoc (l10n_ar_reports) con:

    * Export "IVA Simple (ZIP)" reutilizando la lógica ya probada del wizard
      de l10n_ar_account_reports (mismos CSVs que se suben al portal).
    * Asiento de Cierre de Impuestos del período, vía wizard precargado con
      el período/compañía del ledger, con trazabilidad del asiento generado.
    """

    _inherit = "account.vat.ledger"

    # Títulos en inglés que ingadhoc sella en el campo `name` al crear el Libro.
    _TITLE_TRANSLATIONS = {
        "Purchases VAT Ledger": "Libro IVA Compras",
        "Purchase VAT Ledger": "Libro IVA Compras",
        "Sales VAT Ledger": "Libro IVA Ventas",
        "Sale VAT Ledger": "Libro IVA Ventas",
    }

    def _l10n_ar_translate_title(self, name):
        """Pasa a español el título en inglés que sella el módulo base."""
        if not name:
            return name
        for en, es in self._TITLE_TRANSLATIONS.items():
            name = name.replace(en, es)
        return name

    @api.model
    def default_get(self, fields_list):
        # También traducimos el nombre propuesto en el formulario (antes de guardar).
        res = super().default_get(fields_list)
        if res.get("name"):
            res["name"] = self._l10n_ar_translate_title(res["name"])
        return res

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records:
            # Título en español (el campo se arma en código, no es traducible vía .po).
            new_name = rec._l10n_ar_translate_title(rec.name)
            if new_name != rec.name:
                rec.name = new_name
            # Vinculación con un asiento de cierre del MISMO período ya generado
            # (ej. el cierre se hizo desde Compras y ahora se crea el Libro de Ventas).
            if not rec.tax_closing_move_id and rec.date_from and rec.date_to:
                move = self.env["account.move"].search(
                    [
                        ("company_id", "=", rec.company_id.id),
                        ("l10n_ar_tax_closing_date_from", "=", rec.date_from),
                        ("l10n_ar_tax_closing_date_to", "=", rec.date_to),
                        ("state", "!=", "cancel"),
                    ],
                    limit=1,
                )
                if move:
                    rec.tax_closing_move_id = move
        return records

    company_id = fields.Many2one(
        "res.company",
        # l10n_ar_reports (ingadhoc) define el default con
        # res.company._company_default_get(), API eliminada del core de Odoo
        # hace varias versiones; su port a 19 la mantiene y el form del Libro
        # IVA explota con AttributeError al calcular defaults. Redefinimos
        # únicamente el default (el resto de atributos se hereda igual).
        default=lambda self: self.env.company,
    )

    iva_simple_file = fields.Binary(
        string="Archivo IVA Simple (ZIP)",
        readonly=True,
        copy=False,
    )
    iva_simple_filename = fields.Char(
        string="Nombre archivo IVA Simple",
        readonly=True,
        copy=False,
    )
    tax_closing_move_id = fields.Many2one(
        "account.move",
        string="Asiento de cierre",
        readonly=True,
        copy=False,
        check_company=True,
        help="Asiento de cierre de impuestos generado desde este libro.",
    )

    tax_closing_payment_state = fields.Selection(
        [
            ("draft", "Asiento borrador"),
            ("to_pay", "A pagar"),
            ("paid", "Pagado"),
            ("nothing", "Sin deuda"),
        ],
        string="Estado de pago del cierre",
        compute="_compute_tax_closing_payment_state",
        help="Estado del circuito de pago del asiento de cierre: a pagar cuando "
        "hay líneas por pagar/cobrar sin conciliar, pagado cuando todas están "
        "conciliadas, sin deuda si la contrapartida no es una cuenta por pagar/cobrar.",
    )

    @api.depends(
        "tax_closing_move_id.state",
        "tax_closing_move_id.line_ids.reconciled",
    )
    def _compute_tax_closing_payment_state(self):
        for rec in self:
            move = rec.tax_closing_move_id
            if not move:
                rec.tax_closing_payment_state = False
            elif move.state != "posted":
                rec.tax_closing_payment_state = "draft"
            else:
                open_lines = rec._get_tax_closing_open_lines()
                if open_lines:
                    rec.tax_closing_payment_state = "to_pay"
                elif rec._get_tax_closing_debt_lines():
                    rec.tax_closing_payment_state = "paid"
                else:
                    rec.tax_closing_payment_state = "nothing"

    def _get_tax_closing_debt_lines(self):
        """Líneas del cierre que se cancelan con un pago o cobro. La cuenta de
        saldo técnico puede ser "a cobrar", pero sus movimientos (sin partner)
        son arrastre del saldo a favor y no una deuda."""
        self.ensure_one()
        return self.tax_closing_move_id.line_ids.filtered(
            lambda r: r.account_id.account_type == "liability_payable"
            or (r.account_id.account_type == "asset_receivable" and r.partner_id)
        )

    def _get_tax_closing_open_lines(self):
        self.ensure_one()
        return self._get_tax_closing_debt_lines().filtered(lambda r: not r.reconciled)

    def action_pay_tax_closing(self):
        """Abre el wizard de pago imputado contra la deuda del asiento de cierre.
        Mismo patrón que action_pay_tax_settlement de l10n_ar_account_tax_settlement."""
        self.ensure_one()
        move = self.tax_closing_move_id
        if not move or move.state != "posted":
            raise ValidationError(_("El asiento de cierre debe estar publicado para poder pagarlo."))

        open_lines = self._get_tax_closing_open_lines()
        if not open_lines:
            raise ValidationError(
                _(
                    "El asiento de cierre no tiene líneas por pagar sin conciliar. "
                    "Verifique que la contrapartida use una cuenta de tipo "
                    "'A pagar' / 'A cobrar' con un partner asignado."
                )
            )

        partner = open_lines.mapped("partner_id")
        if len(partner) != 1:
            raise ValidationError(
                _("Las líneas a pagar del cierre deben tener un único partner (organismo recaudador).")
            )

        account_types = set(open_lines.mapped("account_id.account_type"))
        if account_types == {"liability_payable"}:
            partner_type, payment_type = "supplier", "outbound"
        elif account_types == {"asset_receivable"}:
            partner_type, payment_type = "customer", "inbound"
        else:
            raise ValidationError(
                _("Las líneas a pagar mezclan cuentas por cobrar y por pagar; no es posible un único pago.")
            )

        # account_payment_pro popula `to_pay_move_line_ids` con un compute que corre
        # con `pay_now` en contexto; active_model/active_ids lo restringen a estas líneas.
        return {
            "name": _("Registrar Pago"),
            "view_mode": "form",
            "res_model": "account.payment",
            "target": "current",
            "type": "ir.actions.act_window",
            "context": {
                "default_partner_id": partner.id,
                "default_partner_type": partner_type,
                "default_payment_type": payment_type,
                "default_company_id": self.company_id.id,
                "pay_now": True,
                "active_model": "account.move.line",
                "active_ids": open_lines.ids,
                "create": True,
                "pop_up": True,
                "force_simple": True,
            },
        }

    libro_iva_currency_mode = fields.Selection(
        [
            ("invoice_currency", "Moneda del comprobante"),
            ("company_currency", "Pesos (moneda de la compañía)"),
        ],
        string="Moneda del TXT",
        default="invoice_currency",
        help="Moneda en la que se informan los importes del TXT del Libro "
        "IVA Digital (RG 3685). Debe coincidir con la opción elegida al "
        "importar en el Portal IVA de ARCA ('Moneda y tipo de cambio'). "
        "'Moneda del comprobante' es el criterio original de la RG 3685 y "
        "es lo que informa Odoo Enterprise; 'Pesos' informa los importes en "
        "pesos tal como quedaron en el asiento contable de cada comprobante.",
    )

    def _l10n_ar_reginfo_rate(self, invoice):
        """Tipo de cambio del comprobante (Campo 18 del Vouchers_*.txt), en
        pesos por unidad de la moneda del comprobante, que es lo que pide
        ARCA (ej. 1545,500000). Ver `reginfo_rate`."""
        if invoice.currency_id == invoice.company_currency_id:
            return 1.0
        return reginfo_rate(
            invoice.invoice_currency_rate,
            invoice.amount_total_in_currency_signed,
            invoice.amount_total_signed,
        )

    def _l10n_ar_reginfo_in_pesos(self, invoice):
        """El comprobante es en moneda extranjera y el TXT se pidió en pesos."""
        return self.libro_iva_currency_mode == "company_currency" and invoice.currency_id != invoice.company_currency_id

    def _l10n_ar_reginfo_entry_sign(self, invoice):
        """Signo para pasar el `balance` de las líneas del asiento al signo
        con el que se informa el comprobante (mismo criterio que l10n_ar)."""
        sign = -1 if invoice.is_inbound() else 1
        if (
            invoice.move_type in ("out_refund", "in_refund")
            and invoice.l10n_latam_document_type_id.code in invoice._get_l10n_ar_codes_used_for_inv_and_ref()
        ):
            sign = -sign
        return sign

    def _l10n_ar_reginfo_entry_amounts(self, invoice):
        """Desglose del comprobante en pesos, tomado del asiento.

        Para el modo 'Pesos' no se convierte importe por importe: cada
        redondeo dejaría un residuo y el Portal IVA de ARCA rechaza el
        comprobante cuando el total no es la suma de sus componentes. Se leen
        los pesos que Odoo ya asentó (`balance`), que suman exacto.
        """
        sign = self._l10n_ar_reginfo_entry_sign(invoice)
        round_amount = invoice.company_currency_id.round
        profits_tax_group = (
            self.env["account.chart.template"]
            .with_company(invoice.company_id)
            .ref("tax_group_percepcion_ganancias", raise_if_not_found=False)
        ) or self.env["account.tax.group"]
        tax_lines = invoice.line_ids.filtered("tax_line_id")

        def tax_total(condition):
            lines = tax_lines.filtered(lambda line: condition(line.tax_line_id.tax_group_id))
            return round_amount(sign * sum(lines.mapped("balance")))

        def base_total(vat_code):
            lines = invoice.invoice_line_ids.filtered(
                lambda line: vat_code in line.tax_ids.mapped("tax_group_id.l10n_ar_vat_afip_code")
            )
            return round_amount(sign * sum(lines.mapped("balance")))

        return {
            "vat_amount": tax_total(lambda group: bool(group.l10n_ar_vat_afip_code)),
            "vat_exempt_base_amount": base_total("2"),
            "vat_untaxed_base_amount": base_total("1"),
            "iibb_perc_amount": tax_total(lambda group: group.l10n_ar_tribute_afip_code == "07"),
            "mun_perc_amount": tax_total(lambda group: group.l10n_ar_tribute_afip_code == "08"),
            "intern_tax_amount": tax_total(lambda group: group.l10n_ar_tribute_afip_code == "04"),
            "other_taxes_amount": tax_total(lambda group: group.l10n_ar_tribute_afip_code == "99"),
            "vat_perc_amount": tax_total(lambda group: group.l10n_ar_tribute_afip_code == "06"),
            "profits_perc_amount": tax_total(lambda group: group == profits_tax_group),
            "other_perc_amount": tax_total(
                lambda group: group.l10n_ar_tribute_afip_code == "09" and group != profits_tax_group
            ),
        }

    def _l10n_ar_reginfo_entry_vat(self, invoice):
        """{código de alícuota: (neto gravado, IVA)} en pesos, desde el asiento."""
        sign = self._l10n_ar_reginfo_entry_sign(invoice)
        round_amount = invoice.company_currency_id.round
        totals = {}
        for line in invoice.invoice_line_ids:
            for code in set(line.tax_ids.mapped("tax_group_id.l10n_ar_vat_afip_code")):
                if code and code not in NOT_TAXABLE_VAT_CODES:
                    base, tax = totals.get(code, (0.0, 0.0))
                    totals[code] = (base + sign * line.balance, tax)
        for line in invoice.line_ids.filtered("tax_line_id"):
            code = line.tax_line_id.tax_group_id.l10n_ar_vat_afip_code
            if code and code not in NOT_TAXABLE_VAT_CODES:
                base, tax = totals.get(code, (0.0, 0.0))
                totals[code] = (base, tax + sign * line.balance)
        # la alícuota 0% (código 3) informa base y nunca impuesto
        return {
            code: (round_amount(base), 0.0 if code == "3" else round_amount(tax))
            for code, (base, tax) in totals.items()
        }

    def _get_tax_row(self, invoice, base, code, tax_amount, impo=False):
        """`invoice._get_vat()` (l10n_ar) siempre devuelve BaseImp/Importe en
        la moneda del comprobante. En modo 'Pesos' se reemplazan por los
        importes en pesos del asiento (ver `_l10n_ar_reginfo_entry_vat`)."""
        if self._l10n_ar_reginfo_in_pesos(invoice):
            base, tax_amount = self._l10n_ar_reginfo_entry_vat(invoice).get(str(code), (base, tax_amount))
        return super()._get_tax_row(invoice, base, code, tax_amount, impo=impo)

    def _l10n_ar_reginfo_amounts(self, inv):
        """Monto total y desglose de impuestos del comprobante, en la moneda
        elegida por `libro_iva_currency_mode`.

        `l10n_ar_reports._get_REGINFO_CV_CBTE` (Vouchers_*.txt) informa el
        total y el desglose SIEMPRE en pesos, mientras que `_get_vat()`
        (Alicuots_*.txt) siempre está en moneda del comprobante: en moneda
        extranjera el Portal IVA de ARCA lo rechaza con "El Importe Total (X)
        no coincide con la suma de los demás montos (Y)". Acá los dos archivos
        salen en la misma moneda.

        Desde Odoo 18, `_l10n_ar_get_amounts` necesita las líneas base: sin
        ellas devuelve todo en cero (percepciones, exento, no gravado, IVA).
        """
        sign = 1 if inv.is_inbound() else -1
        if self._l10n_ar_reginfo_in_pesos(inv):
            return self._l10n_ar_reginfo_entry_amounts(inv), sign * inv.amount_total_signed

        if "base_lines" in inspect.signature(inv._l10n_ar_get_amounts).parameters:
            amounts = inv._l10n_ar_get_amounts(base_lines=inv._get_rounded_base_and_tax_lines()[0])
            # l10n_ar deja las percepciones nacionales que no son de ganancias
            # (tributo 09) bajo otra clave y nunca completa `other_perc_amount`.
            amounts["other_perc_amount"] = (
                amounts.get("other_perc_amount") or amounts.get("tribute_09_non_profit") or 0.0
            )
        else:
            # core anterior al cambio: calcula desde el asiento sin argumentos
            amounts = inv._l10n_ar_get_amounts()
        return amounts, sign * inv.amount_total_in_currency_signed

    def _get_REGINFO_CV_CBTE(self, alicuotas):
        """Override completo de l10n_ar_reports (19.0/18.0). Dos diferencias
        con el original, el resto del método está sin cambios:

        * `amounts`/`amount_total` salen de `_l10n_ar_reginfo_amounts` (según
          `libro_iva_currency_mode`) en vez de estar hardcodeados a pesos.
        * el tipo de cambio sale de `_l10n_ar_reginfo_rate` (pesos por unidad)
          en vez de `invoice_currency_rate`, que es la inversa."""
        self.ensure_one()
        res = []
        invoices = self._get_txt_invoices()
        for inv in invoices:
            # si no existe la factura en alicuotas es porque no tienen ninguna
            cant_alicuotas = len(alicuotas.get(inv))

            currency_rate = self._l10n_ar_reginfo_rate(inv)
            currency_code = inv.currency_id.l10n_ar_afip_code

            invoice_number, pos_number = self._get_pos_and_invoice_invoice_number(inv)
            doc_code, doc_number = self._get_partner_document_code_and_number(inv.partner_id)

            amounts, amount_total = self._l10n_ar_reginfo_amounts(inv)
            vat_amount = amounts["vat_amount"]
            vat_exempt_base_amount = amounts["vat_exempt_base_amount"]
            vat_untaxed_base_amount = amounts["vat_untaxed_base_amount"]
            other_taxes_amount = amounts["other_taxes_amount"]
            vat_perc_amount = amounts["vat_perc_amount"]
            iibb_perc_amount = amounts["iibb_perc_amount"]
            mun_perc_amount = amounts["mun_perc_amount"]
            intern_tax_amount = amounts["intern_tax_amount"]
            perc_imp_nacionales_amount = amounts["profits_perc_amount"] + amounts["other_perc_amount"]

            if vat_exempt_base_amount:
                # operacion con zona franca
                if inv.partner_id.l10n_ar_afip_responsibility_type_id.code == "10":
                    codigo_operacion = "Z"
                # expo al exterior
                elif inv.l10n_latam_document_type_id.l10n_ar_letter == "E":
                    codigo_operacion = "X"
                # operacion exenta
                else:
                    codigo_operacion = "E"
            # despacho de importacion
            elif inv.l10n_latam_document_type_id.code == "66":
                codigo_operacion = "E"
            # operacion no gravada
            elif vat_untaxed_base_amount:
                codigo_operacion = "N"
            else:
                codigo_operacion = " "

            row = [
                # Campo 1: Fecha de comprobante
                inv.invoice_date.strftime("%Y%m%d"),
                # Campo 2: Tipo de Comprobante.
                f"{int(inv.l10n_latam_document_type_id.code):0>3d}",
                # Campo 3: Punto de Venta
                pos_number,
                # Campo 4: Número de Comprobante
                invoice_number,
            ]

            if self.type == "sale":
                # Campo 5: Número de Comprobante Hasta.
                row.append(invoice_number)
            else:
                # Campo 5: Despacho de importación
                if inv.l10n_latam_document_type_id.code == "66":
                    row.append((inv.l10n_latam_document_number).rjust(16, "0"))
                else:
                    row.append("".rjust(16, " "))

            row += [
                # Campo 6: Código de documento del comprador.
                doc_code,
                # Campo 7: Número de Identificación del comprador
                doc_number,
                # Campo 8: Apellido y Nombre del comprador.
                inv.commercial_partner_id.name.ljust(30, " ")[:30],
                # Campo 9: Importe Total de la Operación.
                self.format_amount(amount_total),
                # Campo 10: Importe total de conceptos que no integran el precio neto gravado
                self.format_amount(vat_untaxed_base_amount),
            ]

            if self.type == "sale":
                row += [
                    # Campo 11: Percepción a no categorizados
                    self.format_amount(0.0),
                    # Campo 12: Importe de operaciones exentas
                    self.format_amount(vat_exempt_base_amount),
                    # Campo 13: Importe de percepciones o pagos a cuenta de impuestos Nacionales
                    self.format_amount(perc_imp_nacionales_amount + vat_perc_amount),
                ]
            else:
                row += [
                    # Campo 11: Importe de operaciones exentas
                    self.format_amount(vat_exempt_base_amount),
                    # Campo 12: Importe de percepciones o pagos a cuenta del Impuesto al Valor Agregado
                    self.format_amount(vat_perc_amount),
                    # Campo 13: Importe de percepciones o pagos a cuenta otros impuestos nacionales
                    self.format_amount(perc_imp_nacionales_amount),
                ]

            row += [
                # Campo 14: Importe de percepciones de ingresos brutos
                self.format_amount(iibb_perc_amount),
                # Campo 15: Importe de percepciones de impuestos municipales
                self.format_amount(mun_perc_amount),
                # Campo 16: Importe de impuestos internos
                self.format_amount(intern_tax_amount),
                # Campo 17: Código de Moneda
                str(currency_code),
                # Campo 18: Tipo de Cambio
                self.format_amount(currency_rate, padding=10, decimals=6),
                # Campo 19: Cantidad de alícuotas de IVA
                str(cant_alicuotas),
                # Campo 20: Código de operación.
                codigo_operacion,
            ]

            if self.type == "sale":
                row += [
                    # Campo 21: Otros Tributos
                    self.format_amount(other_taxes_amount),
                    # Campo 22: vencimiento comprobante
                    (
                        inv.l10n_latam_document_type_id.code
                        in [
                            "19", "20", "21", "16", "55", "81", "82", "83",
                            "110", "111", "112", "113", "114", "115", "116",
                            "117", "118", "119", "120", "201", "202", "203",
                            "206", "207", "208", "211", "212", "213",
                        ]
                        and "00000000"
                        or inv.invoice_date_due.strftime("%Y%m%d")
                    ),
                ]
            else:
                # Campo 21: Crédito Fiscal Computable
                if self.prorate_tax_credit:
                    if self.prorate_type == "global":
                        row.append(self.format_amount(0))
                    else:
                        raise ValidationError(
                            _(
                                "Para utilizar el prorrateo por comprobante:\n"
                                '1) Exporte los archivos sin la opción "Proratear '
                                'Crédito de Impuestos"\n2) Importe los mismos '
                                "en el aplicativo\n3) En el aplicativo de afip, "
                                "comprobante por comprobante, indique el valor "
                                'correspondiente en el campo "Crédito Fiscal '
                                'Computable"'
                            )
                        )
                else:
                    row.append(self.format_amount(vat_amount))

                liquido_type = inv.l10n_latam_document_type_id.code in [
                    "033", "058", "059", "060", "063",
                ]
                row += [
                    # Campo 22: Otros Tributos
                    self.format_amount(other_taxes_amount),
                    # Campo 23: CUIT Emisor / Corredor
                    self.format_amount(
                        liquido_type and inv.company_id.partner_id.ensure_vat() or 0,
                        padding=11,
                    ),
                    # Campo 24: Denominación Emisor / Corredor
                    (liquido_type and inv.company_id.name or "").ljust(30, " ")[:30],
                    # Campo 25: IVA Comisión
                    self.format_amount(0),
                ]
            res.append("".join(row))
        self.REGINFO_CV_CBTE = "\r\n".join(res)

    def compute_iva_simple_data(self):
        """Genera el ZIP de IVA Simple delegando en el wizard existente."""
        self.ensure_one()
        wizard = self.env["l10n_ar.vat.book.wizard"].create(
            {
                "company_id": self.company_id.id,
                "date_from": self.date_from,
                "date_to": self.date_to,
                # El ledger es de ventas o compras: exportamos solo ese tipo.
                "tax_types": self.type,
            }
        )
        wizard.action_generate()
        type_label = {"sale": "VENTAS", "purchase": "COMPRAS"}.get(self.type, self.type)
        self.write(
            {
                "iva_simple_file": wizard.file_content,
                "iva_simple_filename": "IVA_Simple_%s_%s.zip" % (type_label, self.date_to),
            }
        )
        return True

    def action_open_tax_closing(self):
        """Abre el wizard de Cierre de Impuestos precargado con el período."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Cierre de impuestos"),
            "res_model": "l10n_ar.tax.closing.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_company_id": self.company_id.id,
                "default_date_from": fields.Date.to_string(self.date_from),
                "default_date_to": fields.Date.to_string(self.date_to),
                "default_vat_ledger_id": self.id,
            },
        }

    def action_view_tax_closing_move(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Asiento de cierre"),
            "res_model": "account.move",
            "res_id": self.tax_closing_move_id.id,
            "view_mode": "form",
            "target": "current",
        }
