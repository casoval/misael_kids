"""
reportes/services.py
Cálculos y exportaciones de los reportes.

Todo se calcula en el SERVIDOR. Antes la pantalla armaba los reportes en el
navegador pidiendo listas por API: además de romperse por la paginación (solo
llegaban 25 registros), los totales no coincidían con los de Cobros y el filtro
de sucursal no se aplicaba a nada.
"""
import calendar
import csv
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone

from asistencia.models import Asistencia
from core.models import Sala
from inscripciones.models import AbonoDiario, Cobro, Devolucion, Inscripcion, Pago
from inscripciones.services import estado_pago, etiqueta_periodo, resumen_financiero, resumen_financiero_rango
from inventario.models import ItemInventario

CERO = Decimal('0')
MAX_DIAS = 366          # un reporte no puede abarcar más de un año

METODOS = [(k, v) for k, v in Cobro.METODOS_PAGO]      # efectivo, transferencia, QR
MESES_ES = ['', 'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
            'septiembre', 'octubre', 'noviembre', 'diciembre']


# ══════════════════════════════════════════════════════════════════
#  PERÍODOS (un mes, un día o un rango de fechas)
# ══════════════════════════════════════════════════════════════════
def rango_mes(anio, mes):
    return date(anio, mes, 1), date(anio, mes, calendar.monthrange(anio, mes)[1])


def es_mes_completo(desde, hasta):
    return (desde.day == 1 and (desde.year, desde.month) == (hasta.year, hasta.month)
            and hasta == rango_mes(desde.year, desde.month)[1])


def etiqueta_rango(desde, hasta):
    """'Octubre 2026', '02/10/2026' o '01/10/2026 al 15/10/2026'."""
    if es_mes_completo(desde, hasta):
        return f'{MESES_ES[desde.month].capitalize()} {desde.year}'
    if desde == hasta:
        return f'{desde:%d/%m/%Y}'
    return f'{desde:%d/%m/%Y} al {hasta:%d/%m/%Y}'


def sufijo_archivo(desde, hasta):
    if es_mes_completo(desde, hasta):
        return f'{desde:%Y-%m}'
    if desde == hasta:
        return f'{desde:%Y-%m-%d}'
    return f'{desde:%Y-%m-%d}_a_{hasta:%Y-%m-%d}'


def dias_del_rango(desde, hasta):
    return [desde + timedelta(days=i) for i in range((hasta - desde).days + 1)]


# ══════════════════════════════════════════════════════════════════
#  RESUMEN (tarjetas y gráficos)
# ══════════════════════════════════════════════════════════════════
def _edad_anios(meses):
    """Edad en años y meses para los reportes: 14 -> '1 año y 2 meses'."""
    a, r = divmod(meses, 12)
    if a == 0:
        return 'menos de 1 año'
    anios = '1 año' if a == 1 else f'{a} años'
    return anios if not r else f'{anios} y {r} mes' + ('' if r == 1 else 'es')


def _pct(parte, total):
    return round(parte * 100 / total, 1) if total else None


def resumen_asistencia(desde, hasta, sucursal=None, sala=None):
    qs = Asistencia.objects.filter(fecha__gte=desde, fecha__lte=hasta)
    if sucursal:
        qs = qs.filter(inscripcion__sucursal=sucursal)
    if sala:
        qs = qs.filter(inscripcion__sala=sala)
    filas = qs.values('inscripcion__sala', 'inscripcion__sala__nombre').annotate(
        total=Count('id'),
        presentes=Count('id', filter=Q(estado=Asistencia.ESTADO_PRESENTE)),
        ausentes=Count('id', filter=Q(estado=Asistencia.ESTADO_AUSENTE)),
        justificados=Count('id', filter=Q(estado=Asistencia.ESTADO_AUSENTE_JUSTIFICADO)),
    ).order_by('inscripcion__sala__nombre')
    por_sala = [{
        'sala': str(f['inscripcion__sala']), 'sala_nombre': f['inscripcion__sala__nombre'],
        'total': f['total'], 'presentes': f['presentes'],
        'ausentes': f['ausentes'], 'justificados': f['justificados'],
        'porcentaje': _pct(f['presentes'], f['total']),
    } for f in filas]
    total = sum(f['total'] for f in por_sala)
    presentes = sum(f['presentes'] for f in por_sala)
    return {
        'total': total, 'presentes': presentes,
        'ausentes': sum(f['ausentes'] for f in por_sala),
        'justificados': sum(f['justificados'] for f in por_sala),
        'porcentaje': _pct(presentes, total),
        'por_sala': por_sala,
    }


def resumen_ocupacion(sucursal=None):
    """Niños con inscripción activa frente a la capacidad de cada sala activa."""
    salas = Sala.objects.filter(activa=True).select_related('sucursal').order_by('sucursal__nombre', 'nombre')
    inscritos_qs = Inscripcion.objects.filter(activa=True)
    if sucursal:
        salas = salas.filter(sucursal=sucursal)
        inscritos_qs = inscritos_qs.filter(sucursal=sucursal)
    inscritos = {f['sala']: f['n'] for f in inscritos_qs.values('sala').annotate(n=Count('id'))}
    por_sala = []
    for s in salas:
        n = inscritos.get(s.id, 0)
        por_sala.append({
            'sala': str(s.id), 'sala_nombre': s.nombre, 'sucursal_nombre': s.sucursal.nombre,
            'inscritos': n, 'capacidad': s.capacidad_maxima, 'porcentaje': _pct(n, s.capacidad_maxima),
        })
    ins  = sum(x['inscritos'] for x in por_sala)
    cap  = sum(x['capacidad'] for x in por_sala)
    return {'inscritos': ins, 'capacidad': cap, 'porcentaje': _pct(ins, cap), 'por_sala': por_sala}


def resumen_cobros_del_periodo(desde, hasta, sucursal=None):
    """
    Cobros EMITIDOS en el período. Los montos excluyen los anulados y descuentan
    lo condonado: `cobrado` es lo efectivamente pagado (menos devoluciones)
    y `saldo` lo que aún falta, así que emitido = cobrado + condonado + saldo.
    """
    qs = Cobro.objects.filter(fecha_emision__gte=desde, fecha_emision__lte=hasta)
    if sucursal:
        qs = qs.filter(inscripcion__sucursal=sucursal)
    por_estado = {e: {'cantidad': 0, 'monto': CERO} for e, _ in Cobro.ESTADOS}
    por_tipo = {t: {'cantidad': 0, 'emitido': CERO} for t, _ in Cobro.TIPOS}
    emitido = cobrado = condonado = saldo = CERO
    for c in qs.prefetch_related('pagos', 'devoluciones'):
        por_estado[c.estado]['cantidad'] += 1
        por_estado[c.estado]['monto']    += c.monto_final
        if c.estado == Cobro.ESTADO_ANULADO:
            continue
        pagado = sum((p.monto for p in c.pagos.all()), CERO) - sum((d.monto for d in c.devoluciones.all()), CERO)
        emitido   += c.monto_final
        condonado += c.monto_condonado
        cobrado   += pagado
        saldo     += max(c.monto_final - pagado - c.monto_condonado, CERO)
        por_tipo[c.tipo]['cantidad'] += 1
        por_tipo[c.tipo]['emitido']  += c.monto_final
    base = emitido - condonado
    return {
        'cantidad': sum(v['cantidad'] for v in por_estado.values()),
        'por_estado': por_estado, 'por_tipo': por_tipo,
        'emitido': emitido, 'cobrado': cobrado, 'condonado': condonado, 'saldo': saldo,
        'porcentaje_cobrado': _pct(cobrado, base) if base > 0 else None,
    }


# ══════════════════════════════════════════════════════════════════
#  DEUDAS (la misma regla "al día" que bloquea el cambio de modalidad)
# ══════════════════════════════════════════════════════════════════
def listar_deudas(sucursal=None, sala=None):
    """
    Niños con inscripción activa que NO están al día, según el mismo estado de
    pago que muestra la lista de inscripciones: por día cuenta los días
    acordados o asistidos sin pagar (se cobra por adelantado), mensual cuenta
    las mensualidades vencidas o ya iniciadas sin pagar, y en ambos la deuda
    de una inscripción anterior ya cerrada.
    """
    qs = Inscripcion.objects.filter(activa=True).select_related('nino', 'sala', 'turno', 'sucursal')
    if sucursal:
        qs = qs.filter(sucursal=sucursal)
    if sala:
        qs = qs.filter(sala=sala)
    qs = qs.prefetch_related('nino__tutores__tutor').order_by(
        'sucursal__nombre', 'sala__nombre', 'nino__apellidos', 'nino__nombres')
    filas = []
    for i in qs:
        est = estado_pago(i)
        debe = (est or {}).get('deuda_total', CERO) or CERO
        if debe <= 0:
            continue
        tutores = sorted(i.nino.tutores.all(), key=lambda t: not t.es_principal)
        t = tutores[0].tutor if tutores else None
        filas.append({
            'inscripcion': str(i.id), 'nino': i.nino.nombre_completo, 'sucursal': i.sucursal.nombre,
            'sala': i.sala.nombre, 'turno': i.turno.nombre, 'modalidad': i.get_modalidad_pago_display(),
            'debe': debe, 'propia': est.get('falta_pagar', CERO), 'anterior': est.get('deuda_anterior', CERO),
            'detalle': est.get('mensaje', ''),
            'tutor': f'{t.nombres} {t.apellidos}' if t else '', 'telefono': t.telefono if t else '',
        })
    filas.sort(key=lambda f: f['debe'], reverse=True)
    return {'cantidad': len(filas), 'monto': sum((f['debe'] for f in filas), CERO), 'filas': filas}


def resumen_deudas(sucursal=None):
    d = listar_deudas(sucursal)
    return {'cantidad': d['cantidad'], 'monto': d['monto'], 'mayores': d['filas'][:5]}


# ══════════════════════════════════════════════════════════════════
#  CIERRE DE CAJA: cuánto debe quedar en efectivo, transferencia y QR
# ══════════════════════════════════════════════════════════════════
def movimientos_de_caja(desde, hasta, sucursal=None, usuario=None, metodo=None):
    """
    Cada movimiento REAL de dinero del período, ordenado por fecha y hora.
    Cuenta lo mismo que la caja de Cobros: pagos recibidos y abonos (el dinero
    entra el día del abono), menos devoluciones. NO cuenta la aplicación de un
    abono a un día (el dinero ya entró con el abono), ni los traspasos entre
    cuentas del mismo niño (es_traspaso / a_cuenta): no mueven la caja.
    """
    pagos = Pago.objects.filter(fecha_pago__gte=desde, fecha_pago__lte=hasta, abono_origen__isnull=True
                                ).select_related('cobro__inscripcion__nino', 'registrado_por')
    abonos = AbonoDiario.objects.filter(fecha_pago__gte=desde, fecha_pago__lte=hasta, es_traspaso=False
                                        ).select_related('inscripcion__nino', 'registrado_por')
    devs = Devolucion.objects.filter(fecha__gte=desde, fecha__lte=hasta, a_cuenta=False
                                     ).select_related('cobro__inscripcion__nino', 'inscripcion__nino', 'registrado_por')
    if sucursal:
        pagos = pagos.filter(cobro__inscripcion__sucursal=sucursal)
        abonos = abonos.filter(inscripcion__sucursal=sucursal)
        devs = devs.filter(Q(cobro__inscripcion__sucursal=sucursal) | Q(inscripcion__sucursal=sucursal))
    if usuario:
        pagos, abonos, devs = (q.filter(registrado_por=usuario) for q in (pagos, abonos, devs))
    if metodo:
        pagos, abonos, devs = (q.filter(metodo_pago=metodo) for q in (pagos, abonos, devs))

    def quien(o):
        return o.registrado_por.nombre_completo if o.registrado_por else 'Sin registrar'

    movs = []
    for p in pagos:
        c = p.cobro
        movs.append({'fecha': p.fecha_pago, 'creado': p.created_at, 'tipo': 'pago', 'tipo_display': 'Pago',
                     'recibo': p.numero_recibo, 'nino': c.inscripcion.nino.nombre_completo,
                     'concepto': f'{c.get_tipo_display()} · {etiqueta_periodo(c)}', 'metodo': p.metodo_pago,
                     'monto': p.monto, 'signo': 1, 'usuario_id': p.registrado_por_id, 'usuario': quien(p)})
    for a in abonos:
        movs.append({'fecha': a.fecha_pago, 'creado': a.created_at, 'tipo': 'abono', 'tipo_display': 'Abono',
                     'recibo': a.numero_recibo, 'nino': a.inscripcion.nino.nombre_completo,
                     'concepto': 'Abono a cuenta (por día)', 'metodo': a.metodo_pago,
                     'monto': a.monto, 'signo': 1, 'usuario_id': a.registrado_por_id, 'usuario': quien(a)})
    for d in devs:
        insc = d.cobro.inscripcion if d.cobro_id else d.inscripcion
        movs.append({'fecha': d.fecha, 'creado': d.created_at, 'tipo': 'devolucion', 'tipo_display': 'Devolución',
                     'recibo': d.numero_recibo, 'nino': insc.nino.nombre_completo,
                     'concepto': f'Devolución · {d.motivo}'[:80], 'metodo': d.metodo_pago,
                     'monto': d.monto, 'signo': -1, 'usuario_id': d.registrado_por_id, 'usuario': quien(d)})
    movs.sort(key=lambda m: (m['fecha'], m['creado']))
    return movs


def _bolsa():
    return {'ingresos': CERO, 'cantidad_ingresos': 0, 'devoluciones': CERO, 'cantidad_devoluciones': 0}


def _sumar(bolsa, m):
    if m['signo'] > 0:
        bolsa['ingresos'] += m['monto']
        bolsa['cantidad_ingresos'] += 1
    else:
        bolsa['devoluciones'] += m['monto']
        bolsa['cantidad_devoluciones'] += 1
    return bolsa


def _cerrar(bolsa):
    bolsa['neto'] = bolsa['ingresos'] - bolsa['devoluciones']
    return bolsa


def cierre_caja(desde, hasta, sucursal=None, usuario=None, metodo=None, con_detalle=False):
    """
    Cierre de caja del período. `metodos[*].neto` es lo que debe quedar en cada
    medio: efectivo (en la caja física), transferencia y QR (a verificar en el
    banco). Una devolución en efectivo resta del efectivo, no de los demás.
    """
    movs = movimientos_de_caja(desde, hasta, sucursal, usuario, metodo)
    claves = [k for k, _ in METODOS]
    extra = sorted({m['metodo'] for m in movs} - set(claves))     # por si hubiera un método antiguo
    etiquetas = dict(METODOS)
    por_metodo = {k: _bolsa() for k in claves + extra}
    total = _bolsa()
    por_dia, por_usuario = {}, {}
    for m in movs:
        _sumar(por_metodo[m['metodo']], m)
        _sumar(total, m)
        dia = por_dia.setdefault(m['fecha'], {'metodos': {k: _bolsa() for k in claves + extra}, 'total': _bolsa()})
        _sumar(dia['metodos'][m['metodo']], m)
        _sumar(dia['total'], m)
        u = por_usuario.setdefault(m['usuario_id'], {'id': m['usuario_id'], 'usuario': m['usuario'], 'metodos': {k: _bolsa() for k in claves + extra},
                                                      'total': _bolsa()})
        _sumar(u['metodos'][m['metodo']], m)
        _sumar(u['total'], m)

    metodos = [{'metodo': k, 'etiqueta': etiquetas.get(k, k.capitalize()), **_cerrar(b)} for k, b in por_metodo.items()]
    resultado = {
        'desde': desde.isoformat(), 'hasta': hasta.isoformat(),
        'sucursal': str(sucursal) if sucursal else None,
        'metodos': metodos,
        'a_dejar': {x['metodo']: x['neto'] for x in metodos},
        'total': _cerrar(total),
        'por_dia': [{'fecha': f.isoformat(), 'total': _cerrar(d['total']),
                     'metodos': {k: _cerrar(b)['neto'] for k, b in d['metodos'].items()}}
                    for f, d in sorted(por_dia.items())],
        'por_usuario': sorted(
            [{'usuario_id': str(u['id']) if u['id'] else None, 'usuario': u['usuario'], 'total': _cerrar(u['total']),
              'metodos': {k: _cerrar(b)['neto'] for k, b in u['metodos'].items()}} for u in por_usuario.values()],
            key=lambda u: u['usuario']),
    }
    if con_detalle:
        resultado['movimientos'] = movs
    return resultado


# ══════════════════════════════════════════════════════════════════
#  DETALLE ECONÓMICO: sucursal > sala > niño > cada cobro con sus pagos
# ══════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════
#  CÓMO SE LEEN LAS CIFRAS DE COBRANZA (un solo texto para pantalla, PDF y Excel)
# ══════════════════════════════════════════════════════════════════
SIT_PAGADO, SIT_VENCIDO, SIT_DEBE, SIT_FUTURO = 'pagado', 'vencido', 'debe', 'futuro'
SITUACIONES = {
    SIT_PAGADO: 'Pagado',
    SIT_VENCIDO: 'Vencido',
    SIT_DEBE: 'Ya se debe (ciclo iniciado)',
    SIT_FUTURO: 'Por adelantado (ciclo futuro)',
}

GLOSARIO_COBRANZA = [
    ('Debe hoy',
     'Lo que las familias YA deberían haber pagado: ciclos que ya empezaron o ya vencieron, porque el jardín cobra por '
     'adelantado. Es la cifra que importa para salir a cobrar y se cuenta por niño.'),
    ('Por adelantado (ciclos futuros)',
     'Mensualidades que el sistema ya dejó creadas para meses que todavía no empiezan. Existen como cobro, pero '
     'NO se deben aún; por eso no están en "Debe hoy".'),
    ('Por cobrar en total',
     'Suma de todo cobro abierto con saldo: lo que ya se debe más lo emitido por adelantado. Siempre es mayor que '
     'la deuda real; no sirve para medir morosidad.'),
    ('Vencido',
     'Cobro cuya fecha de vencimiento ya pasó. En una mensualidad el vencimiento es el FIN del ciclo: un niño puede '
     'deber el mes que va corriendo sin que aparezca como vencido.'),
    ('Falta cobrar (en un informe por fechas)',
     'Lo que falta de los cobros EMITIDOS en esas fechas. Puede incluir mensualidades por adelantado.'),
]


def _bs(x):
    return f'Bs. {x or CERO:,.2f}'


def situacion_cobro(c, saldo, hoy=None):
    """pagado / vencido / debe (ciclo iniciado) / futuro (ciclo que aún no empieza)."""
    hoy = hoy or date.today()
    if saldo <= 0:
        return SIT_PAGADO
    if c.fecha_vencimiento and c.fecha_vencimiento < hoy:
        return SIT_VENCIDO
    if c.periodo_inicio and c.periodo_inicio > hoy:
        return SIT_FUTURO
    return SIT_DEBE


def armar_cartera(caja, deudas):
    """
    Concilia "Por cobrar" con "Niños con deuda" para que el admin vea por qué son distintos.
    caja: resumen_financiero(_rango) · deudas: resumen_deudas/listar_deudas.
    """
    total, ya, fut, venc = caja['pendiente'], caja['iniciado'], caja['futuro'], caja['vencido']
    dif = deudas['monto'] - ya['monto']
    lineas = [
        f"Por cobrar en total: {_bs(total['monto'])} en {total['cantidad']} cobro(s). Se reparte así:",
        f"  • Ya se debe (ciclos que ya empezaron): {_bs(ya['monto'])} en {ya['cantidad']} cobro(s).",
        f"  • Por adelantado (ciclos que todavía no empiezan, aún no se deben): {_bs(fut['monto'])} en {fut['cantidad']} cobro(s).",
        f"Niños con deuda (lo que debe hoy): {_bs(deudas['monto'])} de {deudas['cantidad']} niño(s).",
    ]
    if dif == 0:
        lineas.append('Coincide con "ya se debe": la deuda real es exactamente lo que ya empezó y no está pagado.')
    else:
        lineas.append(
            f"Difiere de \"ya se debe\" en {_bs(abs(dif))} porque la lista de deudas cuenta por niño activo con la regla de "
            'cobro por adelantado: incluye días "por día" aún sin cobro emitido y deudas de inscripciones anteriores, '
            'y deja fuera cobros de inscripciones que ya no están activas.')
    if venc['cantidad'] or ya['cantidad']:
        lineas.append(
            f"Vencido: {_bs(venc['monto'])} ({venc['cantidad']} cobro(s)). Es menor que lo que se debe porque una "
            'mensualidad solo vence al terminar su ciclo.')
    inc = caja.get('incongruentes') or {'monto': CERO, 'cantidad': 0}
    if inc['cantidad']:
        lineas.append(
            f"ATENCIÓN: {inc['cantidad']} cobro(s) figuran como PAGADOS pero todavía tienen saldo por {_bs(inc['monto'])}. "
            'No están en "por cobrar" ni en "debe hoy". Conviene revisarlos (¿falta un pago, o se cambió el monto después de cobrar?).')
    return {'total': total, 'ya_se_debe': ya, 'futuro': fut, 'vencido': venc, 'incongruentes': inc,
            'deuda': {'monto': deudas['monto'], 'cantidad': deudas['cantidad']}, 'diferencia': dif,
            'explicacion': lineas, 'glosario': GLOSARIO_COBRANZA}


def _totales_vacios():
    return {'cobros': 0, 'emitido': CERO, 'condonado': CERO, 'ingresos': CERO, 'devoluciones': CERO,
            'neto': CERO, 'saldo': CERO, 'futuro': CERO, 'deuda_hoy': CERO, 'ninos': 0}


def _acumular(destino, origen):
    for k in ('cobros', 'emitido', 'condonado', 'ingresos', 'devoluciones', 'neto', 'saldo', 'futuro', 'deuda_hoy', 'ninos'):
        destino[k] += origen[k]


def _concepto_cobro(c):
    """'Mensualidad · Julio 2026 (20/07 a 20/08)', 'Cobro por día · 15/07/2026'…"""
    base = f'{c.get_tipo_display()} · {etiqueta_periodo(c)}'
    if c.tipo == Cobro.TIPO_MENSUALIDAD and c.periodo_inicio and c.periodo_fin:
        base += f' ({c.periodo_inicio:%d/%m} a {c.periodo_fin:%d/%m})'
    return base


def detalle_economico(desde, hasta, sucursal=None, sala=None):
    """
    Todo el movimiento económico del período, agrupado por sucursal > sala > niño.

    Entran los cobros EMITIDOS en el período y también los que, aunque se emitieron
    antes (p. ej. una mensualidad de otro mes), recibieron un pago o una devolución
    en el período: así se ve quién pagó de qué mensualidad. Además entran los niños
    con deuda hoy aunque no hayan tenido movimiento.

    Por niño:
      - `emitido` / `condonado`: de los cobros emitidos en el período (sin anulados).
      - `ingresos` / `devoluciones` / `neto`: dinero que entró a caja en el período
        (mismas reglas que el cierre de caja: sin aplicaciones de abono ni traspasos).
      - `saldo`: lo que aún falta de los cobros listados.
      - `deuda_hoy`: lo que debe hoy según la regla "al día" (listar_deudas).
    """
    def en(fecha):
        return desde <= fecha <= hasta

    cobros = (Cobro.objects.exclude(estado=Cobro.ESTADO_ANULADO)
              .filter(Q(fecha_emision__gte=desde, fecha_emision__lte=hasta)
                      | Q(pagos__fecha_pago__gte=desde, pagos__fecha_pago__lte=hasta)
                      | Q(devoluciones__fecha__gte=desde, devoluciones__fecha__lte=hasta))
              .distinct()
              .select_related('inscripcion__nino', 'inscripcion__sala', 'inscripcion__sucursal', 'inscripcion__turno')
              .prefetch_related('pagos__registrado_por', 'devoluciones'))
    abonos = (AbonoDiario.objects.filter(fecha_pago__gte=desde, fecha_pago__lte=hasta, es_traspaso=False)
              .select_related('inscripcion__nino', 'inscripcion__sala', 'inscripcion__sucursal',
                              'inscripcion__turno', 'registrado_por'))
    devs_cuenta = (Devolucion.objects.filter(cobro__isnull=True, a_cuenta=False, fecha__gte=desde, fecha__lte=hasta)
                   .select_related('inscripcion__nino', 'inscripcion__sala', 'inscripcion__sucursal',
                                   'inscripcion__turno', 'registrado_por'))
    if sucursal:
        cobros = cobros.filter(inscripcion__sucursal=sucursal)
        abonos = abonos.filter(inscripcion__sucursal=sucursal)
        devs_cuenta = devs_cuenta.filter(inscripcion__sucursal=sucursal)
    if sala:
        cobros = cobros.filter(inscripcion__sala=sala)
        abonos = abonos.filter(inscripcion__sala=sala)
        devs_cuenta = devs_cuenta.filter(inscripcion__sala=sala)

    deudas = {f['inscripcion']: f for f in listar_deudas(sucursal, sala)['filas']}
    ninos = {}      # id de inscripción → nodo del niño

    def nodo(insc):
        k = str(insc.id)
        if k not in ninos:
            ninos[k] = {'inscripcion': k, 'nino_id': insc.nino_id, 'nino': insc.nino.nombre_completo, 'modalidad': insc.get_modalidad_pago_display(),
                        'turno': insc.turno.nombre, 'activa': insc.activa,
                        'sucursal_id': str(insc.sucursal_id), 'sucursal': insc.sucursal.nombre,
                        'sala_id': str(insc.sala_id), 'sala': insc.sala.nombre,
                        'cobros': [], 'abonos': [], 'devoluciones_cuenta': [], 'totales': _totales_vacios()}
        return ninos[k]

    for c in cobros:
        n = nodo(c.inscripcion)
        pagos = sorted(c.pagos.all(), key=lambda p: (p.fecha_pago, p.created_at))
        devs = list(c.devoluciones.all())
        pagado = sum((p.monto for p in pagos), CERO) - sum((d.monto for d in devs), CERO)
        saldo = max(c.monto_final - pagado - c.monto_condonado, CERO)
        ingresos = sum((p.monto for p in pagos if p.abono_origen_id is None and en(p.fecha_pago)), CERO)
        devuelto = sum((d.monto for d in devs if not d.a_cuenta and en(d.fecha)), CERO)
        emitido_aqui = en(c.fecha_emision)
        situacion = situacion_cobro(c, saldo)
        n['cobros'].append({
            'id': str(c.id), 'tipo': c.get_tipo_display(), 'concepto': _concepto_cobro(c),
            'situacion': situacion, 'situacion_txt': SITUACIONES[situacion],
            'emision': c.fecha_emision, 'vencimiento': c.fecha_vencimiento, 'estado': c.get_estado_display(),
            'emitido_en_periodo': emitido_aqui, 'monto': c.monto_final, 'condonado': c.monto_condonado,
            'pagado': pagado, 'saldo': saldo, 'ingresos_periodo': ingresos, 'devuelto_periodo': devuelto,
            'pagos': [{'fecha': p.fecha_pago, 'recibo': p.numero_recibo, 'metodo': p.metodo_pago, 'monto': p.monto,
                       'usuario': p.registrado_por.nombre_completo if p.registrado_por else 'Sin registrar',
                       'con_abono': p.abono_origen_id is not None, 'en_periodo': en(p.fecha_pago)} for p in pagos],
            'devoluciones': [{'fecha': d.fecha, 'recibo': d.numero_recibo, 'metodo': d.metodo_pago, 'monto': d.monto,
                              'motivo': d.motivo, 'a_cuenta': d.a_cuenta} for d in devs],
        })
        t = n['totales']
        t['cobros'] += 1
        t['saldo'] += saldo
        if situacion == SIT_FUTURO:
            t['futuro'] += saldo
        t['ingresos'] += ingresos
        t['devoluciones'] += devuelto
        if emitido_aqui:
            t['emitido'] += c.monto_final
            t['condonado'] += c.monto_condonado

    for a in abonos:
        n = nodo(a.inscripcion)
        n['abonos'].append({'fecha': a.fecha_pago, 'recibo': a.numero_recibo, 'metodo': a.metodo_pago, 'monto': a.monto,
                            'disponible': a.monto_disponible,
                            'usuario': a.registrado_por.nombre_completo if a.registrado_por else 'Sin registrar'})
        n['totales']['ingresos'] += a.monto
    for d in devs_cuenta:
        n = nodo(d.inscripcion)
        n['devoluciones_cuenta'].append({'fecha': d.fecha, 'recibo': d.numero_recibo, 'metodo': d.metodo_pago,
                                         'monto': d.monto, 'motivo': d.motivo})
        n['totales']['devoluciones'] += d.monto

    # Niños con deuda hoy aunque no hayan tenido movimiento en el período
    faltan = [k for k in deudas if k not in ninos]
    if faltan:
        for i in Inscripcion.objects.filter(id__in=faltan).select_related('nino', 'sala', 'sucursal', 'turno'):
            nodo(i)
    # Tutor principal de cada niño (en un solo query)
    from ninos.models import NinoTutor
    tutores = {}
    for nt in (NinoTutor.objects.filter(nino_id__in={n['nino_id'] for n in ninos.values()})
               .select_related('tutor').order_by('es_principal')):
        tutores[nt.nino_id] = nt.tutor        # el principal queda al final y gana
    for k, n in ninos.items():
        n['deuda_hoy'] = deudas[k]['debe'] if k in deudas else CERO
        n['deuda_detalle'] = deudas[k]['detalle'] if k in deudas else ''
        t_ = tutores.get(n['nino_id'])
        n['tutor'] = f'{t_.nombres} {t_.apellidos}' if t_ else ''
        n['telefono'] = t_.telefono if t_ else ''
        t = n['totales']
        t['deuda_hoy'] = n['deuda_hoy']
        t['neto'] = t['ingresos'] - t['devoluciones']
        t['ninos'] = 1
        n['cobros'].sort(key=lambda c: (c['emision'], c['vencimiento']))

    # Agrupar: sucursal > sala > niño (ordenados por nombre)
    sucursales = {}
    for n in ninos.values():
        s = sucursales.setdefault(n['sucursal_id'], {'id': n['sucursal_id'], 'nombre': n['sucursal'],
                                                     'totales': _totales_vacios(), 'salas': {}})
        sa = s['salas'].setdefault(n['sala_id'], {'id': n['sala_id'], 'nombre': n['sala'],
                                                  'totales': _totales_vacios(), 'ninos': []})
        sa['ninos'].append(n)
        _acumular(sa['totales'], n['totales'])
        _acumular(s['totales'], n['totales'])
    total = _totales_vacios()
    salida = []
    for s in sorted(sucursales.values(), key=lambda x: x['nombre']):
        s['salas'] = sorted(s['salas'].values(), key=lambda x: x['nombre'])
        for sa in s['salas']:
            sa['ninos'].sort(key=lambda x: x['nino'])
        _acumular(total, s['totales'])
        salida.append(s)
    return {'desde': desde.isoformat(), 'hasta': hasta.isoformat(), 'sucursales': salida, 'totales': total}



def resumen_general(desde, hasta, sucursal=None):
    caja = (resumen_financiero(desde.year, desde.month, sucursal) if es_mes_completo(desde, hasta)
            else resumen_financiero_rango(desde, hasta, sucursal))
    deudas = resumen_deudas(sucursal)
    return {
        'desde': desde.isoformat(), 'hasta': hasta.isoformat(),
        'mes': f'{desde:%Y-%m}' if es_mes_completo(desde, hasta) else None,
        'etiqueta': etiqueta_rango(desde, hasta),
        'sucursal': str(sucursal) if sucursal else None,
        'asistencia': resumen_asistencia(desde, hasta, sucursal),
        'ocupacion':  resumen_ocupacion(sucursal),
        'cobros_mes': resumen_cobros_del_periodo(desde, hasta, sucursal),
        # Un mes completo da EXACTAMENTE el mismo diccionario que la pantalla de Cobros.
        'caja':       caja,
        'cierre':     cierre_caja(desde, hasta, sucursal),
        'deudas':     deudas,
        'cartera':    armar_cartera(caja, deudas),
    }


# ══════════════════════════════════════════════════════════════════
#  EXPORTACIONES CSV
# ══════════════════════════════════════════════════════════════════
_INICIOS_PELIGROSOS = ('=', '+', '-', '@', '\t', '\r')


def celda(valor):
    """
    Valor listo para escribir en un CSV.
    - Los textos que empiezan con = + - @ (o tab/CR) se prefijan con ' para que
      Excel/Sheets no los ejecute como fórmula (un niño llamado "=HYPERLINK(...)"
      sería una inyección de fórmulas). Los números no se tocan, así que los
      montos negativos siguen siendo números.
    - El escapado de comas, comillas y saltos de línea lo hace csv.writer; antes
      se armaba a mano con "…" y un nombre con comillas rompía toda la fila.
    """
    if valor is None:
        return ''
    if isinstance(valor, bool):
        return 'Sí' if valor else 'No'
    if isinstance(valor, (int, float, Decimal)):
        return valor
    if isinstance(valor, date):
        return valor.isoformat()
    texto = str(valor)
    return "'" + texto if texto and texto[0] in _INICIOS_PELIGROSOS else texto


def _hora(t):
    return t.strftime('%H:%M') if t else ''


@dataclass
class Filtros:
    """Filtros que acepta cualquier reporte (los que no aplican a un reporte se ignoran)."""
    desde: date
    hasta: date
    sucursal: object = None      # UUID de la sucursal
    sala: object = None          # UUID de la sala
    estado: str = None           # estado del cobro (cobros) o de la asistencia (asistencia)
    tipo: str = None             # tipo de cobro: mensualidad / diario / extra
    usuario: object = None       # UUID de quien registró el dinero (cierre de caja)
    metodo: str = None           # efectivo / transferencia / qr (cierre de caja)

    @property
    def etiqueta(self):
        return etiqueta_rango(self.desde, self.hasta)

    @property
    def sufijo(self):
        return sufijo_archivo(self.desde, self.hasta)


def consulta_asistencia(f):
    qs = Asistencia.objects.filter(fecha__gte=f.desde, fecha__lte=f.hasta).select_related(
        'inscripcion__nino', 'inscripcion__sala', 'inscripcion__turno', 'inscripcion__sucursal',
        'registrado_por')
    if f.sucursal:
        qs = qs.filter(inscripcion__sucursal=f.sucursal)
    if f.sala:
        qs = qs.filter(inscripcion__sala=f.sala)
    if f.estado:
        qs = qs.filter(estado=f.estado)
    return qs.order_by('fecha', 'inscripcion__sala__nombre', 'inscripcion__nino__apellidos', 'inscripcion__nino__nombres')


def consulta_cobros(f):
    qs = Cobro.objects.filter(fecha_emision__gte=f.desde, fecha_emision__lte=f.hasta).select_related(
        'inscripcion__nino', 'inscripcion__sala', 'inscripcion__sucursal').prefetch_related('pagos', 'devoluciones')
    if f.sucursal:
        qs = qs.filter(inscripcion__sucursal=f.sucursal)
    if f.sala:
        qs = qs.filter(inscripcion__sala=f.sala)
    if f.estado:
        qs = qs.filter(estado=f.estado)
    if f.tipo:
        qs = qs.filter(tipo=f.tipo)
    return qs.order_by('fecha_emision', 'inscripcion__nino__apellidos', 'inscripcion__nino__nombres')


def pagado_y_saldo(c):
    """(pagado neto de devoluciones, saldo que falta) de un cobro."""
    pagado = sum((p.monto for p in c.pagos.all()), CERO) - sum((d.monto for d in c.devoluciones.all()), CERO)
    saldo = CERO if c.estado == Cobro.ESTADO_ANULADO else max(c.monto_final - pagado - c.monto_condonado, CERO)
    return pagado, saldo


def consulta_ninos(f):
    """Niños con inscripción activa (foto del momento: no depende de las fechas)."""
    qs = Inscripcion.objects.filter(activa=True).select_related(
        'nino', 'sala', 'turno', 'sucursal').prefetch_related('nino__tutores__tutor')
    if f.sucursal:
        qs = qs.filter(sucursal=f.sucursal)
    if f.sala:
        qs = qs.filter(sala=f.sala)
    return qs.order_by('sucursal__nombre', 'sala__nombre', 'nino__apellidos', 'nino__nombres')


def consulta_inventario(f):
    qs = ItemInventario.objects.filter(activo=True).select_related('sucursal')
    if f.sucursal:
        qs = qs.filter(sucursal=f.sucursal)
    return qs.order_by('sucursal__nombre', 'categoria', 'nombre')


def export_asistencia(f):
    qs = consulta_asistencia(f)
    cabecera = ['Fecha', 'Niño', 'Sucursal', 'Sala', 'Turno', 'Estado', 'Hora entrada', 'Hora salida',
                'Entregó', 'Retiró', 'Retiro autorizado', 'Motivo de ausencia', 'Observación de entrada',
                'Observación de salida', 'Registró']

    def filas():
        for a in qs.iterator(chunk_size=500):
            i = a.inscripcion
            yield [a.fecha, i.nino.nombre_completo, i.sucursal.nombre, i.sala.nombre, i.turno.nombre,
                   a.get_estado_display(), _hora(a.hora_entrada), _hora(a.hora_salida),
                   a.entregado_por, a.retirado_por,
                   a.retiro_autorizado if a.retirado_por else None,
                   a.motivo_ausencia, a.obs_entrada, a.obs_salida,
                   a.registrado_por.nombre_completo if a.registrado_por else '']
    return f'asistencia_{f.sufijo}.csv', cabecera, filas()


def export_cobros(f):
    qs = consulta_cobros(f)
    cabecera = ['Niño', 'Sucursal', 'Sala', 'Tipo', 'Período', 'Emisión', 'Vencimiento', 'Monto base',
                'Monto final', 'Pagado (neto)', 'Condonado', 'Saldo', 'Estado', 'Último método de pago', 'Fecha de último pago',
                'Concepto', 'Días de atraso', 'Pagos (fecha · método · recibo · monto)',
                'Situación del cobro']

    def filas():
        for c in qs:
            i = c.inscripcion
            pagado, saldo = pagado_y_saldo(c)
            yield [i.nino.nombre_completo, i.sucursal.nombre, i.sala.nombre, c.get_tipo_display(), c.periodo,
                   c.fecha_emision, c.fecha_vencimiento, c.monto_base, c.monto_final, pagado, c.monto_condonado,
                   saldo, c.get_estado_display(), c.get_metodo_pago_display() if c.metodo_pago else '', c.fecha_pago,
                   _concepto_cobro(c), _dias_atraso(c) if saldo > 0 else 0,
                   ' | '.join(f'{p.fecha_pago:%d/%m/%Y} {dict(METODOS).get(p.metodo_pago, p.metodo_pago)}'
                              f"{' rec. ' + str(p.numero_recibo) if p.numero_recibo else ''} {p.monto}"
                              for p in sorted(c.pagos.all(), key=lambda p: (p.fecha_pago, p.created_at))),
                   'Anulado' if c.estado == Cobro.ESTADO_ANULADO else SITUACIONES[situacion_cobro(c, saldo)]]
    return f'cobros_{f.sufijo}.csv', cabecera, filas()


def export_ninos(f):
    qs = consulta_ninos(f)
    debe = {x['inscripcion']: x['debe'] for x in listar_deudas(f.sucursal, f.sala)['filas']}
    cabecera = ['Nombres', 'Apellidos', 'Fecha de nacimiento', 'Edad (meses)', 'Edad (años)', 'Género', 'Sucursal', 'Sala',
                'Turno', 'Modalidad de pago', 'Alergias', 'Plan Misael',
                'Condiciones médicas', 'Medicación habitual', 'Inscrito desde', 'Debe hoy',
                'Tutores (nombre · parentesco · teléfono)']

    def filas():
        for i in qs:
            n = i.nino
            tutores = ' | '.join(
                f'{t.tutor.nombres} {t.tutor.apellidos} · {t.tutor.get_parentesco_display()} · {t.tutor.telefono}'
                for t in sorted(n.tutores.all(), key=lambda x: not x.es_principal))
            yield [n.nombres, n.apellidos, n.fecha_nacimiento, n.edad_en_meses, _edad_anios(n.edad_en_meses), n.get_genero_display(),
                   i.sucursal.nombre, i.sala.nombre, i.turno.nombre, i.get_modalidad_pago_display(),
                   n.alergias, n.tiene_plan_misael, n.condiciones_medicas, n.medicacion_habitual,
                   i.fecha_inicio, debe.get(str(i.id), CERO), tutores]
    return f'ninos_{date.today():%Y-%m-%d}.csv', cabecera, filas()


def export_inventario(f):
    qs = consulta_inventario(f)
    cabecera = ['Sucursal', 'Ítem', 'Categoría', 'Unidad', 'Stock actual', 'Stock mínimo', 'Stock bajo',
                'Entradas del período', 'Salidas del período', 'Ajustes del período']
    mov = detalle_inventario(f)['por_item']

    def filas():
        for it in qs:
            m = mov.get(it.id, {})
            yield [it.sucursal.nombre, it.nombre, it.get_categoria_display(), it.unidad,
                   it.stock_actual, it.stock_minimo, it.alerta_stock_bajo,
                   m.get('entradas', 0), m.get('salidas', 0), m.get('ajuste', 0)]
    return f'inventario_{date.today():%Y-%m-%d}.csv', cabecera, filas()


def export_deudas(f):
    d = detalle_deudas(f.sucursal, f.sala)
    cabecera = ['Niño', 'Sucursal', 'Sala', 'Turno', 'Modalidad', 'Debe (total)', 'De la inscripción actual',
                'De una inscripción anterior', 'Tutor', 'Teléfono', 'Detalle',
                'Días de atraso', 'Cobros pendientes', 'Sin cobro emitido', 'Contactos (nombre · parentesco · teléfono)',
                'Emitido por adelantado (NO es deuda)']

    def filas():
        for x in d['filas']:
            yield [x['nino'], x['sucursal'], x['sala'], x['turno'], x['modalidad'], x['debe'], x['propia'],
                   x['anterior'], x['tutor'], x['telefono'], x['detalle'], x['atraso'],
                   ' | '.join(f"{p['concepto']} vence {p['vencimiento']:%d/%m/%Y} saldo {p['saldo']}" for p in x['pendientes']),
                   x['sin_cobro_emitido'],
                   ' | '.join(f"{c['nombre']} · {c['parentesco']} · {c['telefono']}" + (f" / {c['alterno']}" if c['alterno'] else '')
                              for c in x['contactos']),
                   x['adelantado']]
    return f'deudas_{date.today():%Y-%m-%d}.csv', cabecera, filas()


def export_cierre_caja(f):
    cierre = cierre_caja(f.desde, f.hasta, f.sucursal, f.usuario, f.metodo, con_detalle=True)
    nombres = dict(METODOS)
    cabecera = ['Fecha', 'Hora', 'Tipo', 'Recibo', 'Niño', 'Concepto', 'Método', 'Ingreso', 'Devolución', 'Registró']

    def filas():
        for m in cierre['movimientos']:
            hora = timezone.localtime(m['creado']).strftime('%H:%M') if m['creado'] else ''
            yield [m['fecha'], hora, m['tipo_display'], m['recibo'], m['nino'], m['concepto'],
                   nombres.get(m['metodo'], m['metodo']),
                   m['monto'] if m['signo'] > 0 else '', m['monto'] if m['signo'] < 0 else '', m['usuario']]
    return f'cierre_caja_{f.sufijo}.csv', cabecera, filas()


def export_informe_economico(f):
    """Una fila por cada pago (o por cobro sin pagos, abono o devolución): se filtra y suma fácil en Excel."""
    det = detalle_economico(f.desde, f.hasta, f.sucursal, f.sala)
    nombres = dict(METODOS)
    cabecera = ['Sucursal', 'Sala', 'Niño', 'Modalidad', 'Tutor', 'Teléfono', 'Concepto', 'Emisión', 'Vencimiento',
                'Estado del cobro', 'Situación del cobro', 'Monto del cobro', 'Condonado', 'Pagado (neto)', 'Saldo del cobro',
                'Movimiento', 'Fecha del movimiento', 'Recibo', 'Método', 'Monto del movimiento', 'Registró',
                'Debe hoy (niño)']

    def filas():
        for s in det['sucursales']:
            for sa in s['salas']:
                for n in sa['ninos']:
                    base = [s['nombre'], sa['nombre'], n['nino'], n['modalidad'], n['tutor'], n['telefono']]
                    cola = [n['deuda_hoy']]
                    for c in n['cobros']:
                        cobro = [c['concepto'], c['emision'], c['vencimiento'], c['estado'], c['situacion_txt'], c['monto'],
                                 c['condonado'], c['pagado'], c['saldo']]
                        movs = [('Pago con abono' if p['con_abono'] else 'Pago', p) for p in c['pagos']] + \
                               [('Devolución', d) for d in c['devoluciones']]
                        if not movs:
                            yield base + cobro + ['Sin pagos', '', '', '', '', ''] + cola
                        for i, (tipo, m) in enumerate(movs):
                            yield base + (cobro if i == 0 else [c['concepto'], c['emision'], c['vencimiento'], c['estado'],
                                                                c['situacion_txt'], '', '', '', '']) + [
                                tipo, m['fecha'], m['recibo'] or '', nombres.get(m['metodo'], m['metodo']), m['monto'],
                                m.get('usuario', '')] + cola
                    for a in n['abonos']:
                        yield base + ['Abono a cuenta (por día)', '', '', '', '', '', '', '', '', 'Abono', a['fecha'],
                                      a['recibo'] or '', nombres.get(a['metodo'], a['metodo']), a['monto'], a['usuario']] + cola
                    for d in n['devoluciones_cuenta']:
                        yield base + ['Devolución de saldo a favor', '', '', '', '', '', '', '', '', 'Devolución', d['fecha'],
                                      d['recibo'] or '', nombres.get(d['metodo'], d['metodo']), d['monto'], ''] + cola
                    if not (n['cobros'] or n['abonos'] or n['devoluciones_cuenta']):
                        yield base + ['Sin movimiento en el período', '', '', '', '', '', '', '', '', '', '', '', '', '', ''] + cola
    return f'informe_economico_{f.sufijo}.csv', cabecera, filas()


# ══════════════════════════════════════════════════════════════════
#  DETALLES PARA LOS DEMÁS REPORTES (asistencia, cobros, deudas, niños, inventario)
# ══════════════════════════════════════════════════════════════════
def _min_a_hhmm(minutos):
    return f'{int(minutos) // 60:02d}:{int(minutos) % 60:02d}' if minutos is not None else ''


def _promedio_hora(horas):
    horas = [h.hour * 60 + h.minute for h in horas if h]
    return sum(horas) / len(horas) if horas else None


def _suc_sala_clave(i):
    return (i.sucursal.nombre, i.sala.nombre)


def detalle_asistencia(f):
    """Asistencia del período por sucursal/sala, día, niño, motivos de ausencia y retiros no autorizados."""
    registros = list(consulta_asistencia(Filtros(**{**f.__dict__, 'estado': None})))
    P, J, A = Asistencia.ESTADO_PRESENTE, Asistencia.ESTADO_AUSENTE_JUSTIFICADO, Asistencia.ESTADO_AUSENTE

    def nuevo():
        return {'presentes': 0, 'justificados': 0, 'ausentes': 0, 'total': 0, 'entradas': [], 'salidas': []}

    def sumar(d, a):
        d['total'] += 1
        d['presentes' if a.estado == P else 'justificados' if a.estado == J else 'ausentes'] += 1
        if a.estado == P:
            d['entradas'].append(a.hora_entrada)
            d['salidas'].append(a.hora_salida)

    def cerrar(d):
        d['porcentaje'] = _pct(d['presentes'], d['total'])
        d['hora_entrada'] = _min_a_hhmm(_promedio_hora(d.pop('entradas')))
        d['hora_salida'] = _min_a_hhmm(_promedio_hora(d.pop('salidas')))
        return d

    por_dia, por_sala, por_nino, motivos, no_autorizados = {}, {}, {}, {}, []
    for a in registros:                      # ya vienen ordenados por fecha
        i = a.inscripcion
        sumar(por_dia.setdefault(a.fecha, nuevo()), a)
        sumar(por_sala.setdefault(_suc_sala_clave(i), nuevo()), a)
        n = por_nino.setdefault(i.id, {**nuevo(), 'nino': i.nino.nombre_completo, 'sucursal': i.sucursal.nombre,
                                       'sala': i.sala.nombre, 'turno': i.turno.nombre, 'racha': 0, 'racha_max': 0,
                                       'ultima_falta': None})
        sumar(n, a)
        if a.estado == A:
            n['racha'] += 1
            n['racha_max'] = max(n['racha_max'], n['racha'])
            n['ultima_falta'] = a.fecha
        else:
            n['racha'] = 0
        if a.estado in (A, J):
            m = (a.motivo_ausencia or '').strip()
            k = (m.lower() if m else 'sin motivo registrado', 'justificado' if a.estado == J else 'sin justificar')
            motivos.setdefault(k, {'motivo': m or 'Sin motivo registrado', 'tipo': k[1], 'veces': 0})['veces'] += 1
        if a.estado == P and a.retirado_por and not a.retiro_autorizado:
            no_autorizados.append({'fecha': a.fecha, 'nino': i.nino.nombre_completo, 'sala': i.sala.nombre,
                                   'retiro': a.retirado_por, 'hora': _hora(a.hora_salida), 'obs': a.obs_salida})
    ninos = sorted((cerrar(n) for n in por_nino.values()), key=lambda x: (x['sucursal'], x['sala'], x['nino']))
    salas = []
    sucursales = {}
    for (suc, sala), d in sorted(por_sala.items()):
        cerrar(d)
        salas.append({'sucursal': suc, 'sala': sala, **d})
        s = sucursales.setdefault(suc, {'sucursal': suc, **nuevo()})
        for k in ('presentes', 'justificados', 'ausentes', 'total'):
            s[k] += d[k]
    for s in sucursales.values():
        s['porcentaje'] = _pct(s['presentes'], s['total'])
        s.pop('entradas'), s.pop('salidas')
    dias = [{'fecha': dia, **cerrar(d)} for dia, d in sorted(por_dia.items())]
    sin_justificar = [n for n in ninos if n['ausentes'] >= 3 or n['racha_max'] >= 3]
    return {
        'dias': dias, 'salas': salas, 'sucursales': sorted(sucursales.values(), key=lambda x: x['sucursal']),
        'ninos': ninos, 'alertas': sorted(sin_justificar, key=lambda x: (-x['racha_max'], -x['ausentes'])),
        'motivos': sorted(motivos.values(), key=lambda x: -x['veces']),
        'retiros_no_autorizados': no_autorizados, 'total_registros': len(registros),
    }


def _dias_atraso(c, hoy=None):
    hoy = hoy or date.today()
    return max((hoy - c.fecha_vencimiento).days, 0) if c.fecha_vencimiento else 0


T_CURSO = 'Ya se debe, aún no vence (ciclo en curso)'
T_FUTURO = 'Por adelantado (ciclo futuro, aún no se debe)'
_TRAMOS = [(T_CURSO, None, 0), ('1 a 30 días de atraso', 1, 30), ('31 a 60 días de atraso', 31, 60),
           ('61 a 90 días de atraso', 61, 90), ('Más de 90 días de atraso', 91, None), (T_FUTURO, None, None)]


def _tramo(dias, futuro=False):
    if futuro and not dias:
        return T_FUTURO
    if not dias:
        return T_CURSO
    for nombre, lo, hi in _TRAMOS[1:5]:
        if dias >= lo and (hi is None or dias <= hi):
            return nombre
    return _TRAMOS[4][0]


def detalle_cobros(f):
    """Cobros emitidos en el período con sus pagos, atraso, y resúmenes por sucursal, sala, tipo, estado y antigüedad."""
    hoy = date.today()
    filas, tot = [], {'emitido': CERO, 'condonado': CERO, 'pagado': CERO, 'saldo': CERO, 'futuro': CERO}
    inc = {'cantidad': 0, 'monto': CERO}
    acum = {k: {} for k in ('sucursal', 'sala', 'tipo', 'estado', 'tramo', 'metodo')}

    def sumar(grupo, clave, **valores):
        x = acum[grupo].setdefault(clave, {'cobros': 0, 'emitido': CERO, 'condonado': CERO, 'pagado': CERO, 'saldo': CERO})
        x['cobros'] += 1
        for k, v in valores.items():
            x[k] += v

    nombres = dict(METODOS)
    for c in consulta_cobros(f):
        i = c.inscripcion
        pagado, saldo = pagado_y_saldo(c)
        anulado = c.estado == Cobro.ESTADO_ANULADO
        atraso = _dias_atraso(c, hoy) if saldo > 0 else 0
        pagos = sorted(c.pagos.all(), key=lambda p: (p.fecha_pago, p.created_at))
        filas.append({
            'cobro': c, 'nino': i.nino.nombre_completo, 'sucursal': i.sucursal.nombre, 'sala': i.sala.nombre,
            'concepto': _concepto_cobro(c), 'pagado': pagado, 'saldo': saldo, 'atraso': atraso, 'anulado': anulado,
            'situacion': SIT_PAGADO if anulado else situacion_cobro(c, saldo, hoy),
            'situacion_txt': 'Anulado' if anulado else SITUACIONES[situacion_cobro(c, saldo, hoy)],
            'pagos': [{'fecha': p.fecha_pago, 'recibo': p.numero_recibo, 'metodo': nombres.get(p.metodo_pago, p.metodo_pago),
                       'monto': p.monto, 'con_abono': p.abono_origen_id is not None} for p in pagos],
        })
        if anulado:
            sumar('estado', c.get_estado_display())
            continue
        if c.estado == Cobro.ESTADO_PAGADO and saldo > 0:
            inc['cantidad'] += 1
            inc['monto'] += saldo
        v = {'emitido': c.monto_final, 'condonado': c.monto_condonado, 'pagado': pagado, 'saldo': saldo}
        for k, x in v.items():
            tot[k] += x
        sumar('sucursal', i.sucursal.nombre, **v)
        sumar('sala', (i.sucursal.nombre, i.sala.nombre), **v)
        sumar('tipo', c.get_tipo_display(), **v)
        sumar('estado', c.get_estado_display(), **v)
        if saldo > 0:
            sumar('tramo', _tramo(atraso, situacion_cobro(c, saldo, hoy) == SIT_FUTURO), saldo=saldo)
            if situacion_cobro(c, saldo, hoy) == SIT_FUTURO:
                tot['futuro'] += saldo
        for p in pagos:
            if p.abono_origen_id is None:
                sumar('metodo', nombres.get(p.metodo_pago, p.metodo_pago), pagado=p.monto)
            else:
                sumar('metodo', 'Con saldo a favor (abono)', pagado=p.monto)
    orden_tramo = [t[0] for t in _TRAMOS]
    return {
        'filas': filas, 'totales': tot, 'incongruentes': inc,
        'por_sucursal': sorted(([k, v] for k, v in acum['sucursal'].items())),
        'por_sala': sorted(([k, v] for k, v in acum['sala'].items())),
        'por_tipo': sorted(([k, v] for k, v in acum['tipo'].items())),
        'por_estado': sorted(([k, v] for k, v in acum['estado'].items())),
        'por_tramo': sorted(([k, v] for k, v in acum['tramo'].items()), key=lambda x: orden_tramo.index(x[0])),
        'por_metodo': sorted(([k, v] for k, v in acum['metodo'].items())),
    }


def detalle_deudas(sucursal=None, sala=None):
    """Deudas con los cobros pendientes de cada niño, días de atraso, tramos y subtotales por sucursal y sala."""
    base = listar_deudas(sucursal, sala)
    ids = [f['inscripcion'] for f in base['filas']]
    pendientes, adelantados = {}, {}
    qs = (Cobro.objects.filter(inscripcion_id__in=ids).exclude(estado__in=[Cobro.ESTADO_ANULADO])
          .prefetch_related('pagos', 'devoluciones').select_related('inscripcion').order_by('fecha_vencimiento'))
    for c in qs:
        pagado, saldo = pagado_y_saldo(c)
        if saldo > 0:
            fila = {'concepto': _concepto_cobro(c), 'vencimiento': c.fecha_vencimiento, 'saldo': saldo,
                    'pagado': pagado, 'atraso': _dias_atraso(c)}
            destino = adelantados if situacion_cobro(c, saldo) == SIT_FUTURO else pendientes
            destino.setdefault(str(c.inscripcion_id), []).append(fila)
    telefonos = {}
    from ninos.models import NinoTutor
    nino_de = {str(i.id): i.nino_id for i in Inscripcion.objects.filter(id__in=ids).only('id', 'nino_id')}
    for nt in NinoTutor.objects.filter(nino_id__in=set(nino_de.values())).select_related('tutor'):
        t = nt.tutor
        telefonos.setdefault(nt.nino_id, []).append((not nt.es_principal, f'{t.nombres} {t.apellidos}', t.telefono,
                                                     t.telefono_alt, t.get_parentesco_display()))
    por_suc, por_sala, tramos = {}, {}, {}
    for x in base['filas']:
        pend = pendientes.get(x['inscripcion'], [])
        x['pendientes'] = pend
        x['adelantados'] = adelantados.get(x['inscripcion'], [])
        x['adelantado'] = sum((a['saldo'] for a in x['adelantados']), CERO)
        x['atraso'] = max((p['atraso'] for p in pend), default=0)
        x['sin_cobro_emitido'] = max(x['debe'] - sum((p['saldo'] for p in pend), CERO), CERO)
        x['contactos'] = [{'nombre': n, 'telefono': tel, 'alterno': alt, 'parentesco': par}
                          for _, n, tel, alt, par in sorted(telefonos.get(nino_de.get(x['inscripcion']), []))]
        for d, clave in ((por_suc, x['sucursal']), (por_sala, (x['sucursal'], x['sala']))):
            g = d.setdefault(clave, {'ninos': 0, 'debe': CERO})
            g['ninos'] += 1
            g['debe'] += x['debe']
        t = tramos.setdefault(_tramo(x['atraso']), {'ninos': 0, 'debe': CERO})
        t['ninos'] += 1
        t['debe'] += x['debe']
    orden = [t[0] for t in _TRAMOS]
    base['por_sucursal'] = sorted(por_suc.items())
    base['por_sala'] = sorted(por_sala.items())
    base['por_tramo'] = sorted(tramos.items(), key=lambda kv: orden.index(kv[0]))
    # Cobros por adelantado de estos mismos niños: existen pero NO forman parte de la deuda
    base['adelantado'] = sum((x['adelantado'] for x in base['filas']), CERO)
    base['glosario'] = GLOSARIO_COBRANZA
    return base


def detalle_ninos(f):
    """Niños inscritos con edad, fechas, salud, tutores, estado de pago y resúmenes (ocupación, turno, modalidad, edad)."""
    insc = list(consulta_ninos(f))
    deudas = {x['inscripcion']: x['debe'] for x in listar_deudas(f.sucursal, f.sala)['filas']}
    ocupacion = [o for o in resumen_ocupacion(f.sucursal)['por_sala']
                 if not f.sala or o['sala'] == str(f.sala)]
    filas = []
    for i in insc:
        n = i.nino
        tutores = sorted(n.tutores.all(), key=lambda x: not x.es_principal)
        filas.append({
            'inscripcion': i, 'nino': n, 'edad': _edad_anios(n.edad_en_meses), 'meses': n.edad_en_meses,
            'debe': deudas.get(str(i.id), CERO),
            'salud': ' · '.join(x for x in [f'Alergias: {n.alergias.strip()}' if (n.alergias or '').strip() else '',
                                             f'Condiciones: {n.condiciones_medicas.strip()}' if (n.condiciones_medicas or '').strip() else '',
                                             f'Medicación: {n.medicacion_habitual.strip()}' if (n.medicacion_habitual or '').strip() else ''] if x),
            'tutores': [{'nombre': f'{t.tutor.nombres} {t.tutor.apellidos}', 'parentesco': t.tutor.get_parentesco_display(),
                         'telefono': t.tutor.telefono, 'alterno': t.tutor.telefono_alt, 'principal': t.es_principal,
                         'puede_retirar': t.puede_retirar} for t in tutores],
        })

    def contar(clave):
        d = {}
        for x in filas:
            d[clave(x)] = d.get(clave(x), 0) + 1
        return sorted(d.items())

    def rango_edad(x):
        a = x['meses'] // 12
        return 'Menos de 1 año' if a < 1 else f'{a} año' if a == 1 else f'{a} años'
    return {
        'filas': filas, 'ocupacion': ocupacion,
        'por_turno': contar(lambda x: (x['inscripcion'].sucursal.nombre, x['inscripcion'].turno.nombre)),
        'por_modalidad': contar(lambda x: x['inscripcion'].get_modalidad_pago_display()),
        'por_genero': contar(lambda x: x['nino'].get_genero_display()),
        'por_edad': sorted(contar(rango_edad), key=lambda kv: (kv[0] != 'Menos de 1 año', int(kv[0].split()[0]) if kv[0][0].isdigit() else 0)),
        'con_deuda': sum(1 for x in filas if x['debe'] > 0), 'con_salud': sum(1 for x in filas if x['salud']),
        'con_plan_misael': sum(1 for x in filas if x['nino'].tiene_plan_misael),
        'sin_tutor': [x for x in filas if not x['tutores']],
    }


def detalle_inventario(f):
    """Stock actual por categoría y los movimientos (entradas, salidas, ajustes) del período."""
    from inventario.models import MovimientoInventario as Mov
    items = list(consulta_inventario(f))
    movs = (Mov.objects.filter(item__in=[i.id for i in items], fecha__gte=f.desde, fecha__lte=f.hasta)
            .select_related('item__sucursal', 'registrado_por').order_by('fecha', 'created_at'))
    por_item = {}
    lista = []
    for m in movs:
        x = por_item.setdefault(m.item_id, {'entradas': 0, 'salidas': 0, 'ajuste': 0, 'movs': 0})
        x['movs'] += 1
        if m.tipo == Mov.TIPO_ENTRADA:
            x['entradas'] += m.cantidad
            delta = m.cantidad
        elif m.tipo == Mov.TIPO_SALIDA:
            x['salidas'] += m.cantidad
            delta = -m.cantidad
        else:
            delta = (m.stock_resultante - m.stock_anterior) if m.stock_resultante is not None and m.stock_anterior is not None else None
            x['ajuste'] += delta or 0
        lista.append({'fecha': m.fecha, 'item': m.item.nombre, 'sucursal': m.item.sucursal.nombre, 'tipo': m.get_tipo_display(),
                      'tipo_clave': m.tipo, 'cantidad': m.cantidad, 'delta': delta, 'unidad': m.item.unidad, 'motivo': m.motivo,
                      'anterior': m.stock_anterior, 'resultante': m.stock_resultante,
                      'usuario': m.registrado_por.nombre_completo if m.registrado_por else 'Sin registrar'})
    categorias = {}
    for it in items:
        c = categorias.setdefault((it.sucursal.nombre, it.get_categoria_display()), {'items': 0, 'unidades': 0, 'bajos': 0})
        c['items'] += 1
        c['unidades'] += it.stock_actual
        c['bajos'] += 1 if it.alerta_stock_bajo else 0
    return {
        'items': items, 'por_item': por_item, 'movimientos': lista, 'categorias': sorted(categorias.items()),
        'agotados': [i for i in items if i.stock_actual == 0],
        'bajos': [i for i in items if i.alerta_stock_bajo and i.stock_actual > 0],
        'sin_movimiento': [i for i in items if i.id not in por_item],
    }


EXPORTADORES = {
    'asistencia': export_asistencia,
    'cobros':     export_cobros,
    'ninos':      export_ninos,
    'inventario': export_inventario,
    'deudas':     export_deudas,
    'cierre-caja': export_cierre_caja,
    'informe-economico': export_informe_economico,
}


def escribir_csv(respuesta, cabecera, filas):
    """CSV para Excel: BOM UTF-8 (tildes y ñ) y comillas/comas escapadas por csv.writer."""
    respuesta.write('\ufeff')
    w = csv.writer(respuesta, lineterminator='\r\n')
    w.writerow([celda(c) for c in cabecera])
    n = 0
    for fila in filas:
        w.writerow([celda(v) for v in fila])
        n += 1
    return n
