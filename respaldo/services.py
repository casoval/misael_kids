"""
respaldo/services.py
Copia de la base de datos en un ZIP:

  base_de_datos.json   Todo, para restaurar (python manage.py loaddata base_de_datos.json).
  csv/<app>_<tabla>.csv Una hoja por tabla, para abrir en Excel (sin contraseñas ni claves).
  LEEME.txt            Qué trae, cuándo y quién la sacó, y cómo restaurarla.

No incluye las fotos ni los documentos subidos (viven en Cloudinary, no en la base).
El archivo se arma en el disco (no en memoria) para que una base grande no agote la RAM.
"""
import csv
import json
import os
import tempfile
import zipfile
from datetime import datetime

from django.apps import apps
from django.core.management import call_command
from django.utils import timezone

# Tablas que no se copian: se regeneran solas o no sirven de nada fuera de este servidor.
EXCLUIR = [
    'contenttypes', 'auth.permission', 'sessions', 'admin.logentry',
    'authtoken.token',          # tokens de acceso: nunca deben salir del servidor
    'respaldo.registrorespaldo',
]
# Campos que nunca van a los CSV (el JSON los conserva porque sin ellos no se puede restaurar).
_SECRETOS = ('password', 'api_key', 'apikey', 'secret', 'token')
VERSION = 1


def _excluida(modelo):
    return modelo._meta.label_lower in EXCLUIR or modelo._meta.app_label in [e for e in EXCLUIR if '.' not in e]


def modelos_a_copiar():
    return [m for m in apps.get_models() if not _excluida(m) and not m._meta.proxy and not m._meta.auto_created]


def _valor_csv(v):
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'Sí' if v else 'No'
    if isinstance(v, datetime):
        return timezone.localtime(v).strftime('%Y-%m-%d %H:%M:%S') if timezone.is_aware(v) else v.strftime('%Y-%m-%d %H:%M:%S')
    texto = str(v)
    # Evita que Excel ejecute como fórmula un texto que empieza con = + - @
    return "'" + texto if texto and texto[0] in ('=', '+', '-', '@', '\t', '\r') else texto


def _csv_de(modelo, ruta):
    campos = [f for f in modelo._meta.concrete_fields if not any(s in f.name.lower() for s in _SECRETOS)]
    n = 0
    with open(ruta, 'w', newline='', encoding='utf-8-sig') as fh:        # utf-8-sig: Excel respeta las tildes
        w = csv.writer(fh)
        w.writerow([f.name for f in campos])
        for obj in modelo._default_manager.all().iterator(chunk_size=1000):
            w.writerow([_valor_csv(getattr(obj, f.attname)) for f in campos])
            n += 1
    return n


def _leeme(usuario, conteos, ahora):
    filas = '\n'.join(f'  {etq:<40}{n:>8}' for etq, n in sorted(conteos.items()))
    return f"""COPIA DE LA BASE DE DATOS — Misael Kids
=======================================
Generada el {ahora:%d/%m/%Y a las %H:%M} por {usuario.nombre_completo} ({usuario.rol}).

CONTENIDO
  base_de_datos.json   Copia completa. Sirve para restaurar el sistema.
  csv/                 Una hoja por tabla para abrir en Excel. No traen contraseñas ni claves.
  LEEME.txt            Este archivo.

REGISTROS POR TABLA
{filas}

CUIDADO
  - Este archivo tiene datos personales de niños, familias y personal, y las contraseñas
    cifradas de todos los usuarios. Guárdalo en un lugar privado, no lo mandes por WhatsApp
    ni correo, y bórralo de los equipos compartidos.
  - NO incluye las fotos ni los documentos subidos (están en Cloudinary, no en la base).

CÓMO RESTAURAR (solo personal técnico)
  1. Usa la MISMA versión del sistema con la que se generó la copia (formato v{VERSION}).
  2. Crea una base vacía y aplica las migraciones:  python manage.py migrate
  3. Carga la copia:                                 python manage.py loaddata base_de_datos.json
"""


def generar_respaldo(usuario):
    """
    Arma el ZIP y devuelve (ruta_del_zip, resumen). Quien llama debe borrar el archivo al terminar.
    resumen = {'tablas': int, 'registros': int, 'bytes': int, 'nombre': str}
    """
    ahora = timezone.localtime()
    carpeta = tempfile.mkdtemp(prefix='respaldo_')
    ruta_zip = os.path.join(carpeta, f'misael_kids_respaldo_{ahora:%Y-%m-%d_%H%M}.zip')
    try:
        ruta_json = os.path.join(carpeta, 'base_de_datos.json')
        with open(ruta_json, 'w', encoding='utf-8') as fh:
            # Sin claves naturales: Django referencia a los usuarios por su email, y en este sistema
            # muchos usuarios entran con nombre de usuario y no tienen email (se perdía quién registró cada
            # pago). Con las llaves primarias (UUID) cada relación se conserva exacta.
            call_command('dumpdata', exclude=EXCLUIR, indent=1, stdout=fh, verbosity=0)

        conteos, csvs = {}, []
        for m in modelos_a_copiar():
            ruta = os.path.join(carpeta, f'{m._meta.app_label}_{m._meta.model_name}.csv')
            conteos[f'{m._meta.app_label}.{m._meta.model_name}'] = _csv_de(m, ruta)
            csvs.append((ruta, f'csv/{m._meta.app_label}_{m._meta.model_name}.csv'))

        with zipfile.ZipFile(ruta_zip, 'w', zipfile.ZIP_DEFLATED) as z:
            z.write(ruta_json, 'base_de_datos.json')
            for ruta, nombre in csvs:
                z.write(ruta, nombre)
            z.writestr('LEEME.txt', _leeme(usuario, conteos, ahora))
            z.writestr('version.json', json.dumps({'formato': VERSION, 'generado': ahora.isoformat(), 'tablas': conteos}, indent=1))
        for ruta, _ in csvs:
            os.remove(ruta)
        os.remove(ruta_json)
        return ruta_zip, {'tablas': len(conteos), 'registros': sum(conteos.values()),
                          'bytes': os.path.getsize(ruta_zip), 'nombre': os.path.basename(ruta_zip)}
    except Exception:
        limpiar(ruta_zip)
        raise


def limpiar(ruta_zip):
    """Borra el ZIP temporal y su carpeta."""
    carpeta = os.path.dirname(ruta_zip)
    try:
        for f in os.listdir(carpeta):
            os.remove(os.path.join(carpeta, f))
        os.rmdir(carpeta)
    except OSError:
        pass
