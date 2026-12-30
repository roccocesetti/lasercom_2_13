# -*- coding: utf-8 -*-
"""Calcolo compensi del venditore sull'ordine confermato.

- Calcola / Ricalcola Compenso: anche l'utente standard, dopo la Conferma
  Modulo.
- Conferma Compenso (fatturazione in N soluzioni) e Invia Compenso: solo
  Sales Manager e Admin LAV.

Formule:
- Bonus/Malus = (Importo finale - Articoli aggiuntivi - Costo aggiuntivo
  installazione - Totale costo installazione) / 2
- Provvigioni = Totale costo installazione x percentuale (Impostazioni,
  15% di default)
- Totale compenso = Provvigioni + Bonus/Malus
"""

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_round

COMPENSO_PERCENT_PARAM = 'lasercom_2_13.compenso_percentuale'
COMPENSO_PERCENT_DEFAULT = 15.0


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    x_compenso_percentuale = fields.Float(
        string="Percentuale provvigioni compensi (%)",
        config_parameter=COMPENSO_PERCENT_PARAM,
        default=COMPENSO_PERCENT_DEFAULT,
        help="Percentuale del Totale costo installazione usata per le "
             "provvigioni nel Calcolo Compensi.",
    )


class SaleOrderCompensoRata(models.Model):
    _name = "sale.order.x_compenso_rata"
    _description = "Rata compenso venditore"
    _order = "order_id, sequence, id"

    order_id = fields.Many2one(
        "sale.order", string="Ordine", required=True, ondelete="cascade",
        index=True)
    sequence = fields.Integer(string="N.", default=1)
    data = fields.Date(string="Data", required=True)
    currency_id = fields.Many2one(related="order_id.currency_id")
    importo = fields.Monetary(string="Importo", currency_field="currency_id")


class SaleOrder(models.Model):
    _inherit = "sale.order"

    x_comp_stato = fields.Selection(
        [
            ('none', 'Da calcolare'),
            ('calcolato', 'Calcolato'),
            ('confermato', 'Confermato'),
            ('inviato', 'Inviato'),
        ],
        string="Stato compenso", default='none', copy=False, readonly=True,
    )

    # Dati esistenti, fotografati al Calcola Compenso.
    x_comp_importo_finale = fields.Monetary(
        string="Importo finale (contratto)", copy=False, readonly=True)
    x_comp_articoli_aggiuntivi = fields.Monetary(
        string="Totale articoli aggiuntivi", copy=False, readonly=True,
        help="Totale dei Prodotti in sottrazione a SI.")
    x_comp_costo_aggiuntivo = fields.Monetary(
        string="Costo aggiuntivo installazione", copy=False, readonly=True)
    x_comp_costo_installazione = fields.Monetary(
        string="Totale costo installazione", copy=False, readonly=True,
        help="Somma delle righe del Caricamento Prodotti a SI, senza "
             "togliere i prodotti in sottrazione.")
    x_comp_percentuale = fields.Float(
        string="Percentuale provvigioni (%)", copy=False, readonly=True)

    # Dati calcolati.
    x_comp_bonus_malus = fields.Monetary(
        string="Bonus/Malus", copy=False, readonly=True)
    x_comp_provvigioni = fields.Monetary(
        string="Provvigioni", copy=False, readonly=True)
    x_comp_totale = fields.Monetary(
        string="Totale compenso", copy=False, readonly=True)

    x_comp_num_rate = fields.Integer(
        string="Fatturare in N. soluzioni", default=1, copy=False,
        help="1 = fatturare totalmente; piu' di 1 = rate mensili di pari "
             "importo a partire dalla data della prima rata.")
    x_comp_data_inizio = fields.Date(
        string="Data prima rata", copy=False,
        help="Se vuota, alla Conferma Compenso si usa la data odierna.")
    x_comp_rata_ids = fields.One2many(
        "sale.order.x_compenso_rata", "order_id", string="Rate compenso",
        copy=False, readonly=True)

    x_comp_descrizione = fields.Char(
        string="Compensi per", compute="_compute_x_comp_descrizione")
    x_comp_da_ricalcolare = fields.Boolean(
        string="Compenso da ricalcolare",
        compute="_compute_x_comp_da_ricalcolare",
        help="Vero quando uno dei dati del calcolo e' cambiato dopo il "
             "Calcola Compenso.")
    x_comp_is_admin = fields.Boolean(
        compute="_compute_x_comp_is_admin")

    # Valori mostrati nella tab: prima del calcolo quelli attuali
    # dell'ordine (anteprima), dopo il calcolo quelli salvati.
    x_comp_v_importo_finale = fields.Monetary(
        string="Importo finale (contratto)", compute="_compute_x_comp_view")
    x_comp_v_articoli_aggiuntivi = fields.Monetary(
        string="Totale articoli aggiuntivi", compute="_compute_x_comp_view",
        help="Totale dei Prodotti in sottrazione a SI.")
    x_comp_v_costo_aggiuntivo = fields.Monetary(
        string="Costo aggiuntivo installazione", compute="_compute_x_comp_view")
    x_comp_v_costo_installazione = fields.Monetary(
        string="Totale costo installazione", compute="_compute_x_comp_view",
        help="Somma delle righe del Caricamento Prodotti a SI, senza "
             "togliere i prodotti in sottrazione.")
    x_comp_v_percentuale = fields.Float(
        string="Percentuale provvigioni (%)", compute="_compute_x_comp_view")
    x_comp_v_bonus_malus = fields.Monetary(
        string="Bonus/Malus", compute="_compute_x_comp_view")
    x_comp_v_provvigioni = fields.Monetary(
        string="Provvigioni", compute="_compute_x_comp_view")
    x_comp_v_totale = fields.Monetary(
        string="Totale compenso", compute="_compute_x_comp_view")

    def _compute_x_comp_view(self):
        for order in self:
            if order.x_comp_stato == 'none' and order.id:
                inputs = order._get_compenso_inputs()
                values = order._compute_compenso_values(inputs)
            else:
                inputs = {
                    'importo_finale': order.x_comp_importo_finale,
                    'articoli_aggiuntivi': order.x_comp_articoli_aggiuntivi,
                    'costo_aggiuntivo': order.x_comp_costo_aggiuntivo,
                    'costo_installazione': order.x_comp_costo_installazione,
                    'percentuale': order.x_comp_percentuale,
                }
                values = {
                    'bonus_malus': order.x_comp_bonus_malus,
                    'provvigioni': order.x_comp_provvigioni,
                    'totale': order.x_comp_totale,
                }
            order.x_comp_v_importo_finale = inputs['importo_finale']
            order.x_comp_v_articoli_aggiuntivi = inputs['articoli_aggiuntivi']
            order.x_comp_v_costo_aggiuntivo = inputs['costo_aggiuntivo']
            order.x_comp_v_costo_installazione = inputs['costo_installazione']
            order.x_comp_v_percentuale = inputs['percentuale']
            order.x_comp_v_bonus_malus = values['bonus_malus']
            order.x_comp_v_provvigioni = values['provvigioni']
            order.x_comp_v_totale = values['totale']

    # ------------------------------------------------------------------
    # Dati del calcolo
    # ------------------------------------------------------------------
    @api.model
    def _get_compenso_percentuale(self):
        value = self.env['ir.config_parameter'].sudo().get_param(
            COMPENSO_PERCENT_PARAM)
        try:
            return float(value) if value not in (None, False, '') else COMPENSO_PERCENT_DEFAULT
        except ValueError:
            return COMPENSO_PERCENT_DEFAULT

    def _get_compenso_inputs(self):
        """Valori attuali dell'ordine usati dal calcolo."""
        self.ensure_one()
        order = self.sudo()
        load_lines = order.x_load_line_ids.filtered(
            lambda l: not l.display_type and l.etichetta_si == 'yes')
        deductions = order.x_load_line_deduction_ids.filtered(
            lambda l: l.etichetta_si == 'yes')
        return {
            'importo_finale': order.amount_untaxed_arrotondato,
            'articoli_aggiuntivi': sum(deductions.mapped('price_subtotal')),
            'costo_aggiuntivo': order.price_aggiunt_inst,
            'costo_installazione': sum(load_lines.mapped('price_subtotal')),
            'percentuale': self._get_compenso_percentuale(),
        }

    def _compute_compenso_values(self, inputs):
        rounding = self.currency_id.rounding or 0.01
        bonus_malus = (
            inputs['importo_finale']
            - inputs['articoli_aggiuntivi']
            - inputs['costo_aggiuntivo']
            - inputs['costo_installazione']
        ) / 2.0
        provvigioni = inputs['costo_installazione'] * inputs['percentuale'] / 100.0
        bonus_malus = float_round(bonus_malus, precision_rounding=rounding)
        provvigioni = float_round(provvigioni, precision_rounding=rounding)
        return {
            'bonus_malus': bonus_malus,
            'provvigioni': provvigioni,
            'totale': provvigioni + bonus_malus,
        }

    @api.depends('partner_id', 'order_line.product_id')
    def _compute_x_comp_descrizione(self):
        for order in self:
            partner = order.partner_id
            products = order.order_line.filtered(
                lambda l: not l.display_type and l.product_id
                and l.product_id.product_tmpl_id.x_load_id
                and l.product_id.product_tmpl_id.optional_product_ids
            ).mapped('product_id')
            parts = [
                partner.name or '',
                partner.city or '',
                partner.state_id.name or '',
                ', '.join(products.with_context(display_default_code=False)
                          .mapped('display_name')),
            ]
            order.x_comp_descrizione = ' - '.join(p for p in parts if p)

    def _compute_x_comp_da_ricalcolare(self):
        for order in self:
            if order.x_comp_stato == 'none':
                order.x_comp_da_ricalcolare = False
                continue
            rounding = order.currency_id.rounding or 0.01
            inputs = order._get_compenso_inputs()
            stored = {
                'importo_finale': order.x_comp_importo_finale,
                'articoli_aggiuntivi': order.x_comp_articoli_aggiuntivi,
                'costo_aggiuntivo': order.x_comp_costo_aggiuntivo,
                'costo_installazione': order.x_comp_costo_installazione,
            }
            changed = any(
                float_compare(inputs[k], v, precision_rounding=rounding) != 0
                for k, v in stored.items()
            ) or float_compare(inputs['percentuale'], order.x_comp_percentuale,
                               precision_digits=4) != 0
            order.x_comp_da_ricalcolare = changed

    @api.depends_context('uid')
    def _compute_x_comp_is_admin(self):
        is_admin = self._is_compenso_admin()
        for order in self:
            order.x_comp_is_admin = is_admin

    @api.model
    def _is_compenso_admin(self):
        user = self.env.user
        return (user.has_group('sales_team.group_sale_manager')
                or user.has_group('lasercom_2_13.group_admin_lav'))

    def _check_compenso_admin(self):
        if not self._is_compenso_admin():
            raise UserError(_(
                "La Conferma e l'Invio del compenso possono essere fatti solo "
                "da un Sales Manager o da un Admin LAV."))

    # ------------------------------------------------------------------
    # Pulsanti
    # ------------------------------------------------------------------
    def action_calcola_compenso(self):
        """Calcola / Ricalcola Compenso: dopo la conferma dell'ordine e del
        modulo. Un compenso gia' confermato o inviato lo ricalcola solo un
        amministratore (torna a Calcolato e le rate vanno riconfermate)."""
        is_admin = self._is_compenso_admin()
        for order in self:
            if order.state not in ('sale', 'done'):
                raise UserError(_(
                    "Il compenso si calcola dopo la conferma dell'ordine "
                    "(%s).") % order.display_name)
            if not order.x_modulo_confermato:
                raise UserError(_(
                    "Il compenso si calcola dopo la Conferma Modulo "
                    "(%s).") % order.display_name)
            if order.x_comp_stato in ('confermato', 'inviato') and not is_admin:
                raise UserError(_(
                    "Il compenso e' gia' confermato: puo' ricalcolarlo solo un "
                    "Sales Manager o un Admin LAV (%s).") % order.display_name)

            inputs = order._get_compenso_inputs()
            rounding = order.currency_id.rounding or 0.01
            if float_compare(inputs['articoli_aggiuntivi'], 0.0,
                             precision_rounding=rounding) <= 0:
                raise UserError(_(
                    "Il totale degli Articoli aggiuntivi (Prodotti in "
                    "sottrazione a SI) deve essere maggiore di zero (%s).")
                    % order.display_name)

            values = order._compute_compenso_values(inputs)
            was = order.x_comp_stato
            order.sudo().write({
                'x_comp_importo_finale': inputs['importo_finale'],
                'x_comp_articoli_aggiuntivi': inputs['articoli_aggiuntivi'],
                'x_comp_costo_aggiuntivo': inputs['costo_aggiuntivo'],
                'x_comp_costo_installazione': inputs['costo_installazione'],
                'x_comp_percentuale': inputs['percentuale'],
                'x_comp_bonus_malus': values['bonus_malus'],
                'x_comp_provvigioni': values['provvigioni'],
                'x_comp_totale': values['totale'],
                'x_comp_stato': 'calcolato',
                'x_comp_rata_ids': [(5, 0, 0)],
            })
            if was in ('confermato', 'inviato'):
                order.message_post(body=_(
                    "Compenso ricalcolato da %s: totale %s. Le rate vanno "
                    "confermate di nuovo.") % (
                        self.env.user.name, order._format_compenso(values['totale'])))
        return True

    def action_conferma_compenso(self):
        """Conferma Compenso (solo amministratori): genera le rate."""
        self._check_compenso_admin()
        for order in self:
            if order.x_comp_stato != 'calcolato':
                raise UserError(_(
                    "Prima calcolare il compenso (%s).") % order.display_name)
            if order.x_comp_da_ricalcolare:
                raise UserError(_(
                    "I dati dell'ordine sono cambiati dopo il calcolo: "
                    "ricalcolare il compenso (%s).") % order.display_name)
            num = order.x_comp_num_rate
            if num < 1:
                raise UserError(_(
                    "Il numero di soluzioni deve essere almeno 1 (%s).")
                    % order.display_name)

            start = order.x_comp_data_inizio or fields.Date.context_today(order)
            rounding = order.currency_id.rounding or 0.01
            rata = float_round(order.x_comp_totale / num, precision_rounding=rounding)
            commands = [(5, 0, 0)]
            for i in range(num):
                importo = rata if i < num - 1 else order.x_comp_totale - rata * (num - 1)
                commands.append((0, 0, {
                    'sequence': i + 1,
                    'data': start + relativedelta(months=i),
                    'importo': float_round(importo, precision_rounding=rounding),
                }))
            order.sudo().write({
                'x_comp_data_inizio': start,
                'x_comp_rata_ids': commands,
                'x_comp_stato': 'confermato',
            })
            order.message_post(body=_(
                "Compenso confermato da %s: %s, %s.") % (
                    self.env.user.name,
                    order._format_compenso(order.x_comp_totale),
                    _("fatturare totalmente") if num == 1
                    else _("fatturare in %s soluzioni") % num))
        return True

    def action_invia_compenso(self):
        """Invia Compenso (solo amministratori): email al venditore."""
        self._check_compenso_admin()
        template = self.env.ref('lasercom_2_13.email_template_compenso_venditore')
        for order in self:
            if order.x_comp_stato not in ('confermato', 'inviato'):
                raise UserError(_(
                    "Prima confermare il compenso (%s).") % order.display_name)
            if order.x_comp_da_ricalcolare:
                raise UserError(_(
                    "I dati dell'ordine sono cambiati dopo il calcolo: "
                    "ricalcolare e riconfermare il compenso (%s).")
                    % order.display_name)
            if not order.user_id.partner_id.email:
                raise UserError(_(
                    "Il venditore dell'ordine non ha un indirizzo email (%s).")
                    % order.display_name)

            template.sudo().send_mail(order.id, force_send=False)
            order.sudo().write({'x_comp_stato': 'inviato'})
            order.message_post(body=_(
                "Compenso inviato da %s a %s (%s): %s.") % (
                    self.env.user.name, order.user_id.name,
                    order.user_id.partner_id.email,
                    order._format_compenso(order.x_comp_totale)))
        return True

    def _format_compenso(self, amount):
        self.ensure_one()
        return '%s %s' % (
            '{:,.2f}'.format(amount).replace(',', 'X').replace('.', ',').replace('X', '.'),
            self.currency_id.symbol or '')
