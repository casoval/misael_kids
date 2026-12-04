import logging

from django.http import FileResponse
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.permissions import SoloAdmin
from .models import RegistroRespaldo
from . import services

logger = logging.getLogger(__name__)


def _ip(request):
    return (request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip() or request.META.get('REMOTE_ADDR')) or None


def _sin_cache(r):
    r['Cache-Control'] = 'no-store'
    return r


class DescargarRespaldoView(APIView):
    """
    POST /api/respaldo/descargar/   {"password": "<la contraseña del admin>"}
    Solo el rol admin. Pide la contraseña otra vez para que un token robado no baste para llevarse
    toda la base. Limitado en cantidad por hora y cada intento queda registrado.
    """
    permission_classes = [SoloAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'respaldo'

    def post(self, request):
        usuario = request.user
        if not usuario.check_password(request.data.get('password') or ''):
            RegistroRespaldo.objects.create(usuario=usuario, nombre=usuario.nombre_completo, ip=_ip(request),
                                            exitoso=False, detalle='Contraseña incorrecta')
            logger.warning('Respaldo rechazado (contraseña incorrecta): usuario=%s ip=%s', usuario.pk, _ip(request))
            raise ValidationError({'password': 'La contraseña no es correcta.'})
        try:
            ruta, res = services.generar_respaldo(usuario)
        except Exception as exc:                               # no se filtra el detalle técnico al navegador
            logger.exception('Falló la copia de la base de datos')
            RegistroRespaldo.objects.create(usuario=usuario, nombre=usuario.nombre_completo, ip=_ip(request),
                                            exitoso=False, detalle=f'Error: {type(exc).__name__}'[:300])
            raise ValidationError({'detail': 'No se pudo generar la copia. Revisa el registro del servidor.'})
        RegistroRespaldo.objects.create(usuario=usuario, nombre=usuario.nombre_completo, ip=_ip(request),
                                        tablas=res['tablas'], registros=res['registros'], bytes=res['bytes'])
        logger.warning('Respaldo descargado: usuario=%s ip=%s tablas=%s registros=%s bytes=%s',
                       usuario.pk, _ip(request), res['tablas'], res['registros'], res['bytes'])
        archivo = open(ruta, 'rb')
        respuesta = FileResponse(archivo, content_type='application/zip', as_attachment=True, filename=res['nombre'])
        # Se borra el temporal cuando Django termina de enviar la respuesta.
        respuesta._resource_closers.append(lambda: services.limpiar(ruta))
        respuesta['X-Filas'] = str(res['registros'])
        return _sin_cache(respuesta)


class HistorialRespaldoView(APIView):
    """GET /api/respaldo/historial/ → las últimas 20 descargas (solo admin)."""
    permission_classes = [SoloAdmin]

    def get(self, request):
        filas = RegistroRespaldo.objects.all()[:20]
        return _sin_cache(Response([{
            'fecha': r.created_at, 'usuario': r.nombre, 'ip': r.ip, 'tablas': r.tablas, 'registros': r.registros,
            'bytes': r.bytes, 'exitoso': r.exitoso, 'detalle': r.detalle} for r in filas]))
