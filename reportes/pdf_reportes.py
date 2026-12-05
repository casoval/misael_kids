# reportes/pdf_reportes.py
# =====================================================
# PDF DE REPORTES — JARDÍN INFANTIL MISAEL KIDS
# Mismo estilo "Jardín mágico" que los recibos (barra arcoíris, logo,
# paleta turquesa/coral/amarillo/verde/violeta), pero pensado para LEER:
# resumen arriba con cifras grandes, tablas con filas alternadas y los
# filtros usados siempre visibles en la primera página.
#
# Cada generador recibe (filtros, usuario) y devuelve
# (bytes_del_pdf, nombre_de_archivo, cantidad_de_filas).
# =====================================================
import logging
from datetime import date
from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle,
)

from asistencia.models import Asistencia
from core.models import Sala, Sucursal
from accounts.models import Usuario
from inscripciones.models import Cobro
from inscripciones.pdf_generator import (
    COLOR_AMARILLO, COLOR_AMARILLO_CLARO, COLOR_CORAL, COLOR_CORAL_CLARO, COLOR_CORAL_OSCURO,
    COLOR_FILA_PAR, COLOR_GRIS_BORDE, COLOR_GRIS_CLARO, COLOR_GRIS_MEDIO, COLOR_NARANJA,
    COLOR_TEXTO_PRINCIPAL, COLOR_TEXTO_SECUNDARIO, COLOR_TURQUESA, COLOR_TURQUESA_CLARO,
    COLOR_TURQUESA_OSCURO, COLOR_VERDE, COLOR_VERDE_CLARO, COLOR_VERDE_OSCURO, COLOR_VIOLETA,
    COLOR_VIOLETA_CLARO, COLOR_VIOLETA_OSCURO, LEMA_CENTRO, encontrar_logo_misael_kids,
)
from . import services
from .services import CERO, METODOS

logger = logging.getLogger(__name__)

MARGEN = 1.3 * cm
MAX_FILAS_DETALLE = 3000           # tope de seguridad para que un PDF no crezca sin límite

# ── Estilos de texto ──────────────────────────────────────────────
def _estilo(nombre, **kw):
    base = dict(fontName='Helvetica', fontSize=8.5, leading=10.5, textColor=COLOR_TEXTO_PRINCIPAL)
    base.update(kw)
    return ParagraphStyle(nombre, **base)


ST_CELDA = _estilo('celda')
ST_CELDA_DER = _estilo('celda_der', alignment=2)
ST_CELDA_CEN = _estilo('celda_cen', alignment=1)
ST_CABECERA = _estilo('cabecera', fontName='Helvetica-Bold', fontSize=8, textColor=colors.white, leading=10)
ST_CABECERA_DER = _estilo('cabecera_der', fontName='Helvetica-Bold', fontSize=8, textColor=colors.white,
                          leading=10, alignment=2)
ST_NOTA = _estilo('nota', fontSize=7.5, leading=9.5, textColor=COLOR_GRIS_MEDIO)
ST_VACIO = _estilo('vacio', fontSize=9, textColor=COLOR_GRIS_MEDIO, alignment=1)


def bs(valor):
    return f'Bs. {valor or CERO:,.2f}'


def num(valor):
    return f'{valor or CERO:,.2f}'


def pct(valor):
    if valor is None:
        return '—'
    return f'{valor:g}%'


def _esc(texto):
    return (str(texto if texto is not None else '')
            .replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


# ── Lienzo con numeración "Página x de y" y barra arcoíris ─────────
class _Lienzo(pdf_canvas.Canvas):
    titulo_pie = ''
    pie_generado = ''

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._paginas = []

    def showPage(self):
        self._paginas.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._paginas)
        for estado in self._paginas:
            self.__dict__.update(estado)
            self._decorar(total)
            super().showPage()
        super().save()

    def _decorar(self, total):
        ancho, alto = self._pagesize
        franjas = [COLOR_TURQUESA, COLOR_VERDE, COLOR_AMARILLO, COLOR_NARANJA, COLOR_CORAL]
        w = ancho / len(franjas)
        for i, color in enumerate(franjas):
            self.setFillColor(color)
            self.rect(i * w, alto - 0.38 * cm, w + 1, 0.38 * cm, fill=1, stroke=0)
        self.setStrokeColor(COLOR_GRIS_BORDE)
        self.setLineWidth(0.4)
        self.line(MARGEN, 1.05 * cm, ancho - MARGEN, 1.05 * cm)
        self.setFont('Helvetica', 7)
        self.setFillColor(COLOR_GRIS_MEDIO)
        self.drawString(MARGEN, 0.72 * cm, f'Jardín Infantil Misael Kids · {self.titulo_pie}')
        self.drawString(MARGEN, 0.40 * cm, self.pie_generado)
        self.drawRightString(ancho - MARGEN, 0.72 * cm, f'Página {self._pageNumber} de {total}')


# ── Piezas reutilizables ──────────────────────────────────────────
class Informe:
    """Arma un PDF por partes: encabezado, filtros, cifras, secciones y tablas."""

    def __init__(self, titulo, subtitulo, color, color_claro, usuario, horizontal=False, nombre_sucursal=''):
        self.titulo, self.subtitulo = titulo, subtitulo
        self.color, self.color_claro = color, color_claro
        self.pagesize = landscape(letter) if horizontal else letter
        self.ancho = self.pagesize[0] - 2 * MARGEN
        self.historia = []
        self.usuario = usuario
        self.nombre_sucursal = nombre_sucursal
        self._encabezado()

    # -- encabezado: logo + nombre del jardín + caja con el título del informe
    def _encabezado(self):
        logo = encontrar_logo_misael_kids()
        celda_logo = ''
        if logo:
            try:
                iw, ih = ImageReader(logo).getSize()
                from reportlab.platypus import Image
                celda_logo = Image(logo, width=2.6 * cm, height=2.6 * cm * ih / float(iw))
            except Exception as e:                      # el logo es decorativo: nunca debe romper el reporte
                logger.error('Error cargando logo del reporte: %s', e)
        nombre = Paragraph(
            '<font size="12.5" color="#1E293B"><b>Jardín Infantil </b></font>'
            '<font size="16" color="#0D9488"><b>Misael Kids</b></font><br/>'
            f'<font size="7.5" color="#7C3AED"><i>{_esc(LEMA_CENTRO)}</i></font><br/>'
            f'<font size="7.5" color="#3D3D3D">{_esc(self.nombre_sucursal)}</font>',
            _estilo('enc_nombre', leading=15))
        caja = Table([[Paragraph(f'<font color="white" size="7.5"><b>INFORME</b></font>',
                                 _estilo('enc_chico', alignment=1, leading=9))],
                      [Paragraph(f'<font color="white" size="13"><b>{_esc(self.titulo)}</b></font>',
                                 _estilo('enc_titulo', alignment=1, leading=15))]],
                     colWidths=[6.2 * cm])
        caja.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), self.color), ('ROUNDEDCORNERS', [8, 8, 8, 8]),
            ('TOPPADDING', (0, 0), (-1, 0), 6), ('BOTTOMPADDING', (0, 1), (-1, 1), 7),
            ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ]))
        t = Table([[celda_logo, nombre, caja]], colWidths=[3.2 * cm, self.ancho - 3.2 * cm - 6.4 * cm, 6.4 * cm])
        t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
                               ('RIGHTPADDING', (0, 0), (-1, -1), 0)]))
        self.historia += [t, Spacer(1, 0.25 * cm)]

    def filtros(self, pares):
        """Caja con los filtros usados: [('Período', 'Octubre 2026'), ('Sucursal', 'Todas'), …]."""
        texto = '  ·  '.join(f'<b>{_esc(k)}:</b> {_esc(v)}' for k, v in pares if v)
        t = Table([[Paragraph(texto, _estilo('filtros', fontSize=8.5, leading=11))]], colWidths=[self.ancho])
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), self.color_claro), ('BOX', (0, 0), (-1, -1), 0.6, self.color),
            ('ROUNDEDCORNERS', [6, 6, 6, 6]), ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5), ('LEFTPADDING', (0, 0), (-1, -1), 8)]))
        self.historia += [t, Spacer(1, 0.3 * cm)]

    def cifras(self, items, por_fila=4):
        """Tarjetas con cifras grandes. items: [(etiqueta, valor, nota, color, color_claro)]."""
        filas = [items[i:i + por_fila] for i in range(0, len(items), por_fila)]
        for fila in filas:
            ancho_col = self.ancho / por_fila
            celdas = []
            for etq, valor, nota, color, claro in fila:
                celdas.append(Table(
                    [[Paragraph(f'<font size="7.5" color="#3D3D3D"><b>{_esc(etq)}</b></font>', _estilo('k1', leading=9))],
                     [Paragraph(f'<font size="15" color="{color.hexval().replace("0x", "#")}"><b>{_esc(valor)}</b></font>',
                                _estilo('k2', leading=18))],
                     [Paragraph(f'<font size="7" color="#888888">{_esc(nota)}</font>', _estilo('k3', leading=8.5))]],
                    colWidths=[ancho_col - 0.3 * cm],
                    style=TableStyle([('BACKGROUND', (0, 0), (-1, -1), claro), ('BOX', (0, 0), (-1, -1), 0.8, color),
                                      ('ROUNDEDCORNERS', [7, 7, 7, 7]), ('TOPPADDING', (0, 0), (-1, -1), 2),
                                      ('BOTTOMPADDING', (0, 0), (-1, -1), 2), ('LEFTPADDING', (0, 0), (-1, -1), 7)])))
            while len(celdas) < por_fila:
                celdas.append('')
            t = Table([celdas], colWidths=[ancho_col] * por_fila)
            t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
                                   ('RIGHTPADDING', (0, 0), (-1, -1), 0)]))
            self.historia += [t, Spacer(1, 0.2 * cm)]

    def seccion(self, titulo, nota=None):
        barra = Table([[Paragraph(f'<b>{_esc(titulo)}</b>', _estilo('sec', fontSize=11, leading=13)), '']],
                      colWidths=[self.ancho, 0])
        barra.setStyle(TableStyle([('LINEBEFORE', (0, 0), (0, 0), 4, self.color), ('LEFTPADDING', (0, 0), (0, 0), 7),
                                   ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]))
        barra.keepWithNext = True
        bloque = [Spacer(1, 0.2 * cm), barra]
        if nota:
            p_nota = Paragraph(_esc(nota), ST_NOTA)
            p_nota.keepWithNext = True
            bloque.append(p_nota)
        esp = Spacer(1, 0.12 * cm)
        esp.keepWithNext = True
        bloque.append(esp)
        self.historia += bloque

    def tabla(self, cabecera, filas, anchos, derecha=(), centro=(), total=None, vacio='Sin registros en este período.',
              resaltar=None):
        """
        cabecera: textos; filas: listas de valores (str/Paragraph); anchos: fracciones que suman ~1;
        derecha/centro: índices de columnas alineadas; total: fila final en negrita;
        resaltar: función(fila_idx, fila) → color de fondo o None.
        """
        if not filas:
            self.historia += [Paragraph(_esc(vacio), ST_VACIO), Spacer(1, 0.2 * cm)]
            return
        suma = sum(anchos)
        col = [self.ancho * a / suma for a in anchos]

        def celda(v, i, cab=False):
            if not isinstance(v, str):
                v = '' if v is None else str(v)
            est = (ST_CABECERA_DER if i in derecha else ST_CABECERA) if cab else (
                ST_CELDA_DER if i in derecha else ST_CELDA_CEN if i in centro else ST_CELDA)
            return Paragraph(_esc(v), est)

        data = [[celda(c, i, True) for i, c in enumerate(cabecera)]]
        data += [[celda(v, i) for i, v in enumerate(f)] for f in filas]
        if total:
            en_negrita = lambda v, i: Paragraph(f'<b>{_esc(v)}</b>', ST_CELDA_DER if i in derecha else ST_CELDA)
            data.append([en_negrita(v, i) for i, v in enumerate(total)])
        t = Table(data, colWidths=col, repeatRows=1)
        estilo = [
            ('BACKGROUND', (0, 0), (-1, 0), self.color),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 3.2), ('BOTTOMPADDING', (0, 0), (-1, -1), 3.2),
            ('LEFTPADDING', (0, 0), (-1, -1), 5), ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('LINEBELOW', (0, 0), (-1, -1), 0.25, COLOR_GRIS_CLARO),
            ('BOX', (0, 0), (-1, -1), 0.5, COLOR_GRIS_BORDE),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1 - (1 if total else 0)), [colors.white, COLOR_FILA_PAR]),
        ]
        if total:
            estilo += [('BACKGROUND', (0, -1), (-1, -1), self.color_claro), ('LINEABOVE', (0, -1), (-1, -1), 0.8, self.color)]
        if resaltar:
            for idx, f in enumerate(filas, start=1):
                fondo = resaltar(idx - 1, f)
                if fondo is not None:
                    estilo.append(('BACKGROUND', (0, idx), (-1, idx), fondo))
        t.setStyle(TableStyle(estilo))
        self.historia += [t, Spacer(1, 0.25 * cm)]

    def nota(self, texto):
        self.historia += [Paragraph(_esc(texto), ST_NOTA), Spacer(1, 0.1 * cm)]

    def firmas(self, etiquetas):
        ancho = self.ancho / len(etiquetas)
        celdas = [[Paragraph(f'<para alignment="center">_______________________________<br/>{_esc(e)}</para>',
                             _estilo('firma', fontSize=8, leading=11)) for e in etiquetas]]
        t = Table(celdas, colWidths=[ancho] * len(etiquetas))
        t.setStyle(TableStyle([('TOPPADDING', (0, 0), (-1, -1), 26)]))
        self.historia.append(KeepTogether([Spacer(1, 0.5 * cm), t]))

    def construir(self, titulo_pie):
        buffer = BytesIO()
        doc = BaseDocTemplate(buffer, pagesize=self.pagesize, leftMargin=MARGEN, rightMargin=MARGEN,
                              topMargin=0.9 * cm, bottomMargin=1.5 * cm, title=f'{self.titulo} — {titulo_pie}',
                              author='Jardín Infantil Misael Kids')
        marco = Frame(MARGEN, 1.5 * cm, self.ancho, self.pagesize[1] - 0.9 * cm - 1.5 * cm, id='cuerpo',
                      leftPadding=0, rightPadding=0, topPadding=0.2 * cm, bottomPadding=0)
        doc.addPageTemplates([PageTemplate(id='base', frames=[marco])])
        quien = self.usuario.nombre_completo if self.usuario else ''

        class Lienzo(_Lienzo):
            pass
        Lienzo.titulo_pie = titulo_pie
        Lienzo.pie_generado = f'Generado el {timezone.localtime():%d/%m/%Y %H:%M}' + (f' por {quien}' if quien else '')
        doc.build(self.historia, canvasmaker=Lienzo)
        return buffer.getvalue()


# ── Textos de filtros ─────────────────────────────────────────────
def _nombre(modelo, pk, campo='nombre'):
    if not pk:
        return None
    obj = modelo.objects.filter(pk=pk).first()
    return getattr(obj, campo, None) if obj else None


def _sucursal(f):
    return _nombre(Sucursal, f.sucursal) or 'Todas las sucursales'


def _filtros_base(f, con_sala=False, con_periodo=True):
    pares = []
    if con_periodo:
        pares.append(('Período', f.etiqueta))
    pares.append(('Sucursal', _sucursal(f)))
    if con_sala and f.sala:
        pares.append(('Sala', _nombre(Sala, f.sala) or '—'))
    return pares


def _fecha_hora(dt):
    return timezone.localtime(dt).strftime('%d/%m %H:%M') if dt else ''


# ══════════════════════════════════════════════════════════════════
#  1. INFORME ECONÓMICO
# ══════════════════════════════════════════════════════════════════
_SIT_CORTA = {'pagado': 'Pagado', 'vencido': 'Vencido', 'debe': 'Se debe', 'futuro': 'Adelantado'}


def _seccion_cartera(r, cartera, titulo='Qué se debe hoy y qué es por adelantado', con_glosario=True):
    """Explica por qué 'Por cobrar' y 'Niños con deuda' son cifras distintas (mismo texto en todos los informes)."""
    t, y, fu, v, d = cartera['total'], cartera['ya_se_debe'], cartera['futuro'], cartera['vencido'], cartera['deuda']
    r.seccion(titulo, 'Foto del día de hoy, de todos los meses (no depende del período elegido).')
    r.tabla(['Concepto', 'Cobros', 'Bs.', 'Qué significa'], [
        ['Por cobrar en total', str(t['cantidad']), num(t['monto']),
         'Todo cobro abierto con saldo. Es mayor que la deuda real porque incluye mensualidades por adelantado.'],
        ['   Ya se debe (ciclos que ya empezaron)', str(y['cantidad']), num(y['monto']),
         'Lo que ya deberían haber pagado: el jardín cobra por adelantado.'],
        ['   Por adelantado (ciclos futuros)', str(fu['cantidad']), num(fu['monto']),
         'Mensualidades ya creadas para meses que todavía no empiezan. NO es deuda aún.'],
        ['DEBE HOY (niños con deuda)', f"{d['cantidad']} niño(s)", num(d['monto']),
         'Lo que deben las familias hoy. Es la cifra para salir a cobrar.'],
        ['Vencido (fecha ya pasada)', str(v['cantidad']), num(v['monto']),
         'Solo lo que ya pasó su fecha de vencimiento; una mensualidad vence al terminar su ciclo.'],
    ], [3.8, 1.5, 1.6, 7.2], derecha={1, 2},
        resaltar=lambda i, fila: COLOR_CORAL_CLARO if fila[0].startswith('DEBE HOY') else None)
    for linea in cartera['explicacion']:
        r.nota(linea.strip())
    if con_glosario:
        r.seccion('Cómo leer estas cifras')
        r.tabla(['Término', 'Qué significa'], [[t_, d_] for t_, d_ in cartera['glosario']], [3.6, 10.5])


def _txt_pagos(c):
    """'12/07 Efectivo rec. 34 Bs. 200,00 · 20/07 QR rec. 41 Bs. 450,00' (los de otro período con *)."""
    nombres = dict(METODOS)
    partes = []
    for p in c['pagos']:
        recibo = f" rec. {p['recibo']}" if p['recibo'] else ''
        con_abono = ' (de abono)' if p['con_abono'] else ''
        marca = '' if p['en_periodo'] else ' *'
        partes.append(f"{p['fecha']:%d/%m/%y} {nombres.get(p['metodo'], p['metodo'])}{recibo}{con_abono} Bs. {num(p['monto'])}{marca} [{p['usuario']}]")
    for d in c['devoluciones']:
        partes.append(f"{d['fecha']:%d/%m/%y} DEVOLUCIÓN{' a cuenta' if d['a_cuenta'] else ''} Bs. {num(d['monto'])}")
    return ' · '.join(partes) if partes else 'Sin pagos'


def _detalle_economico_pdf(r, det, f):
    """Resumen por sucursal y sala, y luego el detalle niño por niño con cada cobro y sus pagos."""
    t = det['totales']
    r.seccion('Resumen por sucursal y sala',
              'Emitido y condonado: cobros emitidos en el período. Recibido: dinero que entró a caja en el período, neto de '
              'devoluciones. Falta cobrar: saldo de los cobros listados; de eso, "Por adelantado" son mensualidades de ciclos '
              'que aún no empiezan (no se deben todavía). Debe hoy: lo que ya se debe según el cobro por adelantado del jardín.')
    filas = []
    for s in det['sucursales']:
        for sa in s['salas']:
            x = sa['totales']
            filas.append([s['nombre'], sa['nombre'], str(x['ninos']), num(x['emitido']), num(x['condonado']),
                          num(x['neto']), num(x['saldo']), num(x['futuro']), num(x['deuda_hoy'])])
        if len(s['salas']) > 1:
            x = s['totales']
            filas.append([s['nombre'], 'Subtotal sucursal', str(x['ninos']), num(x['emitido']), num(x['condonado']),
                          num(x['neto']), num(x['saldo']), num(x['futuro']), num(x['deuda_hoy'])])
    r.tabla(['Sucursal', 'Sala', 'Niños', 'Emitido', 'Condonado', 'Recibido (neto)', 'Falta cobrar', 'Por adelantado', 'Debe hoy'], filas,
            [2.4, 2.4, 0.9, 1.4, 1.4, 1.6, 1.4, 1.6, 1.4], derecha={2, 3, 4, 5, 6, 7, 8},
            resaltar=lambda i, fila: COLOR_GRIS_CLARO if fila[1] == 'Subtotal sucursal' else None,
            total=['TOTAL', '', str(t['ninos']), num(t['emitido']), num(t['condonado']), num(t['neto']),
                   num(t['saldo']), num(t['futuro']), num(t['deuda_hoy'])],
            vacio='No hubo movimiento económico en este período.')

    r.seccion('Detalle por niño',
              'Cada cobro del niño (mensualidad, días, extras) con lo emitido, quién y cómo pagó, y lo que falta. '
              '* = pago hecho fuera del período elegido (p. ej. de una mensualidad de otro mes). Estado: Pagado · '
              'Se debe (ciclo ya iniciado) · Vencido (fecha pasada) · Adelantado (ciclo futuro, azul claro: aún NO se debe).')
    usados = 0
    for s in det['sucursales']:
        for sa in s['salas']:
            if usados >= MAX_FILAS_DETALLE:
                break
            filas = []
            for n in sa['ninos']:
                x = n['totales']
                primero = True
                for c in n['cobros']:
                    filas.append([n['nino'] if primero else '', c['concepto'], num(c['monto']), num(c['condonado']),
                                  num(c['pagado']), _txt_pagos(c), num(c['saldo']), _SIT_CORTA[c['situacion']]])
                    primero = False
                for a in n['abonos']:
                    filas.append([n['nino'] if primero else '', 'Abono a cuenta (por día)', '', '', num(a['monto']),
                                  f"{a['fecha']:%d/%m/%y} {dict(METODOS).get(a['metodo'], a['metodo'])}"
                                  f"{' rec. ' + str(a['recibo']) if a['recibo'] else ''} Bs. {num(a['monto'])}",
                                  '', 'Saldo a favor'])
                    primero = False
                for d in n['devoluciones_cuenta']:
                    filas.append([n['nino'] if primero else '', 'Devolución de saldo a favor', '', '', '',
                                  f"{d['fecha']:%d/%m/%y} DEVOLUCIÓN Bs. {num(d['monto'])}", '', ''])
                    primero = False
                if primero:
                    filas.append([n['nino'], 'Sin movimiento en el período', '', '', '', '', '', ''])
                debe = f"DEBE HOY Bs. {num(n['deuda_hoy'])}" if n['deuda_hoy'] > 0 else 'Sin deuda hoy'
                tutor = f" · Tutor: {n['tutor']}" + (f' ({n['telefono']})' if n['telefono'] else '') if n['tutor'] and n['deuda_hoy'] > 0 else ''
                adel = f" · Por adelantado Bs. {num(x['futuro'])} (no es deuda)" if x['futuro'] > 0 else ''
                filas.append(['', f"Total de {n['nino']} · recibido Bs. {num(x['neto'])}", num(x['emitido']), num(x['condonado']),
                              '', f'{debe}{adel}{tutor}', num(x['saldo']), ''])
            usados += len(filas)
            r.historia.append(Paragraph(
                f"<b>{_esc(s['nombre'])} · {_esc(sa['nombre'])}</b> — {sa['totales']['ninos']} niño(s)", ST_CELDA))
            r.tabla(['Niño', 'Concepto', 'Monto', 'Condon.', 'Pagado', 'Pagos (fecha · método · recibo · monto [cobró])', 'Falta', 'Estado'],
                    filas, [2.4, 3.2, 1.1, 1.1, 1.1, 5, 1.1, 1.3], derecha={2, 3, 4, 6},
                    resaltar=lambda i, fila: (COLOR_GRIS_CLARO if fila[1].startswith('Total de ')
                                              else COLOR_CORAL_CLARO if fila[7] == 'Vencido'
                                              else COLOR_TURQUESA_CLARO if fila[7] == 'Adelantado' else None),
                    total=['TOTAL SALA', '', num(sa['totales']['emitido']), num(sa['totales']['condonado']), '',
                           f"Recibido neto Bs. {num(sa['totales']['neto'])} · DEBE HOY Bs. {num(sa['totales']['deuda_hoy'])}"
                           f" · Por adelantado Bs. {num(sa['totales']['futuro'])}",
                           num(sa['totales']['saldo']), ''])
    if usados >= MAX_FILAS_DETALLE:
        r.nota(f'Por tamaño se cortó el detalle en unas {MAX_FILAS_DETALLE} filas; acorta el período o filtra por sala. '
               'El Excel trae todo sin recorte.')
    r.nota('El sistema registra quién cobró (el personal) y a qué niño; no guarda qué familiar entregó el dinero.')



def informe_economico(f, usuario):
    cobros = services.resumen_cobros_del_periodo(f.desde, f.hasta, f.sucursal)
    det = services.detalle_economico(f.desde, f.hasta, f.sucursal, f.sala)
    from inscripciones.services import resumen_financiero_rango
    caja = resumen_financiero_rango(f.desde, f.hasta, f.sucursal)
    cierre = services.cierre_caja(f.desde, f.hasta, f.sucursal)
    deudas = services.listar_deudas(f.sucursal)
    cm = caja['caja_mes']

    r = Informe('Económico', '', COLOR_VERDE_OSCURO, COLOR_VERDE_CLARO, usuario, horizontal=True, nombre_sucursal=_sucursal(f))
    r.filtros(_filtros_base(f, con_sala=True))
    r.cifras([
        ('Dinero que entró (neto)', bs(cm['neto']), f"{cm['cantidad_pagos']} cobro(s) · {cm['cantidad_devoluciones']} devolución(es)",
         COLOR_VERDE_OSCURO, COLOR_VERDE_CLARO),
        ('Cobros emitidos', bs(cobros['emitido']), f"{cobros['cantidad']} cobro(s) en el período", COLOR_TURQUESA_OSCURO, COLOR_TURQUESA_CLARO),
        ('Falta cobrar de lo emitido', bs(cobros['saldo']), f"{pct(cobros['porcentaje_cobrado'])} ya cobrado · incluye adelantados", COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('DEBE HOY', bs(deudas['monto']), f"{deudas['cantidad']} niño(s) no están al día", COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Emitido por adelantado', bs(caja['futuro']['monto']), f"{caja['futuro']['cantidad']} cobro(s) de ciclos futuros · NO es deuda", COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
    ])

    r.seccion('Dinero recibido por método de pago',
              'Lo que realmente entró y salió de caja en el período. Los abonos aplicados a días y los traspasos entre cuentas no se cuentan dos veces.')
    filas = [[m['etiqueta'], f"{m['cantidad_ingresos']}", num(m['ingresos']), f"{m['cantidad_devoluciones']}",
              num(m['devoluciones']), num(m['neto'])] for m in cierre['metodos']]
    t = cierre['total']
    r.tabla(['Método', 'Cobros', 'Recibido (Bs.)', 'Devol.', 'Devuelto (Bs.)', 'Neto (Bs.)'], filas,
            [3, 1.2, 2.2, 1.2, 2.2, 2.2], derecha={1, 2, 3, 4, 5},
            total=['TOTAL', f"{t['cantidad_ingresos']}", num(t['ingresos']), f"{t['cantidad_devoluciones']}",
                   num(t['devoluciones']), num(t['neto'])])

    if (f.hasta - f.desde).days <= 62 and len(cierre['por_dia']) > 1:
        r.seccion('Ingresos día por día')
        filas = [[date.fromisoformat(d['fecha']).strftime('%d/%m/%Y'),
                  *[num(d['metodos'].get(k)) for k, _ in METODOS], num(d['total']['neto'])] for d in cierre['por_dia']]
        r.tabla(['Fecha', *[e for _, e in METODOS], 'Total (Bs.)'], filas, [2.4, 2, 2, 2, 2], derecha={1, 2, 3, 4},
                total=['TOTAL', *[num(next((m['neto'] for m in cierre['metodos'] if m['metodo'] == k), CERO)) for k, _ in METODOS],
                       num(t['neto'])])

    r.seccion('Cobros emitidos en el período', 'Emitido = cobrado + condonado + falta cobrar. No incluye cobros anulados.')
    nombres_est = dict(Cobro.ESTADOS)
    filas = [[nombres_est[e], str(v['cantidad']), num(v['monto'])] for e, v in cobros['por_estado'].items() if v['cantidad']]
    r.tabla(['Estado', 'Cantidad', 'Monto (Bs.)'], filas, [4, 1.5, 2.5], derecha={1, 2})
    nombres_tipo = dict(Cobro.TIPOS)
    filas = [[nombres_tipo[k], str(v['cantidad']), num(v['emitido'])] for k, v in cobros['por_tipo'].items() if v['cantidad']]
    if filas:
        r.tabla(['Tipo de cobro', 'Cantidad', 'Emitido (Bs.)'], filas, [4, 1.5, 2.5], derecha={1, 2})
    filas = [['Emitido', num(cobros['emitido'])], ['Cobrado (neto de devoluciones)', num(cobros['cobrado'])],
             ['Condonado', num(cobros['condonado'])], ['Falta cobrar', num(cobros['saldo'])]]
    r.tabla(['Resumen', 'Bs.'], filas, [5, 2], derecha={1})

    _seccion_cartera(r, services.armar_cartera(caja, deudas))

    _detalle_economico_pdf(r, det, f)
    return r.construir(f'Informe económico · {f.etiqueta}'), f'informe_economico_{f.sufijo}.pdf', cobros['cantidad']


# ══════════════════════════════════════════════════════════════════
#  2. CIERRE DE CAJA
# ══════════════════════════════════════════════════════════════════
def cierre_de_caja(f, usuario):
    c = services.cierre_caja(f.desde, f.hasta, f.sucursal, f.usuario, f.metodo, con_detalle=True)
    por = {m['metodo']: m for m in c['metodos']}
    colores = {'efectivo': (COLOR_VERDE_OSCURO, COLOR_VERDE_CLARO, 'Efectivo en caja'),
               'transferencia': (COLOR_TURQUESA_OSCURO, COLOR_TURQUESA_CLARO, 'Transferencias a verificar en el banco'),
               'qr': (COLOR_VIOLETA_OSCURO, COLOR_VIOLETA_CLARO, 'Pagos QR a verificar en el banco')}

    r = Informe('Cierre de caja', '', COLOR_VIOLETA_OSCURO, COLOR_VIOLETA_CLARO, usuario, horizontal=True,
                nombre_sucursal=_sucursal(f))
    pares = _filtros_base(f)
    if f.usuario:
        pares.append(('Registrado por', _nombre(Usuario, f.usuario, 'nombre_completo') or '—'))
    if f.metodo:
        pares.append(('Método', dict(METODOS).get(f.metodo, f.metodo)))
    r.filtros(pares)

    items = []
    for k, etq in METODOS:
        m = por[k]
        col, claro, nota = colores[k]
        items.append((f'DEBE DEJAR EN {etq.upper()}', bs(m['neto']),
                      f"Recibido {num(m['ingresos'])} - devuelto {num(m['devoluciones'])}", col, claro))
    items.append(('TOTAL DEL PERÍODO', bs(c['total']['neto']),
                  f"{c['total']['cantidad_ingresos']} cobro(s) · {c['total']['cantidad_devoluciones']} devolución(es)",
                  COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO))
    r.cifras(items)
    r.nota('Efectivo: es el dinero que debe estar físicamente en la caja. Transferencia y QR: no están en la caja, '
           'se comprueban contra el extracto del banco. Una devolución en efectivo resta del efectivo. '
           'No se cuentan los abonos ya aplicados a días ni los traspasos entre cuentas de un mismo niño.')

    if len(c['por_dia']) > 1:
        r.seccion('Movimiento día por día')
        filas = [[date.fromisoformat(d['fecha']).strftime('%d/%m/%Y'), str(d['total']['cantidad_ingresos'] + d['total']['cantidad_devoluciones']),
                  *[num(d['metodos'].get(k)) for k, _ in METODOS], num(d['total']['neto'])] for d in c['por_dia']]
        r.tabla(['Fecha', 'Mov.', *[f'{e} (Bs.)' for _, e in METODOS], 'Total (Bs.)'], filas, [2.2, 1, 2, 2, 2, 2],
                derecha={1, 2, 3, 4, 5},
                total=['TOTAL', str(c['total']['cantidad_ingresos'] + c['total']['cantidad_devoluciones']),
                       *[num(por[k]['neto']) for k, _ in METODOS], num(c['total']['neto'])])

    if len(c['por_usuario']) > 1 or (c['por_usuario'] and not f.usuario):
        r.seccion('Por persona que registró el dinero', 'Para saber quién debe entregar cuánto.')
        filas = [[u['usuario'], *[num(u['metodos'].get(k)) for k, _ in METODOS], num(u['total']['neto'])] for u in c['por_usuario']]
        r.tabla(['Registró', *[f'{e} (Bs.)' for _, e in METODOS], 'Total (Bs.)'], filas, [3.2, 2, 2, 2, 2], derecha={1, 2, 3, 4})

    r.seccion('Detalle de cada movimiento')
    movs = c['movimientos'][:MAX_FILAS_DETALLE]
    nombres = dict(METODOS)
    filas = [[f"{m['fecha']:%d/%m/%Y} {_fecha_hora(m['creado'])[6:]}", m['tipo_display'], f"{m['recibo']:06d}" if m['recibo'] else '—',
              m['nino'], m['concepto'], nombres.get(m['metodo'], m['metodo']),
              num(m['monto']) if m['signo'] > 0 else '', num(m['monto']) if m['signo'] < 0 else '', m['usuario']] for m in movs]
    r.tabla(['Fecha y hora', 'Tipo', 'Recibo', 'Niño', 'Concepto', 'Método', 'Ingreso', 'Devol.', 'Registró'], filas,
            [1.7, 1.1, 0.9, 2.5, 3, 1.3, 1.1, 1.1, 1.7], derecha={6, 7}, centro={2},
            total=['', '', '', '', '', 'TOTALES', num(c['total']['ingresos']), num(c['total']['devoluciones']), ''],
            resaltar=lambda i, fila: COLOR_CORAL_CLARO if fila[1] == 'Devolución' else None,
            vacio='No hubo movimientos de dinero en este período.')
    if len(c['movimientos']) > MAX_FILAS_DETALLE:
        r.nota(f'Se muestran los primeros {MAX_FILAS_DETALLE} movimientos; los totales de arriba sí incluyen todos.')

    r.seccion('Conteo y firmas')
    contado = Table([[Paragraph('<b>Efectivo contado (Bs.):</b> ______________', ST_CELDA),
                      Paragraph('<b>Diferencia (Bs.):</b> ______________', ST_CELDA),
                      Paragraph('<b>Observaciones:</b> ______________________________', ST_CELDA)]],
                    colWidths=[r.ancho * .3, r.ancho * .25, r.ancho * .45])
    r.historia.append(contado)
    r.firmas(['Entrega (recepción)', 'Recibe (administración)'])
    return r.construir(f'Cierre de caja · {f.etiqueta}'), f'cierre_caja_{f.sufijo}.pdf', len(c['movimientos'])


def _txt_pagos_simple(pagos):
    partes = [f"{p['fecha']:%d/%m/%y} {p['metodo']}{' rec. ' + str(p['recibo']) if p['recibo'] else ''} Bs. {num(p['monto'])}"
              f"{' (abono)' if p['con_abono'] else ''}" for p in pagos]
    return ' · '.join(partes) if partes else 'Sin pagos'


# ══════════════════════════════════════════════════════════════════
#  3. ASISTENCIA
# ══════════════════════════════════════════════════════════════════
def informe_asistencia(f, usuario):
    res = services.resumen_asistencia(f.desde, f.hasta, f.sucursal, f.sala)
    d = services.detalle_asistencia(f)
    ninos = d['ninos']

    r = Informe('Asistencia', '', COLOR_TURQUESA_OSCURO, COLOR_TURQUESA_CLARO, usuario, horizontal=True,
                nombre_sucursal=_sucursal(f))
    pares = _filtros_base(f, con_sala=True)
    if f.estado:
        pares.append(('Detalle de', dict(Asistencia.ESTADOS).get(f.estado, f.estado)))
    r.filtros(pares)
    r.cifras([
        ('Asistencia', pct(res['porcentaje']), f"{res['presentes']} presentes de {res['total']} registros", COLOR_TURQUESA_OSCURO, COLOR_TURQUESA_CLARO),
        ('Presentes', str(res['presentes']), 'registros', COLOR_VERDE_OSCURO, COLOR_VERDE_CLARO),
        ('Ausentes justificados', str(res['justificados']), 'avisaron con permiso', COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('Ausentes sin justificar', str(res['ausentes']), 'faltas', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Niños con alerta', str(len(d['alertas'])), '3 o más faltas sin justificar', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Retiros no autorizados', str(len(d['retiros_no_autorizados'])), 'revisar con dirección',
         COLOR_CORAL_OSCURO if d['retiros_no_autorizados'] else COLOR_VERDE_OSCURO,
         COLOR_CORAL_CLARO if d['retiros_no_autorizados'] else COLOR_VERDE_CLARO),
        ('Niños con registros', str(len(ninos)), 'en el período', COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
        ('Días con registro', str(len(d['dias'])), 'días distintos', COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
    ])

    if len(d['sucursales']) > 1:
        r.seccion('Asistencia por sucursal')
        r.tabla(['Sucursal', 'Presentes', 'Justificados', 'Ausentes', 'Total', '% asistencia'],
                [[s['sucursal'], str(s['presentes']), str(s['justificados']), str(s['ausentes']), str(s['total']), pct(s['porcentaje'])]
                 for s in d['sucursales']], [4, 1.4, 1.4, 1.4, 1.2, 1.5], derecha={1, 2, 3, 4, 5})

    r.seccion('Asistencia por sala', 'Entrada y salida son el promedio de las horas registradas de los niños presentes.')
    filas = [[s['sucursal'], s['sala'], str(s['presentes']), str(s['justificados']), str(s['ausentes']), str(s['total']),
              pct(s['porcentaje']), s['hora_entrada'] or '—', s['hora_salida'] or '—'] for s in d['salas']]
    r.tabla(['Sucursal', 'Sala', 'Presentes', 'Justificados', 'Ausentes', 'Total', '% asistencia', 'Entrada prom.', 'Salida prom.'],
            filas, [2.4, 2.6, 1.3, 1.4, 1.3, 1.1, 1.4, 1.4, 1.4], derecha={2, 3, 4, 5, 6}, centro={7, 8},
            total=['TOTAL', '', str(res['presentes']), str(res['justificados']), str(res['ausentes']), str(res['total']),
                   pct(res['porcentaje']), '', ''],
            vacio='Sin registros de asistencia en este período.')

    if len(d['dias']) > 1:
        r.seccion('Asistencia día por día')
        dias_es = ['lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom']
        r.tabla(['Fecha', 'Día', 'Presentes', 'Justificados', 'Ausentes', 'Total', '% asistencia'],
                [[x['fecha'].strftime('%d/%m/%Y'), dias_es[x['fecha'].weekday()], str(x['presentes']), str(x['justificados']),
                  str(x['ausentes']), str(x['total']), pct(x['porcentaje'])] for x in d['dias']][:MAX_FILAS_DETALLE],
                [1.6, 0.8, 1.2, 1.3, 1.2, 1, 1.3], derecha={2, 3, 4, 5, 6}, centro={1},
                resaltar=lambda i, fila: COLOR_CORAL_CLARO if (d['dias'][i]['porcentaje'] or 100) < 60 else None)

    if d['alertas']:
        r.seccion('Niños con faltas a seguir', 'Tienen 3 o más faltas sin justificar en el período o 3 seguidas. '
                  'Conviene llamar al tutor.')
        r.tabla(['Niño', 'Sucursal', 'Sala', 'Faltas sin justificar', 'Máx. seguidas', 'Última falta', '% asistencia'],
                [[x['nino'], x['sucursal'], x['sala'], str(x['ausentes']), str(x['racha_max']),
                  x['ultima_falta'].strftime('%d/%m/%Y') if x['ultima_falta'] else '—', pct(x['porcentaje'])] for x in d['alertas']],
                [3.2, 2, 2, 1.6, 1.3, 1.5, 1.3], derecha={3, 4, 6}, centro={5})

    if d['motivos']:
        r.seccion('Motivos de ausencia', 'Cuántas veces se registró cada motivo (más frecuentes primero).')
        r.tabla(['Motivo', 'Tipo', 'Veces'], [[m['motivo'], m['tipo'], str(m['veces'])] for m in d['motivos'][:25]],
                [7, 2, 1], derecha={2})

    if d['retiros_no_autorizados']:
        r.seccion('Retiros no autorizados', 'Niños que se llevó alguien marcado como "retiro no autorizado".')
        r.tabla(['Fecha', 'Niño', 'Sala', 'Retiró', 'Hora', 'Observación'],
                [[x['fecha'].strftime('%d/%m/%Y'), x['nino'], x['sala'], x['retiro'], x['hora'] or '—', x['obs'] or ''] for x in d['retiros_no_autorizados']],
                [1.4, 3, 2, 2.6, 0.9, 4], centro={4},
                resaltar=lambda i, fila: COLOR_CORAL_CLARO)

    r.seccion('Asistencia de cada niño', 'Las filas en rojo claro son niños con asistencia menor al 60%.')
    filas = [[x['nino'], x['sucursal'], x['sala'], x['turno'], str(x['presentes']), str(x['justificados']), str(x['ausentes']),
              str(x['total']), pct(x['porcentaje']), str(x['racha_max']), x['hora_entrada'] or '—', x['hora_salida'] or '—']
             for x in ninos]
    r.tabla(['Niño', 'Sucursal', 'Sala', 'Turno', 'Pres.', 'Justif.', 'Aus.', 'Total', '%', 'Faltas seguidas', 'Entrada', 'Salida'], filas,
            [3.2, 1.8, 1.9, 1.6, 0.8, 0.9, 0.8, 0.9, 1, 1.1, 1, 1], derecha={4, 5, 6, 7, 8, 9}, centro={10, 11},
            resaltar=lambda i, fila: COLOR_CORAL_CLARO if (ninos[i]['porcentaje'] or 100) < 60 else None,
            vacio='Sin registros de asistencia en este período.')

    if f.estado:
        qs = list(services.consulta_asistencia(f)[:MAX_FILAS_DETALLE + 1])
        r.seccion(f"Detalle: {dict(Asistencia.ESTADOS).get(f.estado, f.estado)}")
        filas = [[a.fecha.strftime('%d/%m/%Y'), a.inscripcion.nino.nombre_completo, a.inscripcion.sala.nombre,
                  a.inscripcion.turno.nombre, services._hora(a.hora_entrada) or '—', services._hora(a.hora_salida) or '—',
                  a.entregado_por or '—', a.retirado_por or '—', a.motivo_ausencia or ''] for a in qs[:MAX_FILAS_DETALLE]]
        r.tabla(['Fecha', 'Niño', 'Sala', 'Turno', 'Entrada', 'Salida', 'Entregó', 'Retiró', 'Motivo de ausencia'], filas,
                [1.4, 2.8, 1.8, 1.6, 0.9, 0.9, 2, 2, 3], centro={4, 5}, vacio='Ningún registro con ese estado.')
        if len(qs) > MAX_FILAS_DETALLE:
            r.nota(f'Se muestran los primeros {MAX_FILAS_DETALLE} registros.')
    return r.construir(f'Asistencia · {f.etiqueta}'), f'asistencia_{f.sufijo}.pdf', len(ninos)


# ══════════════════════════════════════════════════════════════════
#  4. COBROS
# ══════════════════════════════════════════════════════════════════
def _tabla_grupo(r, titulo, nota, datos, etiqueta, tot):
    """Tabla 'por X' con cobros, emitido, condonado, cobrado y falta. datos: [(clave, valores)]."""
    r.seccion(titulo, nota)
    filas = [[etiqueta(k), str(v['cobros']), num(v['emitido']), num(v['condonado']), num(v['pagado']), num(v['saldo'])]
             for k, v in datos]
    r.tabla(['', 'Cobros', 'Emitido', 'Condonado', 'Cobrado', 'Falta cobrar'], filas, [3.2, 1, 1.5, 1.5, 1.5, 1.5],
            derecha={1, 2, 3, 4, 5},
            total=['TOTAL', str(sum(v['cobros'] for _, v in datos)), num(tot['emitido']), num(tot['condonado']),
                   num(tot['pagado']), num(tot['saldo'])] if datos else None)


def informe_cobros(f, usuario):
    d = services.detalle_cobros(f)
    filas_d = d['filas']
    recortado = len(filas_d) > MAX_FILAS_DETALLE
    t = d['totales']
    vencido = sum((v['saldo'] for k, v in d['por_tramo'] if 'de atraso' in k), CERO)
    ya_se_debe = t['saldo'] - t['futuro']

    r = Informe('Cobros', '', COLOR_NARANJA, COLOR_AMARILLO_CLARO, usuario, horizontal=True, nombre_sucursal=_sucursal(f))
    pares = _filtros_base(f, con_sala=True)
    if f.estado:
        pares.append(('Estado', dict(Cobro.ESTADOS).get(f.estado, f.estado)))
    if f.tipo:
        pares.append(('Tipo', dict(Cobro.TIPOS).get(f.tipo, f.tipo)))
    pares.append(('Fecha usada', 'fecha de emisión del cobro'))
    r.filtros(pares)
    r.cifras([
        ('Cobros', str(len(filas_d)), 'en la lista', COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
        ('Emitido', bs(t['emitido']), 'sin anulados', COLOR_TURQUESA_OSCURO, COLOR_TURQUESA_CLARO),
        ('Cobrado', bs(t['pagado']), 'neto de devoluciones', COLOR_VERDE_OSCURO, COLOR_VERDE_CLARO),
        ('Falta cobrar', bs(t['saldo']), 'saldo total de esta lista', COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('   de eso, ya se debe', bs(ya_se_debe), 'ciclos que ya empezaron', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('   de eso, por adelantado', bs(t['futuro']), 'ciclos futuros · NO es deuda aún', COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
        ('Ya vencido', bs(vencido), 'fecha de vencimiento pasada', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Condonado', bs(t['condonado']), 'perdonado a las familias', COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('% cobrado', pct(round(t['pagado'] * 100 / t['emitido'], 1) if t['emitido'] else None), 'de lo emitido', COLOR_VERDE_OSCURO, COLOR_VERDE_CLARO),
    ])

    if len(d['por_sucursal']) > 1:
        _tabla_grupo(r, 'Por sucursal', None, d['por_sucursal'], lambda k: k, t)
    _tabla_grupo(r, 'Por sala', None, d['por_sala'], lambda k: f'{k[0]} · {k[1]}', t)
    _tabla_grupo(r, 'Por tipo de cobro', None, d['por_tipo'], lambda k: k, t)
    r.seccion('Por estado', 'Los anulados se cuentan pero no suman dinero.')
    r.tabla(['Estado', 'Cobros', 'Emitido', 'Cobrado', 'Falta cobrar'],
            [[k, str(v['cobros']), num(v['emitido']), num(v['pagado']), num(v['saldo'])] for k, v in d['por_estado']],
            [3, 1, 1.5, 1.5, 1.5], derecha={1, 2, 3, 4})
    if d['por_tramo']:
        r.seccion('Antigüedad del saldo pendiente', 'Días de atraso desde el vencimiento. "Ya se debe, aún no vence" es un ciclo en curso '
              'sin pagar; "Por adelantado" es un ciclo que todavía no empieza y por eso NO cuenta como deuda.')
        r.tabla(['Tramo', 'Cobros con saldo', 'Falta cobrar'], [[k, str(v['cobros']), num(v['saldo'])] for k, v in d['por_tramo']],
                [3, 1.5, 1.5], derecha={1, 2})
    if d['por_metodo']:
        r.seccion('Cómo se pagó', 'Pagos de los cobros de esta lista, sin importar la fecha del pago.')
        r.tabla(['Método', 'Pagos', 'Monto'], [[k, str(v['cobros']), num(v['pagado'])] for k, v in d['por_metodo']],
                [3, 1.5, 1.5], derecha={1, 2})

    r.seccion('Lista de cobros con sus pagos', 'Situación: Pagado · Se debe (ciclo iniciado) · Vencido · Adelantado (ciclo futuro, '
              'azul claro: aún NO se debe). Rojo claro: vencido con saldo. Gris: anulado.')
    filas = []
    visibles = filas_d[:MAX_FILAS_DETALLE]
    for x in visibles:
        c = x['cobro']
        filas.append([c.fecha_emision.strftime('%d/%m/%y'), x['nino'], f"{x['sucursal']} · {x['sala']}", x['concepto'],
                      c.fecha_vencimiento.strftime('%d/%m/%y') if c.fecha_vencimiento else '—', num(c.monto_final),
                      num(c.monto_condonado) if c.monto_condonado else '', num(x['pagado']), num(x['saldo']),
                      f"{x['atraso']} d" if x['atraso'] else '', _txt_pagos_simple(x['pagos']),
                      'Anulado' if x['anulado'] else _SIT_CORTA[x['situacion']]])
    r.tabla(['Emisión', 'Niño', 'Sucursal · Sala', 'Concepto', 'Vence', 'Monto', 'Condon.', 'Pagado', 'Saldo', 'Atraso',
             'Pagos (fecha · método · recibo · monto)', 'Situación'], filas,
            [1.6, 2, 1.8, 2.2, 1.6, 1.3, 1.4, 1.3, 1.3, 1.1, 3, 1.5], derecha={5, 6, 7, 8, 9},
            resaltar=lambda i, fila: (COLOR_GRIS_CLARO if visibles[i]['anulado']
                                      else COLOR_CORAL_CLARO if visibles[i]['atraso']
                                      else COLOR_TURQUESA_CLARO if visibles[i]['situacion'] == 'futuro' else None),
            total=['', '', '', 'TOTALES', '', num(t['emitido']), num(t['condonado']), num(t['pagado']), num(t['saldo']), '', '', ''],
            vacio='No hay cobros con esos filtros.')
    if recortado:
        r.nota(f'Se muestran los primeros {MAX_FILAS_DETALLE} cobros; los totales de arriba sí incluyen todos. El Excel trae todo.')
    if d['incongruentes']['cantidad']:
        r.nota(f"ATENCIÓN: {d['incongruentes']['cantidad']} cobro(s) de esta lista figuran como PAGADOS pero aún tienen saldo por "
               f"Bs. {num(d['incongruentes']['monto'])}. La pantalla de Cobros no los cuenta como pendientes; conviene revisarlos "
               '(¿falta un pago, o se cambió el monto después de cobrar?). Se ven en la lista con su saldo.')
    r.seccion('Cómo leer estas cifras')
    r.tabla(['Término', 'Qué significa'], [[a, b] for a, b in services.GLOSARIO_COBRANZA], [3.6, 10.5])
    return r.construir(f'Cobros · {f.etiqueta}'), f'cobros_{f.sufijo}.pdf', len(filas_d)


# ══════════════════════════════════════════════════════════════════
#  5. DEUDAS
# ══════════════════════════════════════════════════════════════════
def informe_deudas(f, usuario):
    d = services.detalle_deudas(f.sucursal, f.sala)
    filas_d = d['filas']
    mayor = filas_d[0] if filas_d else None
    r = Informe('Deudas', '', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO, usuario, horizontal=True, nombre_sucursal=_sucursal(f))
    r.filtros([('Situación', f'al {date.today():%d/%m/%Y}'), *_filtros_base(f, con_sala=True, con_periodo=False)])
    r.cifras([
        ('Niños con deuda', str(d['cantidad']), 'no están al día', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Total que deben', bs(d['monto']), 'suma de todas las deudas', COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('Deuda promedio', bs(d['monto'] / d['cantidad']) if d['cantidad'] else bs(0), 'por niño', COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
        ('Mayor deuda', bs(mayor['debe']) if mayor else bs(0), mayor['nino'] if mayor else 'Nadie debe', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Emitido por adelantado', bs(d['adelantado']), 'de estos niños · NO es deuda aún', COLOR_TEXTO_PRINCIPAL, COLOR_GRIS_CLARO),
    ])
    r.nota('Se cobra por adelantado: en "por día" cuentan los días acordados o asistidos sin pagar; en "mensual", las '
           'mensualidades ya iniciadas sin pagar. También suma lo que quedó debiendo en una inscripción anterior. '
           'Mientras haya deuda no se puede cambiar de modalidad. Las mensualidades de meses que todavía no empiezan '
           'pueden estar ya creadas en el sistema, pero NO se cuentan aquí: se muestran aparte como "por adelantado".')

    r.seccion('Deuda por sucursal y sala')
    filas = [[f'{k[0]} · {k[1]}', str(v['ninos']), num(v['debe'])] for k, v in d['por_sala']]
    r.tabla(['Sucursal · Sala', 'Niños', 'Debe (Bs.)'], filas, [5, 1, 1.5], derecha={1, 2},
            total=['TOTAL', str(d['cantidad']), num(d['monto'])], vacio='Todos los niños están al día.')
    if d['por_tramo']:
        r.seccion('Antigüedad de la deuda', 'Según el cobro más atrasado de cada niño. "Ya se debe, aún no vence": el ciclo '
                  'ya empezó y no está pagado, pero todavía no llegó la fecha de vencimiento (el fin del ciclo).')
        r.tabla(['Tramo', 'Niños', 'Debe (Bs.)'], [[k, str(v['ninos']), num(v['debe'])] for k, v in d['por_tramo']],
                [4, 1, 1.5], derecha={1, 2})

    r.seccion('Niños con deuda, de mayor a menor', 'Con cada cobro pendiente y cómo contactar a la familia. '
              'Rojo claro: tiene un cobro vencido.')
    filas = []
    for x in filas_d[:MAX_FILAS_DETALLE]:
        pend = ' · '.join(f"{p['concepto']} vence {p['vencimiento']:%d/%m/%y} Bs. {num(p['saldo'])}"
                          + (f" ({p['atraso']} d de atraso)" if p['atraso'] else '') for p in x['pendientes'])
        if x['sin_cobro_emitido'] > 0:
            pend += (' · ' if pend else '') + f"Bs. {num(x['sin_cobro_emitido'])} de días/periodos aún sin cobro emitido"
        contactos = ' · '.join(f"{c['nombre']} ({c['parentesco']}) {c['telefono']}" + (f" / {c['alterno']}" if c['alterno'] else '')
                               for c in x['contactos']) or '—'
        filas.append([x['nino'], f"{x['sucursal']} · {x['sala']}", x['modalidad'], num(x['propia']), num(x['anterior']),
                      num(x['debe']), f"{x['atraso']} d" if x['atraso'] else '', pend or x['detalle'] or '—', contactos])
    visibles = filas_d[:MAX_FILAS_DETALLE]
    for fila, x in zip(filas, visibles):
        fila.insert(7, num(x['adelantado']) if x['adelantado'] else '')
    r.tabla(['Niño', 'Sucursal · Sala', 'Modalidad', 'Actual', 'Anterior', 'Debe (Bs.)', 'Atraso', 'Adelantado (no es deuda)',
             'Cobros pendientes', 'Contactos'],
            filas, [2.1, 1.9, 1.5, 1.1, 1.2, 1.3, 1, 1.5, 3.6, 3], derecha={3, 4, 5, 6, 7},
            resaltar=lambda i, fila: COLOR_CORAL_CLARO if visibles[i]['atraso'] else None,
            total=['', '', '', '', 'TOTAL', num(d['monto']), '', num(d['adelantado']), '', ''], vacio='Todos los niños están al día.')
    if len(filas_d) > MAX_FILAS_DETALLE:
        r.nota(f'Se muestran los primeros {MAX_FILAS_DETALLE} niños.')
    if f.sala:
        r.nota('Este informe está filtrado por sala. Para conciliar con "Por cobrar" de Reportes y Cobros, descárgalo sin filtro de sala.')
    else:
        from inscripciones.services import resumen_financiero_rango
        hoy = date.today()
        caja = resumen_financiero_rango(hoy, hoy, f.sucursal)
        _seccion_cartera(r, services.armar_cartera(caja, {'monto': d['monto'], 'cantidad': d['cantidad']}),
                         titulo='Por qué "Por cobrar" es mayor que esta deuda')
    return r.construir(f'Deudas · {date.today():%d/%m/%Y}'), f'deudas_{date.today():%Y-%m-%d}.pdf', d['cantidad']


# ══════════════════════════════════════════════════════════════════
#  6. NIÑOS INSCRITOS
# ══════════════════════════════════════════════════════════════════
def informe_ninos(f, usuario):
    d = services.detalle_ninos(f)
    filas_d = d['filas']
    r = Informe('Niños inscritos', '', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO, usuario, horizontal=True, nombre_sucursal=_sucursal(f))
    r.filtros([('Situación', f'al {date.today():%d/%m/%Y}'), *_filtros_base(f, con_sala=True, con_periodo=False)])
    r.cifras([
        ('Niños inscritos', str(len(filas_d)), 'inscripciones activas', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Con alergias o salud', str(d['con_salud']), 'revisar antes de las comidas', COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('Con deuda', str(d['con_deuda']), 'ya deben (no cuenta lo emitido por adelantado)', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Plan Misael', str(d['con_plan_misael']), 'con plan del Centro Misael', COLOR_VIOLETA_OSCURO, COLOR_VIOLETA_CLARO),
    ])
    r.seccion('Ocupación por sala', 'Niños inscritos frente a la capacidad máxima de cada sala.')
    r.tabla(['Sucursal', 'Sala', 'Inscritos', 'Capacidad', 'Lugares libres', 'Ocupación'],
            [[o['sucursal_nombre'], o['sala_nombre'], str(o['inscritos']), str(o['capacidad']),
              str(max(o['capacidad'] - o['inscritos'], 0)), pct(o['porcentaje'])] for o in d['ocupacion']],
            [2.6, 2.6, 1.2, 1.2, 1.4, 1.2], derecha={2, 3, 4, 5},
            resaltar=lambda i, fila: COLOR_CORAL_CLARO if (d['ocupacion'][i]['porcentaje'] or 0) > 100 else None,
            vacio='No hay salas activas con esos filtros.')
    r.seccion('Resumen')
    resumen = ([['Turno', f'{k[0]} · {k[1]}', str(v)] for k, v in d['por_turno']]
               + [['Modalidad de pago', k, str(v)] for k, v in d['por_modalidad']]
               + [['Género', k, str(v)] for k, v in d['por_genero']]
               + [['Edad', k, str(v)] for k, v in d['por_edad']])
    r.tabla(['Agrupado por', 'Valor', 'Niños'], resumen, [2, 4, 1], derecha={2})
    if d['sin_tutor']:
        r.nota('ATENCIÓN: sin tutor registrado: ' + ', '.join(x['nino'].nombre_completo for x in d['sin_tutor']))

    r.seccion('Listado completo', 'Amarillo: tiene alergias, condiciones o medicación. Rojo claro: tiene deuda. "Debe" es lo que ya '
              'corresponde pagar según el cobro por adelantado; las mensualidades de meses futuros no cuentan.')
    filas = []
    for x in filas_d:
        i, n = x['inscripcion'], x['nino']
        tut = ' · '.join(f"{t['nombre']} ({t['parentesco']}){' - principal' if t['principal'] else ''} {t['telefono']}"
                         f"{' / ' + t['alterno'] if t['alterno'] else ''}{'' if t['puede_retirar'] else ' [NO retira]'}"
                         for t in x['tutores']) or 'SIN TUTOR'
        filas.append([n.nombre_completo, f"{x['edad']} ({n.fecha_nacimiento:%d/%m/%Y})", n.get_genero_display()[:1],
                      f'{i.sucursal.nombre} · {i.sala.nombre}', i.turno.nombre, i.get_modalidad_pago_display(),
                      i.fecha_inicio.strftime('%d/%m/%y'), x['salud'] or '—', tut,
                      f"Debe {num(x['debe'])}" if x['debe'] > 0 else 'Al día'])
    r.tabla(['Niño', 'Edad (nac.)', 'Gén.', 'Sucursal · Sala', 'Turno', 'Modalidad', 'Inscrito desde', 'Salud', 'Tutores', 'Pago'],
            filas[:MAX_FILAS_DETALLE], [2.2, 2.1, 0.9, 2.1, 1.3, 1.6, 1.2, 2.6, 4.2, 1.3], centro={2},
            resaltar=lambda i, fila: (COLOR_CORAL_CLARO if filas_d[i]['debe'] > 0
                                      else COLOR_AMARILLO_CLARO if filas_d[i]['salud'] else None),
            vacio='No hay niños inscritos con esos filtros.')
    return r.construir(f'Niños inscritos · {date.today():%d/%m/%Y}'), f'ninos_{date.today():%Y-%m-%d}.pdf', len(filas_d)


# ══════════════════════════════════════════════════════════════════
#  7. INVENTARIO
# ══════════════════════════════════════════════════════════════════
def informe_inventario(f, usuario):
    d = services.detalle_inventario(f)
    items, movs = d['items'], d['movimientos']
    r = Informe('Inventario', '', COLOR_VIOLETA_OSCURO, COLOR_VIOLETA_CLARO, usuario, horizontal=True, nombre_sucursal=_sucursal(f))
    r.filtros([('Stock', f'al {date.today():%d/%m/%Y}'), ('Movimientos', f.etiqueta), ('Sucursal', _sucursal(f))])
    r.cifras([
        ('Ítems', str(len(items)), 'activos', COLOR_VIOLETA_OSCURO, COLOR_VIOLETA_CLARO),
        ('Agotados', str(len(d['agotados'])), 'stock en cero', COLOR_CORAL_OSCURO, COLOR_CORAL_CLARO),
        ('Por reponer', str(len(d['bajos'])), 'igual o menor al mínimo', COLOR_NARANJA, COLOR_AMARILLO_CLARO),
        ('Movimientos', str(len(movs)), 'en el período', COLOR_TURQUESA_OSCURO, COLOR_TURQUESA_CLARO),
    ])
    r.seccion('Resumen por sucursal y categoría')
    r.tabla(['Sucursal', 'Categoría', 'Ítems', 'Unidades en stock', 'Por reponer'],
            [[k[0], k[1], str(v['items']), str(v['unidades']), str(v['bajos'])] for k, v in d['categorias']],
            [2.6, 2.6, 1, 1.6, 1.3], derecha={2, 3, 4}, vacio='No hay ítems de inventario.')

    if d['agotados'] or d['bajos']:
        r.seccion('Lista de reposición', 'Primero los agotados, luego los que están en el mínimo o por debajo.')
        r.tabla(['Sucursal', 'Ítem', 'Categoría', 'Stock', 'Mínimo', 'Faltan para el mínimo', 'Situación'],
                [[i.sucursal.nombre, i.nombre, i.get_categoria_display(), f'{i.stock_actual} {i.unidad}', str(i.stock_minimo),
                  str(max(i.stock_minimo - i.stock_actual, 0)), 'AGOTADO' if i.stock_actual == 0 else 'Por reponer']
                 for i in d['agotados'] + d['bajos']],
                [2.2, 3.2, 2, 1.6, 1, 1.6, 1.3], derecha={4, 5}, centro={6},
                resaltar=lambda i, fila: COLOR_CORAL_CLARO if fila[6] == 'AGOTADO' else COLOR_AMARILLO_CLARO)

    r.seccion('Stock actual y movimiento del período', 'Entradas y salidas del período elegido. Ajuste: diferencia que dejó un ajuste de inventario.')
    filas = []
    for i in items:
        m = d['por_item'].get(i.id, {})
        filas.append([i.sucursal.nombre, i.nombre, i.get_categoria_display(), i.unidad, str(i.stock_actual), str(i.stock_minimo),
                      str(m.get('entradas', 0)) if m else '—', str(m.get('salidas', 0)) if m else '—',
                      f"{m.get('ajuste', 0):+d}" if m and m.get('ajuste') else '—',
                      'Agotado' if i.stock_actual == 0 else 'Reponer' if i.alerta_stock_bajo else 'Ok'])
    r.tabla(['Sucursal', 'Ítem', 'Categoría', 'Unidad', 'Stock', 'Mínimo', 'Entradas', 'Salidas', 'Ajustes', 'Estado'], filas,
            [2, 3.2, 2, 1.4, 0.9, 0.9, 1, 1, 0.9, 1.1], derecha={4, 5, 6, 7, 8}, centro={9},
            resaltar=lambda i, fila: COLOR_CORAL_CLARO if fila[9] in ('Agotado', 'Reponer') else None,
            vacio='No hay ítems de inventario.')

    r.seccion('Detalle de movimientos del período')
    r.tabla(['Fecha', 'Sucursal', 'Ítem', 'Tipo', 'Cantidad', 'Stock antes → después', 'Motivo', 'Registró'],
            [[m['fecha'].strftime('%d/%m/%Y'), m['sucursal'], m['item'], m['tipo'],
              (f"+{m['cantidad']}" if m['tipo_clave'] == 'entrada' else f"-{m['cantidad']}" if m['tipo_clave'] == 'salida'
               else f"= {m['cantidad']}") + f" {m['unidad']}",
              f"{m['anterior']} → {m['resultante']}" if m['anterior'] is not None and m['resultante'] is not None else '—',
              m['motivo'], m['usuario']] for m in movs[:MAX_FILAS_DETALLE]],
            [1.3, 1.8, 2.8, 2.3, 1.4, 1.7, 3.4, 1.8], derecha={4}, centro={5},
            vacio='No hubo movimientos de inventario en este período.')
    if d['sin_movimiento'] and movs:
        r.nota(f"{len(d['sin_movimiento'])} ítem(s) no tuvieron ningún movimiento en el período.")
    return r.construir(f'Inventario · {date.today():%d/%m/%Y}'), f'inventario_{date.today():%Y-%m-%d}.pdf', len(items)


GENERADORES = {
    'informe-economico': informe_economico,
    'cierre-caja': cierre_de_caja,
    'asistencia': informe_asistencia,
    'cobros': informe_cobros,
    'deudas': informe_deudas,
    'ninos': informe_ninos,
    'inventario': informe_inventario,
}
