"""Descarga de la copia de la base de datos: permisos, contenido del ZIP, secretos y restauración."""
import csv
import io
import json
import zipfile

from django.core.management import call_command
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from accounts.models import Usuario
from core.models import Sucursal
from inscripciones.models import Pago
from reportes.tests_cierre_pdf import CajaBase
from ninos.models import Nino

from .models import RegistroRespaldo

URL = '/api/respaldo/descargar/'
CLAVE = 'Clave-segura-123'


class RespaldoTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(email='admin@x.test', password=CLAVE, nombres='Ana', apellidos='Admin',
                                                 rol=Usuario.ROL_ADMIN)
        self.directora = Usuario.objects.create_user(email='dir@x.test', password=CLAVE, nombres='D', apellidos='Dir',
                                                     rol=Usuario.ROL_DIRECTORA)
        self.suc = Sucursal.objects.create(nombre='Camacho', direccion='Av. 1', telefono='1')
        self.nino = Nino.objects.create(nombres='=HYPERLINK("http://malo")', apellidos='Nogales Paz',
                                        fecha_nacimiento='2025-01-01', genero='M', alergias='Maní')
        Token.objects.create(user=self.admin)
        self.c = APIClient()
        self.c.force_authenticate(self.admin)

    def descargar(self, clave=CLAVE, cliente=None):
        return (cliente or self.c).post(URL, {'password': clave}, format='json')

    def abrir(self, r):
        self.assertEqual(r.status_code, 200, getattr(r, 'data', ''))
        return zipfile.ZipFile(io.BytesIO(b''.join(r.streaming_content)))

    # ── Permisos ───────────────────────────────────────────────
    def test_solo_el_admin_puede_descargar(self):
        for usuario in (self.directora, None):
            c = APIClient()
            if usuario:
                c.force_authenticate(usuario)
            r = self.descargar(cliente=c)
            self.assertIn(r.status_code, (401, 403))
        self.assertEqual(RegistroRespaldo.objects.count(), 0)

    def test_el_historial_tambien_es_solo_admin(self):
        c = APIClient()
        c.force_authenticate(self.directora)
        self.assertEqual(c.get('/api/respaldo/historial/').status_code, 403)
        self.assertEqual(self.c.get('/api/respaldo/historial/').status_code, 200)

    def test_exige_la_contrasena_y_deja_registro_del_intento(self):
        for clave in ('mala', ''):
            r = self.descargar(clave)
            self.assertEqual(r.status_code, 400)
        self.assertEqual(RegistroRespaldo.objects.filter(exitoso=False).count(), 2)
        self.assertFalse(RegistroRespaldo.objects.filter(exitoso=True).exists())

    # ── Contenido ──────────────────────────────────────────────
    def test_el_zip_trae_json_csv_y_leeme(self):
        r = self.descargar()
        self.assertEqual(r['Content-Type'], 'application/zip')
        self.assertEqual(r['Cache-Control'], 'no-store')
        self.assertIn('misael_kids_respaldo_', r['Content-Disposition'])
        z = self.abrir(r)
        nombres = z.namelist()
        for esperado in ('base_de_datos.json', 'LEEME.txt', 'version.json', 'csv/ninos_nino.csv', 'csv/accounts_usuario.csv'):
            self.assertIn(esperado, nombres)
        datos = json.loads(z.read('base_de_datos.json'))
        self.assertIn('ninos.nino', {d['model'] for d in datos})
        leeme = z.read('LEEME.txt').decode()
        self.assertIn('Ana Admin', leeme)
        self.assertIn('ninos.nino', leeme)

    def test_registra_quien_descargo(self):
        self.descargar()
        reg = RegistroRespaldo.objects.get()
        self.assertTrue(reg.exitoso)
        self.assertEqual(reg.usuario, self.admin)
        self.assertEqual(reg.nombre, 'Ana Admin')
        self.assertGreater(reg.registros, 0)
        self.assertGreater(reg.bytes, 0)

    # ── Secretos ───────────────────────────────────────────────
    def test_los_csv_no_traen_contrasenas_y_nada_trae_tokens_ni_sesiones(self):
        z = self.abrir(self.descargar())
        filas = list(csv.reader(io.StringIO(z.read('csv/accounts_usuario.csv').decode('utf-8-sig'))))
        self.assertNotIn('password', filas[0])
        self.assertNotIn(self.admin.password, z.read('csv/accounts_usuario.csv').decode('utf-8-sig'))
        todo = ' '.join(z.namelist())
        self.assertNotIn('authtoken', todo)
        self.assertNotIn('session', todo)
        datos = json.loads(z.read('base_de_datos.json'))
        self.assertNotIn('authtoken.token', {d['model'] for d in datos})
        self.assertNotIn(Token.objects.get().key, z.read('base_de_datos.json').decode())

    def test_el_json_conserva_las_contrasenas_cifradas_para_poder_restaurar(self):
        z = self.abrir(self.descargar())
        usuarios = [d for d in json.loads(z.read('base_de_datos.json')) if d['model'] == 'accounts.usuario']
        self.assertTrue(all(u['fields']['password'].startswith(('pbkdf2_', 'argon2', 'bcrypt', 'md5', '!')) for u in usuarios))
        self.assertNotIn(CLAVE, z.read('base_de_datos.json').decode())

    def test_un_texto_que_parece_formula_no_se_ejecuta_en_excel(self):
        z = self.abrir(self.descargar())
        texto = z.read('csv/ninos_nino.csv').decode('utf-8-sig')
        self.assertIn("'=HYPERLINK", texto)

    # ── Se puede restaurar ─────────────────────────────────────
    def test_la_copia_se_puede_restaurar(self):
        z = self.abrir(self.descargar())
        ruta = '/tmp/_restaurar_test.json'
        with open(ruta, 'wb') as fh:
            fh.write(z.read('base_de_datos.json'))
        id_nino = self.nino.id
        Nino.objects.all().delete()
        self.assertFalse(Nino.objects.exists())
        call_command('loaddata', ruta, verbosity=0)
        self.assertEqual(Nino.objects.get(id=id_nino).alergias, 'Maní')
        self.assertTrue(Usuario.objects.get(email='admin@x.test').check_password(CLAVE))

    def test_no_deja_archivos_temporales(self):
        import glob
        antes = set(glob.glob('/tmp/respaldo_*'))
        r = self.descargar()
        b''.join(r.streaming_content)
        r.close()
        self.assertEqual(set(glob.glob('/tmp/respaldo_*')), antes)


class RespaldoUsuariosSinEmailTests(CajaBase):
    """Regresión: usuarios que entran con nombre de usuario (sin email) no deben perder sus relaciones."""

    def test_restaurar_conserva_quien_registro_cada_pago(self):
        recep = Usuario.objects.create_user(username='Erika@2026', password=CLAVE, nombres='Erika', apellidos='R',
                                            rol=Usuario.ROL_EDUCADORA)
        self.assertIsNone(recep.email)
        p = self.pago(self.insc1, 40, 'efectivo', usuario=recep)
        admin = Usuario.objects.create_user(email='a@x.test', password=CLAVE, nombres='A', apellidos='A', rol=Usuario.ROL_ADMIN)
        c = APIClient()
        c.force_authenticate(admin)
        z = zipfile.ZipFile(io.BytesIO(b''.join(c.post(URL, {'password': CLAVE}, format='json').streaming_content)))
        datos = z.read('base_de_datos.json').decode()
        self.assertNotIn('[\n  null\n ]', datos)
        ruta = '/tmp/_restaurar_sin_email.json'
        with open(ruta, 'w', encoding='utf-8') as fh:
            fh.write(datos)
        Pago.objects.all().delete()
        call_command('loaddata', ruta, verbosity=0)
        self.assertEqual(Pago.objects.get(id=p.id).registrado_por_id, recep.id)
