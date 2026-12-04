from django.contrib import admin

from .models import RegistroRespaldo


@admin.register(RegistroRespaldo)
class RegistroRespaldoAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'nombre', 'ip', 'tablas', 'registros', 'bytes', 'exitoso')
    readonly_fields = [f.name for f in RegistroRespaldo._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
