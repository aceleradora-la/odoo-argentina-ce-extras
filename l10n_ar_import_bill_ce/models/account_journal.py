# Part of Odoo. See LICENSE file for full copyright and licensing details.

import base64
from io import BytesIO

try:
    import pandas as pd
    PANDAS_AVAILABLE = True
except ImportError:
    PANDAS_AVAILABLE = False
    pd = None

from odoo import _, api, models
from odoo.exceptions import UserError


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def action_import_bills_from_xls(self):
        """Action to open file upload dialog for importing bills from Excel"""
        self.ensure_one()
        
        # Validar que el diario sea válido para importación
        # l10n_ar_is_pos puede no estar disponible en Community, verificar si existe
        is_pos = getattr(self, 'l10n_ar_is_pos', False) if hasattr(self, 'l10n_ar_is_pos') else False
        
        if not (
            (self.type == "purchase" or (self.type == "sale" and not is_pos))
            and self.company_id.country_code == "AR"
            and self.company_id.l10n_ar_afip_responsibility_type_id.code == "1"
        ):
            raise UserError(
                _("Este diario no es válido para importar facturas. "
                  "Debe ser un diario de compras o ventas (no POS) para una empresa argentina con responsabilidad tipo 1.")
            )
        
        return {
            "name": _("Importar Facturas desde Excel"),
            "type": "ir.actions.act_window",
            "res_model": "afip.import.wizard.upload",
            "target": "new",
            "views": [[False, "form"]],
            "context": {
                "default_journal_id": self.id,
                "default_company_id": self.company_id.id,
            },
        }

    def import_bills_from_xls(self, attachments):
        """Import bills from Excel attachments"""
        if not PANDAS_AVAILABLE:
            raise UserError(
                _("El módulo 'pandas' no está instalado. "
                  "Por favor, instálelo ejecutando: pip install pandas openpyxl")
            )
        
        # Asegurarse de que attachments sea un recordset
        if not isinstance(attachments, models.Model):
            attachments = self.env["ir.attachment"].browse(attachments if isinstance(attachments, (list, tuple)) else [attachments])
        
        for attachment in attachments:
            file_content = base64.b64decode(attachment.datas)
            df = pd.read_excel(BytesIO(file_content), engine="openpyxl")  # use openpyxl for .xlsx

            # El archivo tiene un header en la primera fila, lo eliminamos
            df.columns = df.iloc[0]
            df = df[1:].reset_index(drop=True)

            # Descartar filas vacías (p.ej. filas en blanco al final del export):
            # un comprobante real siempre tiene Punto de Venta y Número Desde.
            df = df.dropna(subset=["Punto de Venta", "Número Desde"]).reset_index(drop=True)

            # Optimización: Convertir todas las fechas de una vez usando vectorización de pandas
            df["Fecha"] = pd.to_datetime(df["Fecha"], dayfirst=True).dt.date

            # Determinar las columnas según el tipo de diario
            # En ventas: "Nro. Doc. Receptor", en compras: "Nro. Doc. Emisor"
            if self.type == "sale":
                vat_column = "Nro. Doc. Receptor"
                type_column = "Tipo Doc. Receptor"
                name_column = "Denominación Receptor"
            else:
                vat_column = "Nro. Doc. Emisor"
                type_column = "Tipo Doc. Emisor"
                name_column = "Denominación Emisor"

            # Optimización: Convertir VAT a string de una vez.
            # En ventas el Nro. de documento del receptor puede venir vacío
            # (Consumidor Final sin CUIT/DNI): lo tratamos como 0 en lugar de
            # romper con "cannot convert float NaN to integer". Usamos int64 para
            # soportar los 11 dígitos del CUIT sin overflow.
            df[vat_column] = (
                pd.to_numeric(df[vat_column], errors="coerce")
                .fillna(0)
                .astype("int64")
                .astype(str)
            )

            # Optimización: Generar número de factura usando vectorización
            df["Punto de Venta"] = df["Punto de Venta"].astype(int)
            df["Número Desde"] = df["Número Desde"].astype(int)
            df["invoice_number"] = (
                df["Punto de Venta"].astype(str).str.zfill(5) + "-" + df["Número Desde"].astype(str).str.zfill(8)
            )

            # Optimización: Convertir columnas numéricas de una vez
            numeric_columns = [
                "Imp. Total",
                "Tipo Cambio",
                "Neto No Gravado",
                "Op. Exentas",
                "Otros Tributos",
                "Neto Grav. IVA 0%",
                "IVA 2,5%",
                "Neto Grav. IVA 2,5%",
                "IVA 5%",
                "Neto Grav. IVA 5%",
                "IVA 10,5%",
                "Neto Grav. IVA 10,5%",
                "IVA 21%",
                "Neto Grav. IVA 21%",
                "IVA 27%",
                "Neto Grav. IVA 27%",
            ]

            existing_numeric_cols = [col for col in numeric_columns if col in df.columns]
            for col in existing_numeric_cols:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)

            # Optimización: Renombrar columnas directamente en el DataFrame
            rename_dict = {
                "Fecha": "date_invoice",
                vat_column: "partner_vat",
                type_column: "partner_identification_type",
                name_column: "partner_name",
                "Moneda": "currency",
                "Tipo Cambio": "currency_rate",
                "Imp. Total": "amount_total",
                "Tipo": "document_type",
                "Neto No Gravado": "no_gravado",
                "Op. Exentas": "exento",
                "Otros Tributos": "otros_tributos",
                "Cód. Autorización": "cae",
                "Neto Grav. IVA 0%": "neto_grav_iva_0",
                "IVA 2,5%": "iva_2_5",
                "Neto Grav. IVA 2,5%": "neto_grav_iva_2_5",
                "IVA 5%": "iva_5",
                "Neto Grav. IVA 5%": "neto_grav_iva_5",
                "IVA 10,5%": "iva_10_5",
                "Neto Grav. IVA 10,5%": "neto_grav_iva_10_5",
                "IVA 21%": "iva_21",
                "Neto Grav. IVA 21%": "neto_grav_iva_21",
                "IVA 27%": "iva_27",
                "Neto Grav. IVA 27%": "neto_grav_iva_27",
            }
            df = df.rename(columns=rename_dict)

            # Optimización: Convertir directamente a lista de tuplas solo con campos válidos
            valid_fields = [
                "invoice_number",
                "date_invoice",
                "partner_vat",
                "partner_identification_type",
                "partner_name",
                "currency",
                "currency_rate",
                "amount_total",
                "document_type",
                "no_gravado",
                "exento",
                "otros_tributos",
                "cae",
                "neto_grav_iva_0",
                "iva_2_5",
                "neto_grav_iva_2_5",
                "iva_5",
                "neto_grav_iva_5",
                "iva_10_5",
                "neto_grav_iva_10_5",
                "iva_21",
                "neto_grav_iva_21",
                "iva_27",
                "neto_grav_iva_27",
            ]

            # Filtrar solo las columnas que existen en el modelo
            filtered_df = df[valid_fields]
            line_vals = [(0, 0, row) for row in filtered_df.to_dict(orient="records")]

            wizard = self.env["afip.import.wizard"].create(
                {
                    "journal_id": self.id,
                    "company_id": self.company_id.id,
                }
            )
            wizard.write({"line_ids": line_vals})

            # Determine wizard name based on journal type
            wizard_name = (
                "Importación de Facturas de Cliente" if self.type == "sale" else "Importación de Facturas de Proveedor"
            )

            return {
                "name": wizard_name,
                "type": "ir.actions.act_window",
                "res_model": "afip.import.wizard",
                "target": "new",
                "views": [[self.env.ref("l10n_ar_import_bill_ce.view_afip_import_wizard_form").id, "form"]],
                "res_id": wizard.id,
            }

