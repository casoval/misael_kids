"""
Informe económico detallado: sucursal > sala > niño > cada cobro con sus pagos,
lo que falta y lo que se debe hoy. Mismo dato en servicio, CSV (Excel) y PDF.
"""
from datetime import date, timedelta
from decimal import Decimal

from inscripciones.models import Cobro, Devolucion, Pago
from . import services
from .tests import leer_csv
from .tests_cierre_pdf import CajaBase, URL_EXPORT, URL_PDF

D = lambda x: Decimal(str(x))  # noqa: E731


class InformeEconomicoDetalleTests(CajaBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.directora)
        self.mes_ant = date(self.hoy.year, self.hoy.month, 1) - timedelta(days=1)
        self.mes_ant = self.mes_ant.replace(day=1)

    def mensualidad(self, insc, inicio, monto=650):
        return Cobro.objects.create(
            inscripcion=insc, tipo=Cobro.TIPO_MENSUALIDAD, periodo=f'{inicio}', periodo_inicio=inicio,
            periodo_fin=inicio + timedelta(days=30), monto_base=monto, monto_final=monto,
            fecha_vencimiento=inicio + timedelta(days=30))

    def detalle(self, **kw):
        kw.setdefault('desde', self.hoy.replace(day=1))
        kw.setdefault('hasta', self.hoy)
        return services.detalle_economico(kw['desde'], kw['hasta'], kw.get('sucursal'), kw.get('sala'))

    def test_agrupa_por_sucursal_sala_y_nino_con_sus_pagos(self):
        c = self.mensualidad(self.insc1, self.hoy.replace(day=1))
        Pago.objects.create(cobro=c, monto=200, metodo_pago='efectivo', fecha_pago=self.hoy, registrado_por=self.admin)
        Pago.objects.create(cobro=c, monto=300, metodo_pago='qr', fecha_pago=self.hoy, registrado_por=self.admin)
        det = self.detalle()
        self.assertEqual([s['nombre'] for s in det['sucursales']], ['Camacho'])
        sala = det['sucursales'][0]['salas'][0]
        self.assertEqual(sala['nombre'], 'Sala Cuna')
        nino = next(n for n in sala['ninos'] if n['nino'].startswith('Anthony'))
        cobro = nino['cobros'][0]
        self.assertIn('Mensualidad', cobro['concepto'])
        self.assertEqual([(p['metodo'], p['monto']) for p in cobro['pagos']], [('efectivo', D(200)), ('qr', D(300))])
        self.assertEqual(cobro['pagado'], D(500))
        self.assertEqual(cobro['saldo'], D(150))
        self.assertEqual(nino['totales']['emitido'], D(650))
        self.assertEqual(nino['totales']['neto'], D(500))

    def test_el_dinero_recibido_cuadra_con_el_cierre_de_caja(self):
        self.pago(self.insc1, 40, metodo='qr')
        self.abono(self.insc2, 100)
        c = self.mensualidad(self.insc1, self.hoy.replace(day=1))
        Pago.objects.create(cobro=c, monto=300, fecha_pago=self.hoy, registrado_por=self.admin)
        Devolucion.objects.create(cobro=c, monto=20, fecha=self.hoy, motivo='error', registrado_por=self.admin)
        det = self.detalle()
        cierre = services.cierre_caja(self.hoy.replace(day=1), self.hoy)
        self.assertEqual(det['totales']['ingresos'], cierre['total']['ingresos'])
        self.assertEqual(det['totales']['neto'], cierre['total']['neto'])

    def test_pago_de_una_mensualidad_de_otro_mes_aparece_en_el_periodo(self):
        c = self.mensualidad(self.insc1, self.mes_ant)
        Pago.objects.create(cobro=c, monto=650, fecha_pago=self.hoy, registrado_por=self.admin)
        nino = next(n for s in self.detalle()['sucursales'] for sa in s['salas'] for n in sa['ninos']
                    if n['nino'].startswith('Anthony'))
        self.assertEqual(len(nino['cobros']), 1)
        self.assertEqual(nino['totales']['neto'], D(650))

    def test_los_ninos_con_deuda_salen_aunque_no_tengan_movimiento(self):
        self.mensualidad(self.insc2, self.mes_ant)        # nada pagado → debe
        from inscripciones.models import Inscripcion
        Inscripcion.objects.filter(pk=self.insc2.pk).update(modalidad_pago='mensual', fecha_inicio=self.mes_ant)
        det = self.detalle(desde=self.hoy, hasta=self.hoy)
        nombres = [n['nino'] for s in det['sucursales'] for sa in s['salas'] for n in sa['ninos']]
        self.assertTrue(any(x.startswith('Valentina') for x in nombres))

    def test_filtra_por_sucursal_y_sala(self):
        self.pago(self.insc1, 40)
        self.assertEqual(self.detalle(sucursal=self.suc2.id)['totales']['neto'], D(0))
        self.assertEqual(self.detalle(sala=self.sala.id)['totales']['neto'], D(40))

    def test_csv_trae_una_fila_por_pago_y_cuadra(self):
        c = self.mensualidad(self.insc1, self.hoy.replace(day=1))
        Pago.objects.create(cobro=c, monto=200, metodo_pago='efectivo', fecha_pago=self.hoy, registrado_por=self.admin)
        Pago.objects.create(cobro=c, monto=300, metodo_pago='qr', fecha_pago=self.hoy, registrado_por=self.admin)
        r = self.client.get(f'{URL_EXPORT}informe-economico/?desde={self.hoy.replace(day=1)}&hasta={self.hoy}')
        self.assertEqual(r.status_code, 200)
        filas = leer_csv(r)
        cab = filas[0]
        self.assertEqual(len(set(len(f) for f in filas)), 1, 'todas las filas con las mismas columnas')
        pagos = [f for f in filas[1:] if f[cab.index('Movimiento')] == 'Pago']
        self.assertEqual(sorted(f[cab.index('Monto del movimiento')] for f in pagos), ['200.00', '300.00'])
        self.assertIn('Mensualidad', pagos[0][cab.index('Concepto')])

    def test_pdf_se_genera_con_detalle_y_la_recepcionista_no_descarga(self):
        self.mensualidad(self.insc1, self.hoy.replace(day=1))
        self.pago(self.insc2, 40)
        self.abono(self.insc1, 50)
        r = self.client.get(f'{URL_PDF}informe-economico/?desde={self.hoy.replace(day=1)}&hasta={self.hoy}')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.client.force_authenticate(self.recepcionista)
        self.assertEqual(self.client.get(f'{URL_PDF}informe-economico/').status_code, 403)
        self.assertEqual(self.client.get(f'{URL_EXPORT}informe-economico/').status_code, 403)
