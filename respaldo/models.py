from django.conf import settings
from django.db import models

from core.models import ModeloBase


class RegistroRespaldo(ModeloBase):
    """Quién descargó una copia de la base de datos, cuándo y desde dónde (auditoría)."""
    usuario    = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    nombre     = models.CharField(max_length=200, blank=True, help_text='Nombre del usuario al momento de descargar')
    ip         = models.GenericIPAddressField(null=True, blank=True)
    tablas     = models.PositiveIntegerField(default=0)
    registros  = models.PositiveIntegerField(default=0)
    bytes      = models.PositiveBigIntegerField(default=0)
    exitoso    = models.BooleanField(default=True)
    detalle    = models.CharField(max_length=300, blank=True)

    class Meta:
        verbose_name        = 'Registro de respaldo'
        verbose_name_plural = 'Registros de respaldo'
        ordering            = ['-created_at']

    def __str__(self):
        return f'{self.created_at:%d/%m/%Y %H:%M} — {self.nombre}'
