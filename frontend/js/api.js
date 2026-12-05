/* ═══════════════════════════════════════════════════════════════
   Misael Kids — API client y utilidades globales
   Todas las páginas importan este archivo primero
═══════════════════════════════════════════════════════════════ */

const API_BASE = '/api';  // Relativo — funciona en cualquier puerto

/* ══════════════════════════════════════
   AUTH — Manejo de sesión JWT
══════════════════════════════════════ */

const Auth = {
  getToken()    { return localStorage.getItem('mk_token'); },
  getRefresh()  { return localStorage.getItem('mk_refresh'); },
  getUsuario()  { return JSON.parse(localStorage.getItem('mk_usuario') || 'null'); },

  guardar(data) {
    localStorage.setItem('mk_token',   data.access);
    localStorage.setItem('mk_refresh', data.refresh);
    localStorage.setItem('mk_usuario', JSON.stringify(data.usuario));
    // El tema es personal: se carga el del perfil de quien acaba de entrar
    if (typeof Tema !== 'undefined') Tema.alIniciarSesion(data.usuario);
  },

  cerrar() {
    localStorage.removeItem('mk_token');
    localStorage.removeItem('mk_refresh');
    localStorage.removeItem('mk_usuario');
    // La pantalla de login vuelve al tema por defecto: no hereda el de quien salió
    localStorage.removeItem('mk_tema_login');
    window.location.href = '/';
  },

  estaLogueado() { return !!this.getToken(); },

  getRol()       { return this.getUsuario()?.rol || null; },

  // Roles del panel interno
  esPersonalInterno() {
    const rol = this.getRol();
    return ['admin','directora','educadora','ayudante','recepcionista','cocina','profesional'].includes(rol);
  },

  // Padres/tutores van al portal
  esTutor() { return this.getRol() === 'tutor'; },

  // Redirige si no está logueado o si el rol no corresponde a la página
  requerirAuth(soloRoles = null) {
    if (!this.estaLogueado()) {
      window.location.href = '/';
      return false;
    }
    if (soloRoles && !soloRoles.includes(this.getRol())) {
      this.redirigirSegunRol();
      return false;
    }
    return true;
  },

  redirigirSegunRol() {
    if (this.esTutor()) {
      window.location.href = '/portal/';
    } else if (this.esPersonalInterno()) {
      window.location.href = '/panel/dashboard/';
    } else {
      this.cerrar();
    }
  },

  async refrescarToken() {
    try {
      const res = await fetch(`${API_BASE}/auth/login/refresh/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh: this.getRefresh() }),
      });
      if (res.ok) {
        const data = await res.json();
        localStorage.setItem('mk_token', data.access);
        return data.access;
      }
    } catch {}
    this.cerrar();
    return null;
  },
};

/* ══════════════════════════════════════
   FETCH con autenticación automática
══════════════════════════════════════ */

async function apiFetch(endpoint, opciones = {}) {
  const token = Auth.getToken();
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...opciones.headers,
  };

  let res = await fetch(`${API_BASE}${endpoint}`, { ...opciones, headers });

  // Si el token expiró, intentar refrescar una vez
  if (res.status === 401) {
    const nuevoToken = await Auth.refrescarToken();
    if (nuevoToken) {
      headers.Authorization = `Bearer ${nuevoToken}`;
      res = await fetch(`${API_BASE}${endpoint}`, { ...opciones, headers });
    }
  }

  if (!res.ok) {
    let errorMsg = `Error ${res.status}`;
    try {
      const err = await res.json();
      errorMsg = Object.values(err).flat().join(' ') || errorMsg;
    } catch {}
    throw new Error(errorMsg);
  }

  // 204 No Content no tiene body
  if (res.status === 204) return null;
  return res.json();
}

// Métodos convenientes
const API = {
  get:    (url)        => apiFetch(url),
  post:   (url, data)  => apiFetch(url, { method: 'POST',   body: JSON.stringify(data) }),
  put:    (url, data)  => apiFetch(url, { method: 'PUT',    body: JSON.stringify(data) }),
  patch:  (url, data)  => apiFetch(url, { method: 'PATCH',  body: JSON.stringify(data) }),
  delete: (url)        => apiFetch(url, { method: 'DELETE' }),
  // Para endpoints que reciben un archivo (foto, PDF...): FormData en vez de
  // JSON. OJO: nunca fijar 'Content-Type' a mano acá — el navegador arma
  // el header multipart con el boundary correcto solo si lo dejamos vacío.
  postForm:  (url, formData) => apiFetchForm(url, formData, 'POST'),
  patchForm: (url, formData) => apiFetchForm(url, formData, 'PATCH'),
  // Descarga un archivo (CSV, etc.) de un endpoint que exige login. Un <a href> normal
  // no envía el token, por eso se pide con fetch y se entrega como Blob.
  // Devuelve { nombre, filas } (filas = cabecera X-Filas, si el servidor la manda).
  // Con { omitirSiVacio: true } no descarga nada si el servidor informa 0 filas.
  // Con { abrir: true } el archivo (p. ej. un PDF) se abre en una pestaña nueva del
  // navegador en vez de guardarse; si el navegador bloquea la pestaña, se descarga.
  descargar: (endpoint, opciones) => apiDescargar(endpoint, opciones),
};

async function apiDescargar(endpoint, { nombre = 'descarga', omitirSiVacio = false, abrir = false } = {}) {
  // La pestaña se abre ANTES de pedir el archivo: dentro del clic el navegador lo permite,
  // después de un await lo bloquearía como ventana emergente.
  let ventana = null;
  if (abrir) {
    ventana = window.open('', '_blank');
    if (ventana) ventana.document.write('<title>Preparando informe…</title><p style="font-family:sans-serif;padding:2rem">Preparando el informe…</p>');
  }
  try {
    return await _apiDescargar(endpoint, { nombre, omitirSiVacio, ventana });
  } catch (err) {
    if (ventana) ventana.close();
    throw err;
  }
}

async function _apiDescargar(endpoint, { nombre, omitirSiVacio, ventana }) {
  const pedir = () => fetch(`${API_BASE}${endpoint}`, { headers: { Authorization: `Bearer ${Auth.getToken()}` } });
  let res = await pedir();
  if (res.status === 401 && await Auth.refrescarToken()) res = await pedir();
  if (!res.ok) {
    let msg = `Error ${res.status}`;
    try { const e = await res.json(); msg = Object.values(e).flat().join(' ') || msg; } catch {}
    throw new Error(msg);
  }
  const cd    = res.headers.get('Content-Disposition') || '';
  const dado  = /filename="?([^";]+)"?/.exec(cd);
  const filas = res.headers.has('X-Filas') ? parseInt(res.headers.get('X-Filas'), 10) : null;
  const archivo = dado ? dado[1] : nombre;
  if (omitirSiVacio && filas === 0) { if (ventana) ventana.close(); return { nombre: archivo, filas, descargado: false }; }
  const blob = await res.blob();
  if (ventana) {
    // Se fuerza el tipo PDF para que el navegador lo muestre en su visor en lugar de guardarlo.
    const tipo = blob.type || (/\.pdf$/i.test(archivo) ? 'application/pdf' : '');
    const urlVer = URL.createObjectURL(tipo ? new Blob([blob], { type: tipo }) : blob);
    ventana.location.replace(urlVer);
    setTimeout(() => URL.revokeObjectURL(urlVer), 5 * 60 * 1000);   // la pestaña necesita la URL viva mientras se lee
    return { nombre: archivo, filas, descargado: true, abierto: true };
  }
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement('a'), { href: url, download: archivo });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);   // revocarla al instante puede cancelar la descarga en algunos navegadores
  return { nombre: archivo, filas, descargado: true };
}

async function apiFetchForm(endpoint, formData, method) {
  const token = Auth.getToken();
  const headers = { ...(token ? { Authorization: `Bearer ${token}` } : {}) };

  let res = await fetch(`${API_BASE}${endpoint}`, { method, headers, body: formData });

  if (res.status === 401) {
    const nuevoToken = await Auth.refrescarToken();
    if (nuevoToken) {
      headers.Authorization = `Bearer ${nuevoToken}`;
      res = await fetch(`${API_BASE}${endpoint}`, { method, headers, body: formData });
    }
  }

  if (!res.ok) {
    let errorMsg = `Error ${res.status}`;
    try {
      const err = await res.json();
      errorMsg = Object.values(err).flat().join(' ') || errorMsg;
    } catch {}
    throw new Error(errorMsg);
  }
  if (res.status === 204) return null;
  return res.json();
}

/* ══════════════════════════════════════
   ESCAPE HTML — usar SIEMPRE que se interpole texto que viene de la
   API (nombres, asuntos, cuerpos, observaciones...) dentro de un
   template que termina en innerHTML. Evita XSS almacenado.
══════════════════════════════════════ */
function escHtml(t) {
  return String(t ?? '').replace(/[&<>"'`]/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '`': '&#96;' }[c]));
}

/* ══════════════════════════════════════
   UI HELPERS
══════════════════════════════════════ */

const UI = {
  // Toast de notificación flotante
  toast(mensaje, tipo = 'info', duracion = 3500) {
    const colores = {
      exito:   { bg: 'var(--verde-l)',    color: 'var(--verde-d)',    icono: '✅' },
      error:   { bg: 'var(--coral-l)',    color: 'var(--coral-d)',    icono: '❌' },
      info:    { bg: 'var(--turquesa-l)', color: 'var(--turquesa-d)', icono: 'ℹ️' },
      warn:    { bg: 'var(--amarillo-l)', color: 'var(--amarillo-txt)',           icono: '⚠️' },
    };
    const c = colores[tipo] || colores.info;

    const t = document.createElement('div');
    t.style.cssText = `
      position:fixed; bottom:24px; right:24px; z-index:9999;
      background:${c.bg}; color:${c.color};
      padding:12px 18px; border-radius:14px;
      font-family:var(--font-body); font-weight:700; font-size:.875rem;
      box-shadow:0 8px 24px rgba(0,0,0,.12);
      display:flex; align-items:center; gap:8px;
      transform:translateY(60px); opacity:0;
      transition:transform 420ms cubic-bezier(.34,1.56,.64,1), opacity 250ms ease; max-width:360px;
      border:1.5px solid ${c.color}30;
    `;
    t.innerHTML = `<span>${c.icono}</span><span>${mensaje}</span>`;
    document.body.appendChild(t);
    requestAnimationFrame(() => {
      t.style.transform = 'translateY(0)';
      t.style.opacity   = '1';
    });
    setTimeout(() => {
      t.style.transform = 'translateY(60px)';
      t.style.opacity   = '0';
      setTimeout(() => t.remove(), 300);
    }, duracion);
  },

  // Abrir / cerrar modal
  abrirModal(id) {
    document.getElementById(id)?.classList.add('abierto');
    document.body.style.overflow = 'hidden';
  },
  cerrarModal(id) {
    document.getElementById(id)?.classList.remove('abierto');
    document.body.style.overflow = '';
  },

  // Loader dentro de un contenedor
  mostrarLoader(contenedor, msg = 'Cargando...') {
    contenedor.innerHTML = `
      <div class="loader">
        <div class="spinner"></div>
        <p style="color:var(--texto-suave);font-weight:600">${msg}</p>
      </div>`;
  },

  // Estado vacío
  vacio(contenedor, msg = 'No hay datos', icono = '📭') {
    contenedor.innerHTML = `
      <div class="loader">
        <div style="font-size:3rem">${icono}</div>
        <p style="color:var(--texto-suave);font-weight:600">${msg}</p>
      </div>`;
  },

  // Llenar un <select> con opciones
  llenarSelect(selectEl, opciones, valorKey = 'id', textoKey = 'nombre', placeholder = 'Seleccionar...') {
    selectEl.innerHTML = `<option value="">${placeholder}</option>`;
    opciones.forEach(op => {
      const opt = document.createElement('option');
      opt.value       = op[valorKey];
      opt.textContent = typeof textoKey === 'function' ? textoKey(op) : op[textoKey];
      selectEl.appendChild(opt);
    });
  },

  // Iniciales de un nombre
  iniciales(nombre = '') {
    return nombre.split(' ').slice(0,2).map(p => p[0]?.toUpperCase() || '').join('');
  },

  // Fecha de HOY como "YYYY-MM-DD" en hora LOCAL (no usar `new Date().toISOString()`
  // para esto: convierte a UTC, y en Bolivia (UTC-4) eso muestra la fecha de MAÑANA
  // en cualquier momento después de las 20:00 hora local).
  fechaHoyISO(d = new Date()) {
    const y = d.getFullYear();
    const m = String(d.getMonth()+1).padStart(2,'0');
    const dia = String(d.getDate()).padStart(2,'0');
    return `${y}-${m}-${dia}`;
  },

  // Formatear fecha
  fecha(iso) {
    if (!iso) return '—';
    return new Date(iso + 'T00:00:00').toLocaleDateString('es-BO', {
      day: '2-digit', month: 'short', year: 'numeric'
    });
  },

  // Edad en meses con su equivalente en años entre paréntesis.
  //   UI.edad(14)       -> "14 meses (1 año y 2 meses)"
  //   UI.edad(14, true) -> "14m (1a 2m)"        (versión corta para chips y listas)
  //   UI.edad(8)        -> "8 meses (menos de 1 año)"
  edad(meses, corta = false) {
    const m = parseInt(meses, 10);
    if (isNaN(m) || m < 0) return '—';
    const a = Math.floor(m / 12), r = m % 12;
    if (corta) return `${m}m (${a ? a + 'a' + (r ? ' ' + r + 'm' : '') : '<1a'})`;
    const anios = a === 1 ? '1 año' : `${a} años`;
    const resto = r === 1 ? '1 mes' : `${r} meses`;
    const enAnios = a === 0 ? 'menos de 1 año' : (r ? `${anios} y ${resto}` : anios);
    return `${m} ${m === 1 ? 'mes' : 'meses'} (${enAnios})`;
  },

  // Formatear moneda boliviana
  moneda(valor) {
    if (valor == null) return '—';
    return `Bs. ${parseFloat(valor).toFixed(2)}`;
  },

  // Chip de estado para cobros
  chipEstadoCobro(estado) {
    const mapa = {
      pendiente: '<span class="chip chip-amarillo">⏳ Pendiente</span>',
      parcial:   '<span class="chip chip-violeta">🟡 Pago parcial</span>',
      pagado:    '<span class="chip chip-verde">✅ Pagado</span>',
      vencido:   '<span class="chip chip-coral">🔴 Vencido</span>',
      anulado:   '<span class="chip chip-gris">🚫 Anulado</span>',
    };
    return mapa[estado] || `<span class="chip chip-gris">${estado}</span>`;
  },

  // Chip de asistencia
  chipAsistencia(estado) {
    const mapa = {
      presente:            '<span class="chip chip-verde">✅ Presente</span>',
      ausente:             '<span class="chip chip-coral">❌ Ausente</span>',
      ausente_justificado: '<span class="chip chip-amarillo">📄 Justificado</span>',
    };
    return mapa[estado] || `<span class="chip chip-gris">${estado}</span>`;
  },
};

/* ══════════════════════════════════════
   Cerrar modales al click fuera
══════════════════════════════════════ */

document.addEventListener('click', e => {
  if (e.target.classList.contains('modal-overlay')) {
    e.target.classList.remove('abierto');
    document.body.style.overflow = '';
  }
  if (e.target.classList.contains('modal-cerrar')) {
    const overlay = e.target.closest('.modal-overlay');
    overlay?.classList.remove('abierto');
    document.body.style.overflow = '';
  }
});

/* ══════════════════════════════════════
   Sidebar mobile toggle
══════════════════════════════════════ */

document.addEventListener('DOMContentLoaded', () => {
  const toggleBtn = document.getElementById('sidebar-toggle');
  const sidebar   = document.querySelector('.sidebar');
  toggleBtn?.addEventListener('click', () => sidebar?.classList.toggle('abierto'));
});


// ══════════════════════════════════════════════════════════════════
//  AYUDA PARA LAS CIFRAS DE DINERO
//  Un solo glosario para todas las pantallas. Dos formas de usarlo:
//    · en HTML estático:     <span data-ayuda="debe_hoy">Debe hoy</span>      (agrega el ⓘ solo)
//    · en HTML generado:     `Debe hoy ${Ayuda.i('debe_hoy')}`
//  Al tocar el ⓘ se abre una explicación. Ayuda.glosario() abre la lista completa.
// ══════════════════════════════════════════════════════════════════
const GLOSARIO_DINERO = {
  // ── Dinero que entró ──────────────────────────────────────────
  cobrado_periodo:   { g: 'Dinero que entró', t: 'Cobrado en el período',
    d: 'Dinero que realmente entró a caja en las fechas elegidas: pagos y abonos recibidos, menos las devoluciones. No cuenta dos veces lo pagado con saldo a favor ni los traspasos entre cuentas.' },
  cobrado_mes:       { g: 'Dinero que entró', t: 'Cobrado este mes',
    d: 'Dinero neto que entró a caja en el mes elegido: pagos y abonos recibidos, menos las devoluciones.' },
  periodo_actual:    { g: 'Dinero que entró', t: 'Período actual',
    d: 'Mes al que corresponden las cifras de esta pantalla. Cambia con el filtro de fechas.' },
  caja_efectivo:     { g: 'Dinero que entró', t: 'Debe dejar en efectivo',
    d: 'Billetes y monedas que deben estar físicamente en la caja: efectivo recibido menos el efectivo devuelto en el período.' },
  caja_transferencia:{ g: 'Dinero que entró', t: 'Debe dejar en transferencia',
    d: 'Dinero recibido por transferencia bancaria. No está en la caja: se comprueba en el extracto del banco.' },
  caja_qr:           { g: 'Dinero que entró', t: 'Debe dejar en QR',
    d: 'Dinero recibido por pago con QR. No está en la caja: se comprueba en la cuenta o aplicación del banco.' },
  caja_total:        { g: 'Dinero que entró', t: 'Total del período',
    d: 'Suma de efectivo, transferencia y QR, ya restadas las devoluciones. Es igual a "Cobrado en el período".' },
  mov_dia:           { g: 'Dinero que entró', t: 'Movimiento día por día',
    d: 'Dinero neto (recibido menos devuelto) de cada día, separado por forma de pago.' },
  por_persona:       { g: 'Dinero que entró', t: 'Por persona que registró',
    d: 'Cuánto dinero registró cada persona del personal, para saber quién debe entregar cuánto al cerrar la caja.' },
  pagos_recibidos:   { g: 'Dinero que entró', t: 'Pagos recibidos',
    d: 'Pagos y abonos que entraron en el período. Un abono es dinero que la familia deja por adelantado (modalidad por día).' },
  devoluciones:      { g: 'Dinero que entró', t: 'Devoluciones',
    d: 'Dinero que se devolvió a las familias y salió de caja en el período.' },
  neto:              { g: 'Dinero que entró', t: 'Neto',
    d: 'Pagos recibidos menos devoluciones: lo que de verdad quedó en caja.' },
  mov_ingresos:      { g: 'Dinero que entró', t: 'Ingresos (pagos)',
    d: 'Suma de los pagos y abonos recibidos en el rango filtrado.' },
  mov_neto:          { g: 'Dinero que entró', t: 'Neto en caja',
    d: 'Ingresos menos devoluciones en el rango filtrado.' },

  // ── Lo que se debe ────────────────────────────────────────────
  debe_hoy:          { g: 'Lo que se debe', t: 'Debe hoy',
    d: 'Lo que las familias YA deberían haber pagado. El jardín cobra por adelantado: cuenta el ciclo o los días que ya empezaron y no están pagados, más lo que quedó debiendo de una inscripción anterior. Es la cifra para salir a cobrar.' },
  por_adelantado:    { g: 'Lo que se debe', t: 'Emitido por adelantado',
    d: 'Mensualidades que el sistema ya dejó creadas para meses que todavía no empiezan. Existen como cobro, pero NO son deuda hasta que empiece el ciclo.' },
  por_cobrar_total:  { g: 'Lo que se debe', t: 'Por cobrar en total',
    d: 'Todo cobro abierto con saldo: lo que ya se debe más lo emitido por adelantado. Siempre es mayor que la deuda real, por eso no sirve para medir morosidad.' },
  ya_se_debe:        { g: 'Lo que se debe', t: 'Ya se debe',
    d: 'Parte de "por cobrar" cuyo ciclo ya empezó y sigue sin pagar.' },
  vencido:           { g: 'Lo que se debe', t: 'Vencido',
    d: 'Cobros cuya fecha de vencimiento ya pasó. En una mensualidad el vencimiento es el FIN del ciclo, por eso un niño puede deber el mes que va corriendo sin figurar como vencido.' },
  cartera_hoy:       { g: 'Lo que se debe', t: 'Cartera hoy',
    d: 'Foto de hoy de todo lo que está sin cobrar, de todos los meses. No depende del período elegido.' },

  // ── Cobros emitidos ───────────────────────────────────────────
  emitido:           { g: 'Cobros emitidos', t: 'Emitido',
    d: 'Total de cobros creados con fecha de emisión dentro del período (sin los anulados), estén pagados o no.' },
  cobrado:           { g: 'Cobros emitidos', t: 'Cobrado (de lo emitido)',
    d: 'Lo ya pagado de los cobros emitidos en el período, neto de devoluciones. Puede diferir del dinero que entró en esas fechas, porque aquí solo se miran los cobros emitidos en el período.' },
  falta_cobrar:      { g: 'Cobros emitidos', t: 'Falta cobrar',
    d: 'Lo que aún falta pagar de los cobros emitidos en el período. Puede incluir mensualidades por adelantado, que todavía no se deben.' },
  pct_cobrado:       { g: 'Cobros emitidos', t: '% cobrado',
    d: 'Qué parte de lo emitido ya se pagó (cobrado ÷ emitido).' },
  condonado:         { g: 'Cobros emitidos', t: 'Condonado',
    d: 'Monto que se perdonó a las familias: ya no se les va a cobrar.' },
  monto_base:        { g: 'Cobros emitidos', t: 'Monto base',
    d: 'Precio del plan antes de descuentos o becas.' },
  monto_final:       { g: 'Cobros emitidos', t: 'Monto final',
    d: 'Lo que realmente debe pagar la familia, después de aplicar descuento o beca.' },
  monto_cobro:       { g: 'Cobros emitidos', t: 'Monto',
    d: 'Monto final del cobro (con descuento o beca ya aplicado). No descuenta lo que ya se pagó.' },
  estado_cobro:      { g: 'Cobros emitidos', t: 'Estado del cobro',
    d: 'Pendiente: aún sin pagos. Parcial: se pagó una parte. Pagado: completo. Vencido: pasó su fecha de vencimiento sin pagarse completo. Anulado: se canceló y no suma dinero.' },
  metodo_pago:       { g: 'Cobros emitidos', t: 'Método de pago',
    d: 'Cómo pagó la familia: efectivo (está en la caja), transferencia o QR (se comprueban en el banco).' },
  vencimiento:       { g: 'Cobros emitidos', t: 'Vencimiento',
    d: 'Fecha límite del cobro. En una mensualidad es el fin del ciclo, aunque el pago se espera por adelantado, al empezar.' },

  // ── Planes y estado de pago ───────────────────────────────────
  costo_mensual:     { g: 'Planes y pagos', t: 'Costo mensual',
    d: 'Precio base de una mensualidad (un ciclo de un mes). Cada inscripción puede tener descuento o beca sobre este precio.' },
  costo_diario:      { g: 'Planes y pagos', t: 'Costo diario',
    d: 'Precio de cada día que asiste el niño en la modalidad "por día".' },
  estado_pago:       { g: 'Planes y pagos', t: 'Estado de pago',
    d: 'Al día: no debe nada de lo que ya empezó. Debe: tiene un ciclo o días ya iniciados sin pagar (incluye deuda de una inscripción anterior). Por iniciar: la mensualidad ya está creada pero empieza más adelante; todavía no se debe. Saldo / días a favor: pagó de más o dejó días pagados por adelantado, y se descuenta de lo próximo.' },
  saldo_a_favor:     { g: 'Planes y pagos', t: 'Saldo a favor',
    d: 'Dinero que la familia ya entregó y todavía no se usó. Se descuenta de la próxima mensualidad o se puede devolver.' },
  deuda_anterior:    { g: 'Planes y pagos', t: 'De inscripción anterior',
    d: 'Lo que quedó debiendo en una inscripción anterior (dada de baja). Hay que pagarlo; el saldo a favor de otra inscripción no lo compensa.' },
  pago_x_de_y:       { g: 'Planes y pagos', t: 'Pagó X de Y',
    d: 'Y es el monto acordado de la mensualidad en curso y X lo pagado hasta hoy.' },
  falta_pagar_portal:{ g: 'Planes y pagos', t: 'Falta pagar',
    d: 'Lo que todavía falta de ese cobro, ya descontado lo que se pagó.' },
};

const Ayuda = {
  _esc: s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),

  /** Botón ⓘ para usar dentro de HTML generado. */
  i(clave) {
    const g = GLOSARIO_DINERO[clave];
    if (!g) return '';
    return `<button type="button" class="ayuda-btn" data-ayuda-clave="${clave}" aria-label="¿Qué significa «${Ayuda._esc(g.t)}»?">ⓘ</button>`;
  },

  /** Agrega el ⓘ a todo elemento con data-ayuda="clave" que aún no lo tenga. */
  decorar(raiz = document) {
    raiz.querySelectorAll?.('[data-ayuda]:not([data-ayuda-ok])').forEach(el => {
      el.setAttribute('data-ayuda-ok', '1');
      el.insertAdjacentHTML('beforeend', ' ' + Ayuda.i(el.getAttribute('data-ayuda')));
    });
  },

  _pop: null,
  cerrar() { Ayuda._pop?.remove(); Ayuda._pop = null; },
  abrir(btn) {
    const g = GLOSARIO_DINERO[btn.dataset.ayudaClave];
    if (!g) return;
    const ya = Ayuda._pop && Ayuda._pop._btn === btn;
    Ayuda.cerrar();
    if (ya) return;                                    // segundo toque: cierra
    const p = document.createElement('div');
    p.className = 'ayuda-pop'; p.setAttribute('role', 'tooltip');
    p.innerHTML = `<b>${Ayuda._esc(g.t)}</b><p>${Ayuda._esc(g.d)}</p>`;
    p._btn = btn;
    document.body.appendChild(p);
    const r = btn.getBoundingClientRect(), w = p.offsetWidth, h = p.offsetHeight;
    let left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8);
    let top = r.bottom + 8;
    if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
    p.style.left = left + 'px'; p.style.top = top + 'px';
    Ayuda._pop = p;
  },

  /** Ventana con TODAS las definiciones (o solo las de los grupos indicados). */
  glosario(grupos) {
    const por = {};
    Object.values(GLOSARIO_DINERO).forEach(g => { if (!grupos || grupos.includes(g.g)) (por[g.g] = por[g.g] || []).push(g); });
    document.getElementById('modal-glosario-dinero')?.remove();
    const m = document.createElement('div');
    m.className = 'modal-overlay'; m.id = 'modal-glosario-dinero';
    m.innerHTML = `<div class="modal" style="max-width:680px">
      <div class="modal-header"><h3 class="modal-titulo">ℹ️ ¿Qué significa cada cifra de dinero?</h3>
        <button class="modal-cerrar" aria-label="Cerrar">✕</button></div>
      <div class="glosario-cuerpo">${Object.entries(por).map(([grupo, lista]) => `
        <h4>${Ayuda._esc(grupo)}</h4>
        <dl>${lista.map(g => `<dt>${Ayuda._esc(g.t)}</dt><dd>${Ayuda._esc(g.d)}</dd>`).join('')}</dl>`).join('')}</div></div>`;
    document.body.appendChild(m);
    const cerrar = () => { m.classList.remove('abierto'); document.body.style.overflow = ''; setTimeout(() => m.remove(), 250); };
    m.querySelector('.modal-cerrar').onclick = cerrar;
    m.addEventListener('click', e => { if (e.target === m) cerrar(); });
    requestAnimationFrame(() => { m.classList.add('abierto'); document.body.style.overflow = 'hidden'; });
  },
};

document.addEventListener('click', e => {
  const btn = e.target.closest?.('.ayuda-btn');
  if (btn) { e.preventDefault(); e.stopPropagation(); Ayuda.abrir(btn); return; }
  if (Ayuda._pop && !e.target.closest('.ayuda-pop')) Ayuda.cerrar();
}, true);
document.addEventListener('keydown', e => { if (e.key === 'Escape') Ayuda.cerrar(); });
window.addEventListener('scroll', () => Ayuda.cerrar(), true);
window.addEventListener('resize', () => Ayuda.cerrar());
document.addEventListener('DOMContentLoaded', () => {
  Ayuda.decorar();
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => n.nodeType === 1 && Ayuda.decorar(n))))
    .observe(document.body, { childList: true, subtree: true });
});
