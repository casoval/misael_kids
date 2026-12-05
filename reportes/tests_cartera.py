"""
"Por cobrar" vs "Debe hoy": lo que ya se debe (ciclos iniciados) se separa de lo emitido por adelantado
(ciclos futuros), y todas las pantallas/informes dicen lo mismo.
"""
from datetime import timedelta
from decimal import Decimal

from inscripciones.models import Cobro, Inscripcion, Pago

from . import services
from .tests import leer_csv
from .tests_cierre_pdf import CajaBase, URL_EXPORT, URL_PDF

D = lambda x: Decimal(str(x))  # noqa: E731


class CarteraBase(CajaBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.directora)
        self.ini = self.hoy.replace(day=1)
        # insc1: mensual; debe el ciclo que ya empezó (650) y tiene otro emitido por adelantado (650)
        Inscripcion.objects.filter(pk=self.insc1.pk).update(modalidad_pago='mensual', fecha_inicio=self.hoy - timedelta(days=10))
        self.en_curso = self.mensualidad(self.insc1, self.hoy - timedelta(days=10), 650)
        self.futura = self.mensualidad(self.insc1, self.hoy + timedelta(days=20), 650)
        self.futura2 = self.mensualidad(self.insc1, self.hoy + timedelta(days=50), 650)

    def mensualidad(self, insc, inicio, monto):
        return Cobro.objects.create(inscripcion=insc, tipo=Cobro.TIPO_MENSUALIDAD, periodo=str(inicio), periodo_inicio=inicio,
                                    periodo_fin=inicio + timedelta(days=30), monto_base=monto, monto_final=monto,
                                    fecha_vencimiento=inicio + timedelta(days=30))


class SeparacionTests(CarteraBase):
    def test_pendiente_se_parte_en_iniciado_y_futuro(self):
        from inscripciones.services import resumen_financiero_rango
        r = resumen_financiero_rango(self.ini, self.hoy)
        self.assertEqual(r['futuro'], {'monto': D(1300), 'cantidad': 2})
        self.assertEqual(r['iniciado']['monto'] + r['futuro']['monto'], r['pendiente']['monto'])
        self.assertEqual(r['iniciado']['cantidad'] + r['futuro']['cantidad'], r['pendiente']['cantidad'])

    def test_situacion_de_cada_cobro(self):
        sit = lambda c: services.situacion_cobro(c, D(650))
        self.assertEqual(sit(self.en_curso), services.SIT_DEBE)
        self.assertEqual(sit(self.futura), services.SIT_FUTURO)
        self.assertEqual(services.situacion_cobro(self.en_curso, D(0)), services.SIT_PAGADO)
        vencido = self.mensualidad(self.insc2, self.hoy - timedelta(days=60), 650)
        self.assertEqual(sit(vencido), services.SIT_VENCIDO)

    def test_la_deuda_no_cuenta_lo_emitido_por_adelantado(self):
        d = services.listar_deudas()
        x = next(f for f in d['filas'] if f['nino'].startswith('Anthony'))
        self.assertEqual(x['debe'], D(650))                # solo el ciclo que ya empezó
        det = services.detalle_deudas()
        x = next(f for f in det['filas'] if f['nino'].startswith('Anthony'))
        self.assertEqual(len(x['pendientes']), 1)          # lo que se debe
        self.assertEqual(len(x['adelantados']), 2)         # lo emitido por adelantado, aparte
        self.assertEqual(x['adelantado'], D(1300))
        self.assertEqual(det['adelantado'], D(1300))

    def test_cartera_concilia_por_cobrar_con_debe_hoy(self):
        from inscripciones.services import resumen_financiero_rango
        caja = resumen_financiero_rango(self.ini, self.hoy)
        c = services.armar_cartera(caja, services.resumen_deudas())
        self.assertEqual(c['total']['monto'], c['ya_se_debe']['monto'] + c['futuro']['monto'])
        self.assertEqual(c['deuda']['monto'], D(650))
        texto = ' '.join(c['explicacion'])
        self.assertIn('Por adelantado', texto)
        self.assertIn('Niños con deuda', texto)
        self.assertGreaterEqual(len(c['glosario']), 4)

    def test_resumen_general_trae_la_cartera_explicada(self):
        r = services.resumen_general(self.ini, self.hoy)
        self.assertIn('cartera', r)
        self.assertEqual(r['cartera']['futuro']['cantidad'], 2)

    def test_la_api_de_cobros_y_reportes_traen_el_desglose(self):
        r = self.client.get('/api/inscripciones/cobros/resumen/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(D(r.data['futuro']['monto']), D(1300))
        self.assertEqual(D(r.data['iniciado']['monto']), D(650))
        r = self.client.get(f'/api/reportes/resumen/?desde={self.ini}&hasta={self.hoy}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['cartera']['futuro']['cantidad'], 2)
        self.assertTrue(r.data['cartera']['explicacion'])

    def test_los_tramos_distinguen_ciclo_en_curso_futuro_y_atraso(self):
        vencido = self.mensualidad(self.insc2, self.hoy - timedelta(days=60), 650)
        Cobro.objects.filter(pk__in=[self.en_curso.pk, self.futura.pk, self.futura2.pk, vencido.pk]).update(fecha_emision=self.hoy)
        d = services.detalle_cobros(services.Filtros(desde=self.ini, hasta=self.hoy))
        tramos = {k: v['saldo'] for k, v in d['por_tramo']}
        self.assertEqual(tramos[services.T_CURSO], D(650))
        self.assertEqual(tramos[services.T_FUTURO], D(1300))
        self.assertEqual(tramos['1 a 30 días de atraso'] if '1 a 30 días de atraso' in tramos else tramos['31 a 60 días de atraso'], D(650))
        self.assertEqual(d['totales']['futuro'], D(1300))


class InformesExplicanTests(CarteraBase):
    def test_detalle_economico_marca_lo_adelantado(self):
        Cobro.objects.filter(pk__in=[self.en_curso.pk, self.futura.pk, self.futura2.pk]).update(fecha_emision=self.hoy)
        det = services.detalle_economico(self.ini, self.hoy)
        self.assertEqual(det['totales']['futuro'], D(1300))
        n = next(x for s in det['sucursales'] for sa in s['salas'] for x in sa['ninos'] if x['nino'].startswith('Anthony'))
        self.assertEqual(sorted(c['situacion'] for c in n['cobros']), ['debe', 'futuro', 'futuro'])
        self.assertEqual(n['totales']['futuro'], D(1300))

    def test_excel_trae_la_situacion_de_cada_cobro(self):
        Cobro.objects.filter(pk__in=[self.en_curso.pk, self.futura.pk]).update(fecha_emision=self.hoy)
        for tipo, col in (('cobros', 'Situación del cobro'), ('informe-economico', 'Situación del cobro')):
            r = self.client.get(f'{URL_EXPORT}{tipo}/?desde={self.ini}&hasta={self.hoy}')
            filas = leer_csv(r)
            self.assertEqual(len(set(len(f) for f in filas)), 1, tipo)
            valores = {f[filas[0].index(col)] for f in filas[1:]}
            self.assertIn('Por adelantado (ciclo futuro)', valores, tipo)
            self.assertIn('Ya se debe (ciclo iniciado)', valores, tipo)
        r = self.client.get(f'{URL_EXPORT}deudas/')
        filas = leer_csv(r)
        fila = next(f for f in filas[1:] if f[0].startswith('Anthony'))
        self.assertEqual(fila[filas[0].index('Emitido por adelantado (NO es deuda)')], '1300.00')

    def test_los_pdf_se_generan_con_la_explicacion(self):
        Cobro.objects.filter(pk__in=[self.en_curso.pk, self.futura.pk]).update(fecha_emision=self.hoy)
        Pago.objects.create(cobro=self.en_curso, monto=100, metodo_pago='qr', fecha_pago=self.hoy, registrado_por=self.admin)
        for tipo in ('informe-economico', 'cobros', 'deudas', 'ninos'):
            r = self.client.get(f'{URL_PDF}{tipo}/?desde={self.ini}&hasta={self.hoy}')
            self.assertEqual(r.status_code, 200, tipo)
            self.assertTrue(r.content.startswith(b'%PDF'), tipo)
        r = self.client.get(f'{URL_PDF}deudas/?sala={self.sala.id}')      # con filtro de sala no concilia, pero no falla
        self.assertEqual(r.status_code, 200)


class CobroPagadoConSaldoTests(CarteraBase):
    """Un cobro marcado 'pagado' que todavía tiene saldo no se debe esconder: se avisa."""
    def setUp(self):
        super().setUp()
        self.raro = self.mensualidad(self.insc2, self.hoy - timedelta(days=40), 650)
        Pago.objects.create(cobro=self.raro, monto=500, metodo_pago='efectivo', fecha_pago=self.hoy, registrado_por=self.admin)
        Cobro.objects.filter(pk=self.raro.pk).update(estado=Cobro.ESTADO_PAGADO, fecha_emision=self.hoy)

    def test_se_detecta_y_no_se_mezcla_con_lo_pendiente(self):
        from inscripciones.services import resumen_financiero_rango
        r = resumen_financiero_rango(self.ini, self.hoy)
        self.assertEqual(r['incongruentes'], {'monto': D(150), 'cantidad': 1})
        self.assertEqual(r['pendiente']['cantidad'], 3)          # los 3 de insc1; el raro no cuenta
        c = services.armar_cartera(r, services.resumen_deudas())
        self.assertTrue(any('figuran como PAGADOS' in l for l in c['explicacion']))

    def test_el_informe_de_cobros_lo_avisa(self):
        d = services.detalle_cobros(services.Filtros(desde=self.ini, hasta=self.hoy))
        self.assertEqual(d['incongruentes'], {'cantidad': 1, 'monto': D(150)})
        r = self.client.get(f'{URL_PDF}cobros/?desde={self.ini}&hasta={self.hoy}')
        self.assertEqual(r.status_code, 200)

    def test_sin_casos_raros_no_hay_aviso(self):
        Cobro.objects.filter(pk=self.raro.pk).update(monto_final=500, monto_base=500)
        from inscripciones.services import resumen_financiero_rango
        self.assertEqual(resumen_financiero_rango(self.ini, self.hoy)['incongruentes']['cantidad'], 0)
