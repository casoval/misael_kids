"""
Detalle de los reportes de asistencia, cobros, deudas, niños e inventario:
los cálculos (services.detalle_*), los CSV ampliados y que los PDF se generen con datos reales.
"""
from datetime import timedelta
from decimal import Decimal

from asistencia.models import Asistencia
from inscripciones.models import Cobro, Pago
from inventario.models import ItemInventario, MovimientoInventario

from . import services
from .services import Filtros
from .tests import leer_csv
from .tests_cierre_pdf import CajaBase, URL_EXPORT, URL_PDF

D = lambda x: Decimal(str(x))  # noqa: E731


class DetalleReportesBase(CajaBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.directora)
        Asistencia.objects.all().delete()      # cada test arma su propia asistencia
        self.ini = self.hoy.replace(day=1)
        self.f = Filtros(desde=self.ini, hasta=self.hoy)

    def asis(self, insc, dias_atras, estado, **kw):
        return Asistencia.objects.create(inscripcion=insc, fecha=self.hoy - timedelta(days=dias_atras), estado=estado, **kw)

    def cobro(self, insc, monto=650, vence_hace=0, tipo=Cobro.TIPO_MENSUALIDAD, **kw):
        ini = self.hoy - timedelta(days=vence_hace + 30)
        return Cobro.objects.create(inscripcion=insc, tipo=tipo, periodo=str(ini), periodo_inicio=ini,
                                    periodo_fin=ini + timedelta(days=30), monto_base=monto, monto_final=monto,
                                    fecha_vencimiento=self.hoy - timedelta(days=vence_hace), **kw)

    def pdf(self, tipo, extra=''):
        r = self.client.get(f'{URL_PDF}{tipo}/?desde={self.ini}&hasta={self.hoy}{extra}')
        self.assertEqual(r.status_code, 200, getattr(r, 'data', ''))
        self.assertTrue(r.content.startswith(b'%PDF'))
        return r

    def csv(self, tipo):
        r = self.client.get(f'{URL_EXPORT}{tipo}/?desde={self.ini}&hasta={self.hoy}')
        self.assertEqual(r.status_code, 200)
        filas = leer_csv(r)
        self.assertEqual(len(set(len(x) for x in filas)), 1, 'todas las filas con las mismas columnas')
        return filas


class AsistenciaDetalleTests(DetalleReportesBase):
    def test_faltas_seguidas_motivos_y_retiros(self):
        P, A, J = Asistencia.ESTADO_PRESENTE, Asistencia.ESTADO_AUSENTE, Asistencia.ESTADO_AUSENTE_JUSTIFICADO
        # insc1: 3 faltas seguidas sin justificar + 1 justificada con motivo; insc2: presente con retiro no autorizado
        for d in (1, 2, 3):
            self.asis(self.insc1, d, A, motivo_ausencia='Viaje')
        self.asis(self.insc1, 4, J, motivo_ausencia='Gripe')
        self.asis(self.insc2, 1, P, retirado_por='Un desconocido', retiro_autorizado=False)
        d = services.detalle_asistencia(Filtros(desde=self.hoy - timedelta(days=10), hasta=self.hoy))
        n1 = next(n for n in d['ninos'] if n['nino'].startswith('Anthony'))
        self.assertEqual((n1['ausentes'], n1['justificados'], n1['racha_max']), (3, 1, 3))
        self.assertEqual([a['nino'] for a in d['alertas']], [n1['nino']])
        self.assertEqual({(m['motivo'], m['veces']) for m in d['motivos']}, {('Viaje', 3), ('Gripe', 1)})
        self.assertEqual(d['retiros_no_autorizados'][0]['retiro'], 'Un desconocido')
        self.assertEqual(d['total_registros'], 5)

    def test_pdf_y_csv(self):
        self.asis(self.insc1, 1, Asistencia.ESTADO_AUSENTE, motivo_ausencia='Viaje')
        self.asis(self.insc2, 1, Asistencia.ESTADO_PRESENTE, retirado_por='Otro', retiro_autorizado=False)
        self.pdf('asistencia')
        self.pdf('asistencia', '&estado=ausente')
        cab = self.csv('asistencia')[0]
        self.assertIn('Registró', cab)


class CobrosDetalleTests(DetalleReportesBase):
    def test_pagos_atraso_y_antiguedad(self):
        c1 = self.cobro(self.insc1, 650, vence_hace=45)      # vencido hace 45 días, pagó 200
        Pago.objects.create(cobro=c1, monto=200, metodo_pago='qr', fecha_pago=self.hoy, registrado_por=self.admin)
        c2 = self.cobro(self.insc2, 650, vence_hace=0)       # vence hoy: no está atrasado
        Pago.objects.create(cobro=c2, monto=650, metodo_pago='efectivo', fecha_pago=self.hoy, registrado_por=self.admin)
        f = Filtros(desde=self.hoy - timedelta(days=90), hasta=self.hoy)
        d = services.detalle_cobros(f)
        x1 = next(x for x in d['filas'] if x['cobro'].id == c1.id)
        self.assertEqual((x1['pagado'], x1['saldo'], x1['atraso']), (D(200), D(450), 45))
        self.assertEqual(dict((k, v['saldo']) for k, v in d['por_tramo']), {'31 a 60 días de atraso': D(450)})
        self.assertEqual(d['totales']['emitido'], D(1300))
        self.assertEqual(d['totales']['pagado'], D(850))
        self.assertEqual({k: v['pagado'] for k, v in d['por_metodo']}, {'QR': D(200), 'Efectivo': D(650)})

    def test_pdf_y_csv_traen_los_pagos(self):
        c = self.cobro(self.insc1, 650, vence_hace=10)
        Pago.objects.create(cobro=c, monto=300, metodo_pago='qr', fecha_pago=self.hoy, numero_recibo=77, registrado_por=self.admin)
        Cobro.objects.filter(pk=c.pk).update(fecha_emision=self.hoy)
        self.pdf('cobros')
        filas = self.csv('cobros')
        cab = filas[0]
        fila = next(x for x in filas[1:] if x[cab.index('Concepto')])
        self.assertIn('rec. 77', fila[cab.index('Pagos (fecha · método · recibo · monto)')])
        self.assertEqual(fila[cab.index('Días de atraso')], '10')


class DeudasNinosInventarioTests(DetalleReportesBase):
    def test_deudas_con_cobros_pendientes_y_contactos(self):
        from inscripciones.models import Inscripcion
        Inscripcion.objects.filter(pk=self.insc1.pk).update(modalidad_pago='mensual', fecha_inicio=self.hoy - timedelta(days=60))
        self.cobro(self.insc1, 650, vence_hace=20)
        d = services.detalle_deudas()
        x = next(x for x in d['filas'] if x['nino'].startswith('Anthony'))
        self.assertEqual(x['atraso'], 20)
        self.assertEqual(x['pendientes'][0]['saldo'], D(650))
        self.assertEqual(x['contactos'][0]['telefono'], '70000000')
        self.assertTrue(any(k == '1 a 30 días de atraso' for k, _ in d['por_tramo']))
        self.pdf('deudas')
        cab = self.csv('deudas')[0]
        self.assertIn('Contactos (nombre · parentesco · teléfono)', cab)

    def test_ninos_con_salud_deuda_y_ocupacion(self):
        self.nino1.alergias = 'Maní'
        self.nino1.condiciones_medicas = 'Asma'
        self.nino1.save()
        d = services.detalle_ninos(self.f)
        self.assertEqual(d['con_salud'], 1)
        n1 = next(x for x in d['filas'] if x['nino'].id == self.nino1.id)
        self.assertIn('Alergias: Maní', n1['salud'])
        self.assertIn('Asma', n1['salud'])
        self.assertTrue(d['ocupacion'])
        self.pdf('ninos')
        cab = self.csv('ninos')[0]
        self.assertEqual(cab[-1], 'Tutores (nombre · parentesco · teléfono)')
        self.assertIn('Condiciones médicas', cab)

    def test_inventario_con_movimientos_del_periodo(self):
        item = ItemInventario.objects.create(sucursal=self.suc, nombre='Pañales', categoria='limpieza', unidad='paquetes',
                                             stock_actual=2, stock_minimo=5)
        vacio = ItemInventario.objects.create(sucursal=self.suc, nombre='Tizas', categoria='otro', unidad='cajas',
                                              stock_actual=0, stock_minimo=1)
        MovimientoInventario.objects.create(item=item, fecha=self.hoy, tipo='entrada', cantidad=10, motivo='Compra',
                                            stock_anterior=0, stock_resultante=10, registrado_por=self.admin)
        MovimientoInventario.objects.create(item=item, fecha=self.hoy, tipo='salida', cantidad=8, motivo='Uso',
                                            stock_anterior=10, stock_resultante=2, registrado_por=self.admin)
        d = services.detalle_inventario(self.f)
        self.assertEqual(d['por_item'][item.id]['entradas'], 10)
        self.assertEqual(d['por_item'][item.id]['salidas'], 8)
        self.assertEqual([i.nombre for i in d['agotados']], ['Tizas'])
        self.assertEqual([i.nombre for i in d['bajos']], ['Pañales'])
        self.assertEqual(d['sin_movimiento'], [vacio])
        self.pdf('inventario')
        filas = self.csv('inventario')
        cab = filas[0]
        pan = next(x for x in filas[1:] if x[cab.index('Ítem')] == 'Pañales')
        self.assertEqual((pan[cab.index('Entradas del período')], pan[cab.index('Salidas del período')]), ('10', '8'))
