from django.urls import path

from .views import DescargarRespaldoView, HistorialRespaldoView

urlpatterns = [
    path('descargar/', DescargarRespaldoView.as_view(), name='respaldo-descargar'),
    path('historial/', HistorialRespaldoView.as_view(), name='respaldo-historial'),
]
