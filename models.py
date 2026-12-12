from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import datetime
import pytz

db = SQLAlchemy()

def obtener_hora_bogota():
    """Inyecta el uso de red horario en Colombia a nivel de sistema operativo."""
    return datetime.now(pytz.timezone('America/Bogota')).replace(tzinfo=None)

def resolver_precio_maneo(valor, costo_respaldo=0):
    """Retorna el precio de maneo si es mayor a 0; de lo contrario retorna costo_respaldo."""
    if valor is not None and str(valor).strip() != '':
        try:
            num = float(str(valor).replace('$', '').replace(',', '').strip())
            if num > 0:
                return num
        except (ValueError, TypeError):
            pass
    try:
        return float(costo_respaldo or 0)
    except (ValueError, TypeError):
        return 0.0

import json as _json
from decimal import Decimal as _Decimal, ROUND_HALF_UP as _ROUND_HALF_UP


def normalizar_distribucion_socio(destino='LOCAL', pct_local=100):
    """Normaliza el destino de la ganancia ('LOCAL', 'SANTIAGO', 'DIVIDIDA') y los porcentajes."""
    dest = (destino or 'LOCAL').strip().upper()
    if dest not in ('LOCAL', 'SANTIAGO', 'DIVIDIDA'):
        dest = 'LOCAL'
    if dest == 'LOCAL':
        return 'LOCAL', _Decimal('100.00'), _Decimal('0.00')
    if dest == 'SANTIAGO':
        return 'SANTIAGO', _Decimal('0.00'), _Decimal('100.00')
    # DIVIDIDA
    try:
        p_loc = _Decimal(str(pct_local if pct_local is not None and str(pct_local).strip() != '' else '50'))
    except Exception:
        p_loc = _Decimal('50.00')
    if p_loc < _Decimal('0') or p_loc > _Decimal('100'):
        p_loc = _Decimal('50.00')
    p_loc = p_loc.quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)
    p_san = (_Decimal('100.00') - p_loc).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)
    if p_loc == _Decimal('100.00'):
        return 'LOCAL', _Decimal('100.00'), _Decimal('0.00')
    if p_san == _Decimal('100.00'):
        return 'SANTIAGO', _Decimal('0.00'), _Decimal('100.00')
    return 'DIVIDIDA', p_loc, p_san


def calcular_distribucion_socio(monto_total, costo_total=0, destino='LOCAL', pct_local=100):
    """Calcula el reparto exacto de monto cobrado y ganancia neta entre Local y Santiago."""
    dest, p_loc, p_san = normalizar_distribucion_socio(destino, pct_local)
    m_tot = _Decimal(str(monto_total or 0)).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)
    c_tot = _Decimal(str(costo_total or 0)).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)
    g_tot = (m_tot - c_tot).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)

    factor_loc = p_loc / _Decimal('100')
    m_loc = (m_tot * factor_loc).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)
    m_san = (m_tot - m_loc).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)

    g_loc = (g_tot * factor_loc).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)
    g_san = (g_tot - g_loc).quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)

    return {
        'destino': dest,
        'porcentaje_local': p_loc,
        'porcentaje_santiago': p_san,
        'monto_total': m_tot,
        'costo_total': c_tot,
        'ganancia_total': g_tot,
        'monto_local': m_loc,
        'monto_santiago': m_san,
        'ganancia_local': g_loc,
        'ganancia_santiago': g_san,
    }


def calcular_costo_sale(sale):
    """Calcula el costo directo total de los detalles de una venta."""
    costo = _Decimal('0.00')
    for d in getattr(sale, 'detalles', []) or []:
        cant = _Decimal(str(d.cantidad_vendida or 1))
        if d.nombre_manual:
            c_u = _Decimal(str(d.precio_costo_manual or 0))
        elif d.variant_id:
            var = d.variante
            prod = d.producto or (var.producto if var else None)
            c_u = _Decimal(str((var.precio_costo if (var and var.precio_costo is not None) else (prod.precio_costo if prod else 0)) or 0))
        elif d.product_id:
            prod = d.producto
            c_u = _Decimal(str(prod.precio_costo if prod else 0))
        else:
            c_u = _Decimal('0.00')
        costo += (c_u * cant)
    return costo.quantize(_Decimal('0.01'), rounding=_ROUND_HALF_UP)

PERMISOS_CATALOGO = [
    {'key': 'caja', 'label': 'Caja Registradora y Ventas del Día', 'grupo': 'Ventas y Clientes', 'icon': 'fa-cash-register'},
    {'key': 'clientes', 'label': 'Clientes y Cuentas por Cobrar', 'grupo': 'Ventas y Clientes', 'icon': 'fa-users'},
    {'key': 'inv_ver', 'label': 'Ver y Buscar Inventarios', 'grupo': 'Inventarios', 'icon': 'fa-eye'},
    {'key': 'inv_ingresar', 'label': 'Ingresar Inventario (Manual / Excel)', 'grupo': 'Inventarios', 'icon': 'fa-file-import'},
    {'key': 'inv_editar', 'label': 'Editar / Eliminar Inventario', 'grupo': 'Inventarios', 'icon': 'fa-pen-to-square'},
    {'key': 'garantias', 'label': 'Garantías', 'grupo': 'Operación', 'icon': 'fa-shield-halved'},
    {'key': 'cambios', 'label': 'Módulo de Cambios', 'grupo': 'Operación', 'icon': 'fa-right-left'},
    {'key': 'soporte', 'label': 'Soporte Técnico', 'grupo': 'Operación', 'icon': 'fa-screwdriver-wrench'},
    {'key': 'maneos', 'label': 'Maneos (Préstamos)', 'grupo': 'Operación', 'icon': 'fa-handshake'},
    {'key': 'entregas_pendientes', 'label': 'Salidas Por Definir (Conocidos)', 'grupo': 'Operación', 'icon': 'fa-hourglass-half'},
    {'key': 'traslados', 'label': 'Traslados entre Sedes', 'grupo': 'Operación', 'icon': 'fa-truck-ramp-box'},
    {'key': 'retomas', 'label': 'Registro de Retomas', 'grupo': 'Operación', 'icon': 'fa-recycle'},
    {'key': 'gastos', 'label': 'Gastos Operativos', 'grupo': 'Finanzas y Control', 'icon': 'fa-money-bill-transfer'},
    {'key': 'vales', 'label': 'Solicitud de Vales', 'grupo': 'Finanzas y Control', 'icon': 'fa-receipt'},
    {'key': 'arqueo', 'label': 'Arqueo de Caja y Sobrantes', 'grupo': 'Finanzas y Control', 'icon': 'fa-calculator'},
    {'key': 'reportes_ventas', 'label': 'Historial de Ventas y Reportes Arqueo', 'grupo': 'Finanzas y Control', 'icon': 'fa-clock-rotate-left'},
]

PERMISOS_POR_ROL = {
    'admin': [p['key'] for p in PERMISOS_CATALOGO] + ['bodega_acceso'],
    'vendedor': [
        'caja', 'clientes', 'inv_ver', 'inv_ingresar',
        'garantias', 'cambios', 'soporte', 'maneos', 'entregas_pendientes',
        'traslados', 'gastos', 'vales', 'arqueo'
    ],
    'bodega': ['inv_ver', 'inv_ingresar', 'inv_editar', 'bodega_acceso'],
    'vendedor_bodega': ['bodega_acceso'],
}


class User(UserMixin, db.Model):
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    telefono = db.Column(db.String(20)) # Nuevo Campo de Contacto (Nullable por Defecto)
    password_hash = db.Column(db.String(256), nullable=False)
    rol = db.Column(db.String(50), nullable=False, default='vendedor')
    sucursal = db.Column(db.String(100), nullable=False, default='LOCAL 136')
    permisos_json = db.Column(db.Text, nullable=True)

    ventas = db.relationship('Sale', backref='vendedor', lazy=True)
    ajustes_stock = db.relationship('StockAdjustment', backref='admin', lazy=True)
    arqueos = db.relationship('ArqueoCaja', backref='cajero', lazy=True)

    def obtener_permisos(self):
        all_keys = [p['key'] for p in PERMISOS_CATALOGO]
        if self.rol == 'admin':
            return {k: True for k in all_keys}
        defaults = set(PERMISOS_POR_ROL.get(self.rol, []))
        result = {k: (k in defaults) for k in all_keys}
        if self.permisos_json:
            try:
                custom = _json.loads(self.permisos_json)
                if isinstance(custom, dict):
                    for k in all_keys:
                        if k in custom:
                            result[k] = bool(custom[k])
            except Exception:
                pass
        return result

    def tiene_permiso(self, permiso_key):
        if self.rol == 'admin':
            return True
        return bool(self.obtener_permisos().get(permiso_key, False))

    def __init__(self, nombre=None, email=None, telefono=None, password_hash=None, rol=None, **kwargs):
        if nombre is not None: kwargs['nombre'] = nombre
        if email is not None: kwargs['email'] = email
        if telefono is not None: kwargs['telefono'] = telefono
        if password_hash is not None: kwargs['password_hash'] = password_hash
        if rol is not None: kwargs['rol'] = rol
        if 'sucursal' in kwargs: pass
        super(User, self).__init__(**kwargs)

SEDE_GLOBAL = 'GLOBAL'
SEDE_BODEGA = 'BODEGA PRINCIPAL'
SEDES_BASE = ['LOCAL 136', 'LOCAL 197']


class Sede(db.Model):
    __tablename__ = 'sedes'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), unique=True, nullable=False)
    direccion = db.Column(db.String(200), nullable=True)
    telefono = db.Column(db.String(50), nullable=True)
    es_bodega = db.Column(db.Boolean, default=False)
    activo = db.Column(db.Boolean, default=True)
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    def __init__(self, **kwargs):
        super(Sede, self).__init__(**kwargs)


def obtener_sedes_sistema():
    sedes = []
    try:
        total_tabla = Sede.query.count()
        if total_tabla > 0:
            rows_sede = Sede.query.filter_by(activo=True).order_by(Sede.nombre.asc()).all()
            sedes = [s.nombre for s in rows_sede if s.nombre]
            return sedes
    except Exception:
        pass
    return list(SEDES_BASE)


def obtener_sede_principal():
    sedes = obtener_sedes_sistema()
    if sedes:
        return sedes[0]
    return 'LOCAL 136'


def obtener_sede_activa(usuario=None):
    from flask import session, has_request_context
    from flask_login import current_user as fl_current_user

    usr = usuario if usuario is not None else fl_current_user
    sedes = obtener_sedes_sistema()

    if not usr or not getattr(usr, 'is_authenticated', False):
        return SEDE_GLOBAL

    if getattr(usr, 'rol', None) == 'admin':
        if has_request_context():
            sel = (session.get('admin_sede_activa') or '').strip()
            if not sel or sel == SEDE_GLOBAL:
                return SEDE_GLOBAL
            if sel in sedes:
                return sel
            session['admin_sede_activa'] = SEDE_GLOBAL
        return SEDE_GLOBAL

    suc = (getattr(usr, 'sucursal', None) or '').strip()
    if suc:
        return suc
    return obtener_sede_principal()


def obtener_sede_operativa(usuario=None):
    from flask_login import current_user as fl_current_user
    usr = usuario if usuario is not None else fl_current_user
    activa = obtener_sede_activa(usr)
    if activa != SEDE_GLOBAL:
        return activa
    sedes = obtener_sedes_sistema()
    suc = (getattr(usr, 'sucursal', None) or '').strip() if usr and getattr(usr, 'is_authenticated', False) else ''
    if suc and suc in sedes:
        return suc
    return obtener_sede_principal()


def resolver_sede_desde_valor(valor, sedes_activas=None):
    import re
    if valor is None:
        return None
    raw = str(valor).strip()
    if not raw or raw.upper() in ('NAN', 'NONE', 'NULL'):
        return None
    # Quitar decimal .0 generado por pandas/Excel en celdas numéricas (ej. "1108.0" -> "1108")
    raw = re.sub(r'\.0+$', '', raw).strip()
    c_up = raw.upper()
    if not c_up:
        return None

    sedes = sedes_activas if sedes_activas is not None else obtener_sedes_sistema()

    # 1. Coincidencia exacta (case-insensitive)
    for s in sedes:
        if s.upper() == c_up:
            return s

    # 2. Coincidencia compacta sin espacios ni guiones (ej. "LOCAL1108" -> "LOCAL 1108")
    c_compact = re.sub(r'[\s\-_]+', '', c_up)
    for s in sedes:
        if re.sub(r'[\s\-_]+', '', s.upper()) == c_compact:
            return s

    # 3. Coincidencia por número exacto del local (ej. "1108", "136", "197", "L-1109")
    nums_val = re.findall(r'\d+', c_up)
    if nums_val:
        coincidencias = []
        for s in sedes:
            nums_sede = re.findall(r'\d+', s.upper())
            if nums_sede and set(nums_val).issubset(set(nums_sede)):
                coincidencias.append(s)
        if len(coincidencias) == 1:
            return coincidencias[0]
        if len(coincidencias) > 1:
            for s in coincidencias:
                if re.findall(r'\d+', s.upper()) == nums_val:
                    return s
            return coincidencias[0]

    # 4. Coincidencia por palabra clave cuando la sucursal no tiene números (ej. "CENTRO" -> "SEDE CENTRO")
    condiciones_excluidas = {'NUEVO', 'SEMI NUEVO', 'SEMINUEVO', 'USADO', 'EXHIBICION', 'EXHIBICIÓN', 'TIENDA', 'LOCAL', 'SEDE', 'SUCURSAL'}
    if c_up not in condiciones_excluidas:
        coincidencias_txt = [
            s for s in sedes
            if re.search(rf'(?<!\w){re.escape(c_up)}(?!\w)', s.upper())
        ]
        if len(coincidencias_txt) == 1:
            return coincidencias_txt[0]

    return None


class Product(db.Model):
    __tablename__ = 'products'
    
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    sku = db.Column(db.String(50), unique=True, nullable=False, index=True)
    tipo_inventario = db.Column(db.String(50), nullable=False, server_default='tienda') # 'tienda', 'bodega', 'celulares', 'tecnologia'
    sede = db.Column(db.String(100), nullable=False, server_default='BODEGA PRINCIPAL', default='BODEGA PRINCIPAL', index=True)
    cantidad_stock = db.Column(db.Integer, nullable=False, default=0)
    precio_costo = db.Column(db.Numeric(10, 2), nullable=False, default=0.00) # El Costo de Bodega
    precio_minimo = db.Column(db.Numeric(10, 2), nullable=False)
    precio_maneo = db.Column(db.Numeric(10, 2), nullable=False, default=0.00, server_default='0.00')
    precio_sugerido = db.Column(db.Numeric(10, 2), nullable=False)
    imagen = db.Column(db.String(255), nullable=True) # Nombre de la foto subida
    observacion = db.Column(db.Text, nullable=True) # Nota descriptiva
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)
    
    # Campos específicos para módulo de celulares (tipo_inventario='celulares')
    imei = db.Column(db.String(50), unique=True, nullable=True, index=True)
    imei2 = db.Column(db.String(50), nullable=True)
    marca = db.Column(db.String(100), nullable=True)
    modelo_celular = db.Column(db.String(100), nullable=True)
    estado_celular = db.Column(db.String(50), nullable=True, default='Nuevo') # Nuevo, Usado
    color = db.Column(db.String(50), nullable=True)
    bateria = db.Column(db.String(20), nullable=True) # % o descripción
    memoria = db.Column(db.String(50), nullable=True) # Capacidad (Ej: 128GB)
    proveedor = db.Column(db.String(150), nullable=True)
    inventario = db.Column(db.String(100), nullable=True)
    
    detalles_venta = db.relationship('SaleDetail', backref='producto', lazy=True)
    ajustes_stock = db.relationship('StockAdjustment', backref='producto_rel', lazy=True, cascade="all, delete-orphan")
    variantes = db.relationship('ProductVariant', backref='producto', lazy=True, cascade="all, delete-orphan")

    def __init__(self, **kwargs):
        super(Product, self).__init__(**kwargs)

    @property
    def total_stock(self):
        if self.variantes:
            return sum(v.cantidad_stock for v in self.variantes)
        return self.cantidad_stock

    @property
    def rango_precios(self):
        if not self.variantes:
            return None
        precios = [v.precio_sugerido for v in self.variantes if v.precio_sugerido is not None]
        if not precios:
            return None
        min_p = min(precios)
        max_p = max(precios)
        if min_p == max_p:
            return min_p
        return (min_p, max_p)

    @property
    def rango_costos(self):
        if not self.variantes:
            return None
        precios = [v.precio_costo for v in self.variantes if v.precio_costo is not None]
        if not precios:
            return None
        min_p = min(precios)
        max_p = max(precios)
        if min_p == max_p:
            return min_p
        return (min_p, max_p)

    @property
    def rango_minimos(self):
        if not self.variantes:
            return None
        precios = [v.precio_minimo for v in self.variantes if v.precio_minimo is not None]
        if not precios:
            return None
        min_p = min(precios)
        max_p = max(precios)
        if min_p == max_p:
            return min_p
        return (min_p, max_p)

    @property
    def rango_maneos(self):
        if not self.variantes:
            return None
        precios = [
            v.precio_maneo if (v.precio_maneo is not None and float(v.precio_maneo) > 0)
            else (self.precio_maneo if (self.precio_maneo is not None and float(self.precio_maneo) > 0) else (v.precio_costo or self.precio_costo))
            for v in self.variantes
        ]
        precios = [p for p in precios if p is not None]
        if not precios:
            return None
        min_p = min(precios)
        max_p = max(precios)
        if min_p == max_p:
            return min_p
        return (min_p, max_p)

    def obtener_precio_maneo(self, variant=None):
        """Retorna el precio de maneo vigente de la variante o producto; si falta o es <= 0, usa el costo."""
        if variant is not None and variant.precio_maneo is not None and float(variant.precio_maneo) > 0:
            return variant.precio_maneo
        if self.precio_maneo is not None and float(self.precio_maneo) > 0:
            return self.precio_maneo
        if variant is not None and variant.precio_costo is not None and float(variant.precio_costo) > 0:
            return variant.precio_costo
        return self.precio_costo or 0

    @property
    def maneo_activo(self):
        if not self.maneos:
            return None
        for m in self.maneos:
            if m.estado == 'PENDIENTE':
                return m
        return None

    @property
    def soporte_activo(self):
        if not self.soportes:
            return None
        for s in self.soportes:
            if s.estado in ('EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE'):
                return s
        return None

class ProductVariant(db.Model):
    __tablename__ = 'product_variants'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    nombre_variante = db.Column(db.String(100), nullable=False)
    cantidad_stock = db.Column(db.Integer, nullable=False, default=0)
    
    # Nuevos precios específicos para variantes
    precio_costo = db.Column(db.Numeric(10, 2), nullable=True) 
    precio_minimo = db.Column(db.Numeric(10, 2), nullable=True)
    precio_maneo = db.Column(db.Numeric(10, 2), nullable=True)
    precio_sugerido = db.Column(db.Numeric(10, 2), nullable=True)

    def __init__(self, **kwargs):
        super(ProductVariant, self).__init__(**kwargs)

METODOS_PAGO_LABELS = {
    'efectivo': 'Efectivo',
    'qr': 'QR',
    'datafono': 'Datáfono',
    'cash24_7': 'Cash24/7',
    'retoma': 'Retoma',
    'mixto': 'Pago Mixto',
}

def format_metodo_pago(valor):
    if not valor:
        return 'Efectivo'
    key = str(valor).strip().lower()
    if key in METODOS_PAGO_LABELS:
        return METODOS_PAGO_LABELS[key]
    return key.replace('_', ' ').title()


class Sale(db.Model):
    __tablename__ = 'sales'
    
    id = db.Column(db.Integer, primary_key=True)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha_venta = db.Column(db.DateTime, default=obtener_hora_bogota)
    monto_total = db.Column(db.Numeric(10, 2), nullable=False, default=0.0)
    recargo_cash24_7 = db.Column(db.Numeric(10, 2), nullable=False, default=0.0, server_default='0.00')
    metodo_pago = db.Column(db.String(50), nullable=False, default='efectivo')
    tipo_venta = db.Column(db.String(50), nullable=False, server_default='general') # 'general' o 'celulares'
    sucursal = db.Column(db.String(100), nullable=False, default='LOCAL 136')
    destino_ganancia = db.Column(db.String(20), nullable=False, default='LOCAL', server_default='LOCAL')
    porcentaje_local = db.Column(db.Numeric(5, 2), nullable=False, default=100.0, server_default='100.00')
    porcentaje_santiago = db.Column(db.Numeric(5, 2), nullable=False, default=0.0, server_default='0.00')
    monto_local = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    monto_santiago = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    ganancia_local = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    ganancia_santiago = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    
    detalles = db.relationship('SaleDetail', backref='venta', lazy=True, cascade="all, delete-orphan")
    pagos = db.relationship('SalePayment', backref='venta', lazy=True, cascade="all, delete-orphan")
    cliente = db.relationship('SaleClient', backref='venta', lazy=True, cascade="all, delete-orphan", uselist=False)
    asesor_id = db.Column(db.Integer, db.ForeignKey('asesores.id'), nullable=True)
    asesor = db.relationship('Asesor', backref=db.backref('ventas', lazy=True))
    provider_id = db.Column(db.Integer, db.ForeignKey('providers.id'), nullable=True)
    provider = db.relationship('Provider', backref=db.backref('ventas', lazy=True))

    def __init__(self, **kwargs):
        super(Sale, self).__init__(**kwargs)

    @property
    def metodo_pago_display(self):
        """Retorna un resumen legible del método de pago.
        Si es pago único, retorna el nombre del método.
        Si es mixto, retorna 'Pago Mixto' con desglose."""
        if not self.pagos:
            # Retrocompatibilidad con ventas antiguas que solo tienen metodo_pago
            return format_metodo_pago(self.metodo_pago)
        if len(self.pagos) == 1:
            return format_metodo_pago(self.pagos[0].metodo_pago)
        return 'Pago Mixto'

    def aplicar_distribucion_socio(self, destino='LOCAL', pct_local=100):
        costo = calcular_costo_sale(self)
        dist = calcular_distribucion_socio(self.monto_total or 0, costo, destino, pct_local)
        self.destino_ganancia = dist['destino']
        self.porcentaje_local = dist['porcentaje_local']
        self.porcentaje_santiago = dist['porcentaje_santiago']
        self.monto_local = dist['monto_local']
        self.monto_santiago = dist['monto_santiago']
        self.ganancia_local = dist['ganancia_local']
        self.ganancia_santiago = dist['ganancia_santiago']
        return dist

    def resumen_socio(self):
        dest = (self.destino_ganancia or 'LOCAL').upper()
        m_tot = _Decimal(str(self.monto_total or 0))
        m_loc = _Decimal(str(self.monto_local or 0))
        m_san = _Decimal(str(self.monto_santiago or 0))
        if m_tot > 0 and m_loc == 0 and m_san == 0:
            costo = calcular_costo_sale(self)
            return calcular_distribucion_socio(m_tot, costo, dest, self.porcentaje_local)
        costo = calcular_costo_sale(self)
        return {
            'destino': dest,
            'porcentaje_local': _Decimal(str(self.porcentaje_local if self.porcentaje_local is not None else 100)),
            'porcentaje_santiago': _Decimal(str(self.porcentaje_santiago if self.porcentaje_santiago is not None else 0)),
            'monto_total': m_tot,
            'costo_total': costo,
            'ganancia_total': (m_tot - costo),
            'monto_local': m_loc,
            'monto_santiago': m_san,
            'ganancia_local': _Decimal(str(self.ganancia_local or 0)),
            'ganancia_santiago': _Decimal(str(self.ganancia_santiago or 0)),
        }

class SalePayment(db.Model):
    """Modelo para soportar pagos mixtos/parciales por venta.
    Permite registrar múltiples métodos de pago en una sola venta.
    Ej: $50.000 en efectivo + $30.000 por Nequi = $80.000 total."""
    __tablename__ = 'sale_payments'

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=True)
    metodo_pago = db.Column(db.String(50), nullable=False)  # efectivo, nequi, bancolombia, daviplata
    monto = db.Column(db.Numeric(10, 2), nullable=False)

    def __init__(self, **kwargs):
        super(SalePayment, self).__init__(**kwargs)

class SaleClient(db.Model):
    """Modelo para almacenar los datos del cliente, especialmente requerido en ventas de celulares."""
    __tablename__ = 'sale_clients'
    
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=False, unique=True)
    nombre = db.Column(db.String(150), nullable=False)
    documento = db.Column(db.String(50), nullable=False, index=True)
    telefono = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(120), nullable=True)
    direccion = db.Column(db.String(200), nullable=True)
    
    # Relación configurada desde Sale

    def __init__(self, **kwargs):
        super(SaleClient, self).__init__(**kwargs)

class SaleDetail(db.Model):
    __tablename__ = 'sale_details'
    
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id'), nullable=True)
    cantidad_vendida = db.Column(db.Integer, nullable=False)
    precio_venta_final = db.Column(db.Numeric(10, 2), nullable=False)
    # Campos para productos manuales (prestados de otros locales)
    nombre_manual = db.Column(db.String(200), nullable=True)
    precio_costo_manual = db.Column(db.Numeric(10, 2), nullable=True)
    ok_contabilidad = db.Column(db.Boolean, default=False, nullable=False)
    ok_inventario = db.Column(db.Boolean, default=False, nullable=False)

    variante = db.relationship('ProductVariant', backref='ventas_rel', lazy=True)

    def __init__(self, **kwargs):
        super(SaleDetail, self).__init__(**kwargs)

class StockAdjustment(db.Model):
    __tablename__ = 'stock_adjustments'
    
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    admin_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    tipo_movimiento = db.Column(db.String(100), nullable=True) # Ej: Creación Inicial, Ajuste Manual
    stock_anterior = db.Column(db.Integer, nullable=False)
    stock_nuevo = db.Column(db.Integer, nullable=False)
    fecha_ajuste = db.Column(db.DateTime, default=obtener_hora_bogota)

    def __init__(self, **kwargs):
        super(StockAdjustment, self).__init__(**kwargs)

class Retoma(db.Model):
    __tablename__ = 'retomas'
    
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=True)
    modelo = db.Column(db.String(150), nullable=False)
    marca = db.Column(db.String(100), nullable=True)
    proveedor = db.Column(db.String(150), nullable=True, default='Cliente')
    valor_retoma = db.Column(db.Numeric(10, 2), nullable=False)
    arreglos = db.Column(db.Numeric(10, 2), nullable=True, default=0.0)
    imei1 = db.Column(db.String(50), nullable=False, index=True)
    imei2 = db.Column(db.String(50), nullable=True)
    color = db.Column(db.String(50), nullable=True)
    bateria = db.Column(db.String(50), nullable=True)
    memoria = db.Column(db.String(50), nullable=True)
    observaciones = db.Column(db.Text, nullable=True)
    estado = db.Column(db.String(50), nullable=False, default='en_evaluacion') # en_evaluacion, aprobado
    ok_contabilidad = db.Column(db.Boolean, default=False, nullable=False)
    ok_venta = db.Column(db.Boolean, default=False, nullable=False)
    producto_generado_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    fecha_registro = db.Column(db.DateTime, default=obtener_hora_bogota)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    venta = db.relationship('Sale', backref='retomas_asociadas', lazy=True)
    vendedor = db.relationship('User', backref='retomas_registradas', lazy=True)
    producto_generado = db.relationship('Product', backref='retoma_origen', lazy=True)

    def __init__(self, **kwargs):
        super(Retoma, self).__init__(**kwargs)

class ArqueoCaja(db.Model):
    __tablename__ = 'arqueo_caja'
    
    id = db.Column(db.Integer, primary_key=True)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha_arqueo = db.Column(db.Date, nullable=False)
    tipo_arqueo = db.Column(db.String(50), nullable=False, server_default='general') # 'general' o 'celulares'
    sucursal = db.Column(db.String(100), nullable=False, default='LOCAL 136')
    base_inicial = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    gastos_del_dia = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    observaciones_gastos = db.Column(db.String(255), nullable=True)
    total_efectivo_sistema = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    total_transferencia_sistema = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    total_unidades_ch = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    total_celulares = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    total_retomas_sistema = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    efectivo_fisico = db.Column(db.Numeric(14, 2), nullable=True, default=0.0)
    diferencia = db.Column(db.Numeric(14, 2), nullable=True, default=0.0)
    observacion_diferencia = db.Column(db.Text, nullable=True)
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    vendedor = db.relationship('User', backref='arqueos_registrados', lazy=True)

    def __init__(self, **kwargs):
        super(ArqueoCaja, self).__init__(**kwargs)


class AperturaCaja(db.Model):
    __tablename__ = 'aperturas_caja'

    id = db.Column(db.Integer, primary_key=True)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    sucursal = db.Column(db.String(100), nullable=False, default='LOCAL 136')
    base_inicial = db.Column(db.Numeric(14, 2), nullable=False, default=0.00)
    observaciones = db.Column(db.Text, nullable=True)
    fecha_apertura = db.Column(db.DateTime, default=obtener_hora_bogota, nullable=False)
    fecha_cierre = db.Column(db.DateTime, nullable=True)
    estado = db.Column(db.String(20), nullable=False, default='ABIERTA', index=True)  # ABIERTA, CERRADA
    arqueo_id = db.Column(db.Integer, db.ForeignKey('arqueo_caja.id', ondelete='SET NULL'), nullable=True)
    notificacion_apertura_vista = db.Column(db.Boolean, default=False, nullable=False)
    notificacion_cierre_vista = db.Column(db.Boolean, default=False, nullable=False)

    vendedor = db.relationship('User', foreign_keys=[vendedor_id], backref=db.backref('aperturas_caja', lazy=True))
    arqueo = db.relationship('ArqueoCaja', foreign_keys=[arqueo_id], backref=db.backref('aperturas_vinculadas', lazy=True))

    def __init__(self, **kwargs):
        super(AperturaCaja, self).__init__(**kwargs)


class SobranteLog(db.Model):
    __tablename__ = 'sobrantes_log'

    id = db.Column(db.Integer, primary_key=True)
    arqueo_id = db.Column(db.Integer, db.ForeignKey('arqueo_caja.id', ondelete='CASCADE'), nullable=True)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    sucursal = db.Column(db.String(100), nullable=False)
    fecha_arqueo = db.Column(db.Date, nullable=False)
    monto_esperado = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    efectivo_fisico = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    monto_sobrante = db.Column(db.Numeric(14, 2), nullable=False, default=0.0)
    justificacion = db.Column(db.Text, nullable=True)
    fecha_registro = db.Column(db.DateTime, default=obtener_hora_bogota)

    arqueo = db.relationship('ArqueoCaja', backref='sobrantes_rel', lazy=True)
    vendedor = db.relationship('User', backref='sobrantes_registrados', lazy=True)

    def __init__(self, **kwargs):
        super(SobranteLog, self).__init__(**kwargs)

class Compra(db.Model):
    __tablename__ = 'compras'

    id = db.Column(db.Integer, primary_key=True)
    numero_factura = db.Column(db.String(100), nullable=True)
    provider_id = db.Column(db.Integer, db.ForeignKey('providers.id', ondelete='SET NULL'), nullable=True)
    proveedor_nombre = db.Column(db.String(150), nullable=True)
    sede_destino = db.Column(db.String(100), nullable=False, default='BODEGA PRINCIPAL', index=True)
    monto_total = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    metodo_pago = db.Column(db.String(50), nullable=False, default='efectivo')
    estado_pago = db.Column(db.String(20), nullable=False, default='PAGADA')  # PAGADA, CREDITO
    observaciones = db.Column(db.Text, nullable=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha_compra = db.Column(db.DateTime, default=obtener_hora_bogota, nullable=False)

    provider = db.relationship('Provider', foreign_keys=[provider_id], backref=db.backref('compras', lazy=True))
    usuario = db.relationship('User', foreign_keys=[usuario_id])
    detalles = db.relationship('CompraDetalle', backref='compra', lazy=True, cascade='all, delete-orphan')

    def __init__(self, **kwargs):
        super(Compra, self).__init__(**kwargs)


class CompraDetalle(db.Model):
    __tablename__ = 'compra_detalles'

    id = db.Column(db.Integer, primary_key=True)
    compra_id = db.Column(db.Integer, db.ForeignKey('compras.id', ondelete='CASCADE'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id', ondelete='SET NULL'), nullable=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id', ondelete='SET NULL'), nullable=True)
    tipo_inventario = db.Column(db.String(50), nullable=False, default='tienda')
    nombre_producto = db.Column(db.String(200), nullable=False)
    sku_o_imei = db.Column(db.String(100), nullable=True)
    cantidad = db.Column(db.Integer, nullable=False, default=1)
    costo_unitario = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)

    producto = db.relationship('Product', foreign_keys=[product_id])
    variante = db.relationship('ProductVariant', foreign_keys=[variant_id])

    def __init__(self, **kwargs):
        super(CompraDetalle, self).__init__(**kwargs)


class Traslado(db.Model):
    __tablename__ = 'traslados'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id', ondelete='CASCADE'), nullable=False, index=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id', ondelete='SET NULL'), nullable=True)
    cantidad = db.Column(db.Integer, nullable=False, default=1)
    sede_origen = db.Column(db.String(100), nullable=False)
    sede_destino = db.Column(db.String(100), nullable=False, index=True)
    estado = db.Column(db.String(20), nullable=False, default='PENDIENTE', index=True)  # PENDIENTE, ACEPTADO, RECHAZADO
    observaciones = db.Column(db.Text, nullable=True)
    usuario_envia_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    usuario_recibe_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    fecha_envio = db.Column(db.DateTime, default=obtener_hora_bogota, nullable=False)
    fecha_respuesta = db.Column(db.DateTime, nullable=True)

    producto = db.relationship('Product', foreign_keys=[product_id], backref=db.backref('traslados', lazy=True))
    variante = db.relationship('ProductVariant', foreign_keys=[variant_id])
    usuario_envia = db.relationship('User', foreign_keys=[usuario_envia_id])
    usuario_recibe = db.relationship('User', foreign_keys=[usuario_recibe_id])

    def __init__(self, **kwargs):
        super(Traslado, self).__init__(**kwargs)


class Maneo(db.Model):
    __tablename__ = 'maneos'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id'), nullable=True)
    local_vecino = db.Column(db.String(150), nullable=False)
    cantidad = db.Column(db.Integer, nullable=False)
    precio_maneo = db.Column(db.Numeric(10, 2), nullable=True)
    estado = db.Column(db.String(50), nullable=False, default='PENDIENTE') # PENDIENTE, FACTURADO, DEVUELTO
    destino_ganancia = db.Column(db.String(20), nullable=False, default='LOCAL', server_default='LOCAL')
    porcentaje_local = db.Column(db.Numeric(5, 2), nullable=False, default=100.0, server_default='100.00')
    porcentaje_santiago = db.Column(db.Numeric(5, 2), nullable=False, default=0.0, server_default='0.00')
    fecha_prestamo = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_resolucion = db.Column(db.DateTime, nullable=True)

    producto = db.relationship('Product', backref='maneos', lazy=True)
    variante = db.relationship('ProductVariant', backref='maneos_rel', lazy=True)

    def __init__(self, **kwargs):
        super(Maneo, self).__init__(**kwargs)

class Expense(db.Model):
    __tablename__ = 'expenses'
    
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    tipo_gasto = db.Column(db.String(50), nullable=False) # 'Gasto Diario' o 'Costo Indirecto'
    categoria = db.Column(db.String(100), nullable=False)
    descripcion = db.Column(db.String(255), nullable=True)
    monto = db.Column(db.Numeric(10, 2), nullable=False)
    metodo_pago = db.Column(db.String(50), nullable=False, default='efectivo')
    sucursal = db.Column(db.String(100), nullable=False, default='LOCAL 136')
    fecha_gasto = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', backref='gastos', lazy=True)

    def __init__(self, **kwargs):
        super(Expense, self).__init__(**kwargs)

class Cliente(db.Model):
    __tablename__ = 'clientes'

    id = db.Column(db.Integer, primary_key=True)
    nombre_o_razon_social = db.Column(db.String(150), nullable=False)
    documento_o_nit = db.Column(db.String(50), unique=True, nullable=False, index=True)
    telefono = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(120), nullable=True)
    direccion = db.Column(db.String(255), nullable=True)
    creado_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True) # ID del vendedor/admin que lo creó
    fecha_registro = db.Column(db.DateTime, default=obtener_hora_bogota)

    facturas = db.relationship('FacturaBodega', backref='cliente', lazy=True)
    abonos = db.relationship('AbonoBodega', backref='cliente', lazy=True)

    def __init__(self, **kwargs):
        super(Cliente, self).__init__(**kwargs)

    @property
    def total_contado(self):
        return sum(f.monto_total for f in self.facturas if f.modalidad == 'contado')

    @property
    def total_credito(self):
        return sum(f.monto_total for f in self.facturas if f.modalidad == 'credito')

    @property
    def total_abonado(self):
        # Solo sumamos abonos que NO son de facturas de contado (los de contado ya se reflejan en total_contado)
        return sum(a.monto for a in self.abonos if not (a.factura and a.factura.modalidad == 'contado'))

    @property
    def deuda_total(self):
        # La deuda es el total de crédito menos lo abonado a crédito o a cuenta global
        return self.total_credito - self.total_abonado

    @property
    def estado_global(self):
        return "Con Deuda" if self.deuda_total > 0 else "Al Día"

class FacturaBodega(db.Model):
    __tablename__ = 'facturas_bodega'

    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    numero_factura = db.Column(db.String(100), nullable=False)
    archivo_ruta = db.Column(db.String(255), nullable=True)
    monto_total = db.Column(db.Numeric(10, 2), nullable=False, default=0.0)
    modalidad = db.Column(db.String(50), nullable=False, default='credito') # contado o credito
    estado = db.Column(db.String(50), nullable=False, default='Pendiente') # Pendiente, Parcial, Pagado
    observacion = db.Column(db.Text, nullable=True)
    sucursal = db.Column(db.String(100), nullable=True)
    fecha_vencimiento = db.Column(db.Date, nullable=True, index=True)
    notificacion_vencimiento_vista = db.Column(db.Boolean, default=False, nullable=False)
    destino_ganancia = db.Column(db.String(20), nullable=False, default='LOCAL', server_default='LOCAL')
    porcentaje_local = db.Column(db.Numeric(5, 2), nullable=False, default=100.0, server_default='100.00')
    porcentaje_santiago = db.Column(db.Numeric(5, 2), nullable=False, default=0.0, server_default='0.00')
    costo_total = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    fecha_subida = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', backref='facturas_subidas', lazy=True)
    abonos = db.relationship('AbonoBodega', backref='factura', lazy=True, cascade="all, delete-orphan")
    detalles = db.relationship('FacturaBodegaDetalle', backref='factura', lazy=True, cascade="all, delete-orphan")

    def __init__(self, **kwargs):
        super(FacturaBodega, self).__init__(**kwargs)

    @property
    def saldo_pendiente(self):
        # Esta propiedad se vuelve menos relevante con abonos globales, 
        # pero podemos mantenerla como una referencia teórica si no hay abonos.
        # Sin embargo, para no romper código existente, la dejamos así por ahora.
        total_abonado_factura = sum(abono.monto for abono in self.abonos) or 0
        return self.monto_total - total_abonado_factura

class FacturaBodegaDetalle(db.Model):
    __tablename__ = 'facturas_bodega_detalles'

    id = db.Column(db.Integer, primary_key=True)
    factura_id = db.Column(db.Integer, db.ForeignKey('facturas_bodega.id'), nullable=False)
    producto_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id'), nullable=True)
    nombre_manual = db.Column(db.String(200), nullable=True)
    cantidad = db.Column(db.Integer, nullable=False)
    precio_venta = db.Column(db.Numeric(10, 2), nullable=True) # Opcional para futuros análisis

    producto = db.relationship('Product', backref='detalles_factura_bodega', lazy=True)
    variante = db.relationship('ProductVariant', backref='detalles_factura_bodega_rel', lazy=True)

    def __init__(self, **kwargs):
        super(FacturaBodegaDetalle, self).__init__(**kwargs)

class AbonoBodega(db.Model):
    __tablename__ = 'abonos_bodega'

    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    factura_id = db.Column(db.Integer, db.ForeignKey('facturas_bodega.id'), nullable=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    monto = db.Column(db.Numeric(10, 2), nullable=False)
    metodo_pago = db.Column(db.String(50), nullable=False, default='efectivo')
    observacion = db.Column(db.String(255), nullable=True)
    destino_ganancia = db.Column(db.String(20), nullable=False, default='LOCAL', server_default='LOCAL')
    porcentaje_local = db.Column(db.Numeric(5, 2), nullable=False, default=100.0, server_default='100.00')
    porcentaje_santiago = db.Column(db.Numeric(5, 2), nullable=False, default=0.0, server_default='0.00')
    monto_local = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    monto_santiago = db.Column(db.Numeric(12, 2), nullable=False, default=0.0, server_default='0.00')
    fecha_abono = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', backref='abonos_registrados', lazy=True)

    def __init__(self, **kwargs):
        super(AbonoBodega, self).__init__(**kwargs)

    def aplicar_distribucion_socio(self, destino=None, pct_local=None):
        if destino is None and self.factura is not None:
            destino = self.factura.destino_ganancia
            if pct_local is None:
                pct_local = self.factura.porcentaje_local
        dist = calcular_distribucion_socio(self.monto or 0, 0, destino or 'LOCAL', pct_local if pct_local is not None else 100)
        self.destino_ganancia = dist['destino']
        self.porcentaje_local = dist['porcentaje_local']
        self.porcentaje_santiago = dist['porcentaje_santiago']
        self.monto_local = dist['monto_local']
        self.monto_santiago = dist['monto_santiago']
        return dist

    def resumen_socio(self):
        dest = (self.destino_ganancia or (self.factura.destino_ganancia if self.factura else 'LOCAL') or 'LOCAL').upper()
        pct_loc = self.porcentaje_local if self.porcentaje_local is not None else (self.factura.porcentaje_local if self.factura else 100)
        m_tot = _Decimal(str(self.monto or 0))
        m_loc = _Decimal(str(self.monto_local or 0))
        m_san = _Decimal(str(self.monto_santiago or 0))
        if m_tot > 0 and m_loc == 0 and m_san == 0:
            return calcular_distribucion_socio(m_tot, 0, dest, pct_loc)
        return {
            'destino': dest,
            'porcentaje_local': _Decimal(str(pct_loc if pct_loc is not None else 100)),
            'porcentaje_santiago': _Decimal(str(self.porcentaje_santiago if self.porcentaje_santiago is not None else 0)),
            'monto_total': m_tot,
            'monto_local': m_loc,
            'monto_santiago': m_san,
        }


class Provider(db.Model):
    __tablename__ = 'providers'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    empresa = db.Column(db.String(150), nullable=True)
    telefono = db.Column(db.String(50), nullable=True)
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    # Relaciones en cascada
    facturas = db.relationship('ProviderInvoice', backref='provider', lazy=True, cascade='all, delete-orphan')
    pagos = db.relationship('ProviderPayment', backref='provider', lazy=True, cascade='all, delete-orphan')

    def __init__(self, **kwargs):
        super(Provider, self).__init__(**kwargs)

    @property
    def total_facturado(self):
        total_invoices = sum(f.monto_total for f in self.facturas)
        total_sales_cost = 0
        if self.ventas:
            for s in self.ventas:
                for d in s.detalles:
                    if d.producto and d.producto.precio_costo:
                        total_sales_cost += d.producto.precio_costo * d.cantidad_vendida
        from decimal import Decimal
        return Decimal(str(total_invoices or 0)) + Decimal(str(total_sales_cost or 0))
    
    @property
    def total_abonado(self):
        return sum(p.monto_abonado for p in self.pagos)
    
    @property
    def saldo_pendiente(self):
        return self.total_facturado - self.total_abonado

class ProviderInvoice(db.Model):
    __tablename__ = 'provider_invoices'

    id = db.Column(db.Integer, primary_key=True)
    provider_id = db.Column(db.Integer, db.ForeignKey('providers.id'), nullable=False)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=True)
    monto_total = db.Column(db.Numeric(12, 2), nullable=False)
    numero_factura = db.Column(db.String(100), nullable=True)
    descripcion = db.Column(db.String(255), nullable=True)
    comprobante = db.Column(db.String(255), nullable=True)
    fecha_factura = db.Column(db.DateTime, default=obtener_hora_bogota)

    sale = db.relationship('Sale', backref=db.backref('provider_invoices', lazy=True))

    def __init__(self, **kwargs):
        super(ProviderInvoice, self).__init__(**kwargs)

    @property
    def sale_id_detected(self):
        if self.sale_id:
            return self.sale_id
        if self.descripcion:
            import re
            match = re.search(r'(?:Venta\s*#?|#)?(\d+)', str(self.descripcion), re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1))
                except ValueError:
                    pass
        return None

    @property
    def producto_detectado(self):
        import re
        texto = f"{self.numero_factura or ''} {self.descripcion or ''}"
        match = re.search(r'\b(35\d{13,15}|\d{15})\b', texto)
        if match:
            imei_buscado = match.group(1)
            p = Product.query.filter((Product.imei == imei_buscado) | (Product.imei2 == imei_buscado)).first()
            if p:
                return p
        return None

class ProviderPayment(db.Model):
    __tablename__ = 'provider_payments'

    id = db.Column(db.Integer, primary_key=True)
    provider_id = db.Column(db.Integer, db.ForeignKey('providers.id'), nullable=False)
    monto_abonado = db.Column(db.Numeric(12, 2), nullable=False)
    observacion = db.Column(db.String(255), nullable=True)
    fecha_pago = db.Column(db.DateTime, default=obtener_hora_bogota)

    def __init__(self, **kwargs):
        super(ProviderPayment, self).__init__(**kwargs)

class Warranty(db.Model):
    __tablename__ = 'warranties'
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    nombre_manual = db.Column(db.String(200), nullable=True)
    quantity = db.Column(db.Integer, default=1)
    reason = db.Column(db.Text, nullable=False)
    resolution = db.Column(db.String(50), default='Pendiente')
    admin_notes = db.Column(db.Text, nullable=True)
    devuelto_inventario = db.Column(db.Boolean, default=False, server_default='false', nullable=False)
    replacement_product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    cambio_sale_id = db.Column(db.Integer, db.ForeignKey('sales.id'), nullable=True)
    excedente_cobrado = db.Column(db.Numeric(10, 2), nullable=True, default=0.00)
    created_at = db.Column(db.DateTime, default=obtener_hora_bogota)

    # Relaciones
    sale = db.relationship('Sale', foreign_keys=[sale_id], backref=db.backref('warranties', lazy=True))
    product = db.relationship('Product', foreign_keys=[product_id], backref=db.backref('warranties', lazy=True))
    replacement_product = db.relationship('Product', foreign_keys=[replacement_product_id])
    cambio_sale = db.relationship('Sale', foreign_keys=[cambio_sale_id], backref=db.backref('garantia_cambio', uselist=False, lazy=True))

    @property
    def tiempo_transcurrido(self):
        tz = pytz.timezone('America/Bogota')
        now = datetime.now(tz).replace(tzinfo=None)
        
        diff = now - self.created_at
        days = diff.days
        seconds = diff.seconds
        
        if days > 0:
            return f"Hace {days} día{'s' if days > 1 else ''}"
        elif seconds >= 3600:
            hours = seconds // 3600
            return f"Hace {hours} hora{'s' if hours > 1 else ''}"
        elif seconds >= 60:
            minutes = seconds // 60
            return f"Hace {minutes} minuto{'s' if minutes > 1 else ''}"
        else:
            return "Hace un momento"
    @property
    def estado_actual(self):
        tz = pytz.timezone('America/Bogota')
        now = datetime.now(tz).replace(tzinfo=None)
        diff = now - self.created_at
        
        # Si sigue pendiente y pasaron más de 5 días, está demorado
        if self.resolution.lower() == 'pendiente' and diff.days > 5:
            return 'Demorado'
        return self.resolution

class PriceApproval(db.Model):
    __tablename__ = 'price_approvals'
    id = db.Column(db.Integer, primary_key=True)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    variant_id = db.Column(db.Integer, nullable=True) # opcional
    precio_original = db.Column(db.Numeric(10, 2), nullable=False)
    precio_solicitado = db.Column(db.Numeric(10, 2), nullable=False)
    precio_aprobado = db.Column(db.Numeric(10, 2), nullable=True)
    estado = db.Column(db.String(20), default='pendiente', index=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    motivo_rechazo = db.Column(db.String(255), nullable=True)
    fecha_solicitud = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_resolucion = db.Column(db.DateTime, nullable=True)

    # Relaciones
    vendedor = db.relationship('User', foreign_keys=[vendedor_id])
    admin = db.relationship('User', foreign_keys=[admin_id])
    product = db.relationship('Product')

class Asesor(db.Model):
    __tablename__ = 'asesores'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=obtener_hora_bogota)

    def __init__(self, **kwargs):
        super(Asesor, self).__init__(**kwargs)

class Vale(db.Model):
    __tablename__ = 'vales'
    
    id = db.Column(db.Integer, primary_key=True)
    asesor_id = db.Column(db.Integer, db.ForeignKey('asesores.id'), nullable=False)
    solicitante_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    admin_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    monto = db.Column(db.Numeric(12, 2), nullable=False)
    motivo = db.Column(db.String(255), nullable=True)
    estado = db.Column(db.String(20), default='pendiente', index=True) # 'pendiente', 'aprobado', 'rechazado'
    observacion_admin = db.Column(db.String(255), nullable=True)
    fecha_solicitud = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_resolucion = db.Column(db.DateTime, nullable=True)
    
    # Relaciones
    asesor = db.relationship('Asesor', backref=db.backref('vales', lazy=True, order_by='Vale.fecha_solicitud.desc()'))
    solicitante = db.relationship('User', foreign_keys=[solicitante_id], backref=db.backref('vales_solicitados', lazy=True))
    admin = db.relationship('User', foreign_keys=[admin_id], backref=db.backref('vales_gestionados', lazy=True))

    def __init__(self, **kwargs):
        super(Vale, self).__init__(**kwargs)

class ZenicDataAgreementAudit(db.Model):
    __tablename__ = 'zenic_data_agreements_audit'

    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, nullable=False, default=1, index=True) # ID o referencia del comercio
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True) # Usuario que ejecutó la firma
    business_name = db.Column(db.String(255), nullable=False) # Razón social digitada
    business_nit = db.Column(db.String(50), nullable=False, index=True) # NIT digitado
    legal_representative = db.Column(db.String(255), nullable=False) # Representante Legal digitado
    legal_rep_id = db.Column(db.String(100), nullable=False) # Cédula y lugar expedición
    business_city = db.Column(db.String(150), nullable=True) # Ciudad y Dpto
    business_email = db.Column(db.String(150), nullable=True) # Correo de notificaciones
    accepted_terms = db.Column(db.SmallInteger, nullable=False, default=1)
    accepted_dpa = db.Column(db.SmallInteger, nullable=False, default=1)
    accepted_media_release = db.Column(db.SmallInteger, nullable=False, default=1) # Autorización de Imagen y Redes Sociales
    terms_version = db.Column(db.String(20), nullable=False, default='v2026.1')
    document_sha256 = db.Column(db.String(64), nullable=False) # Hash criptográfico SHA-256
    ip_address = db.Column(db.String(45), nullable=False) # IP remota real
    user_agent = db.Column(db.Text, nullable=False) # Agente de usuario/navegador
    signature_data = db.Column(db.Text, nullable=True) # Base64 del trazo de firma
    timestamp_utc5 = db.Column(db.DateTime, default=obtener_hora_bogota, nullable=False) # Hora legal Colombia

    user = db.relationship('User', foreign_keys=[user_id])

    def __init__(self, **kwargs):
        super(ZenicDataAgreementAudit, self).__init__(**kwargs)

class ServerPayment(db.Model):
    __tablename__ = 'server_payments'

    id = db.Column(db.Integer, primary_key=True)
    periodo_mes = db.Column(db.String(7), nullable=False, index=True) # Formato YYYY-MM
    monto = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    referencia = db.Column(db.String(100), nullable=True)
    metodo = db.Column(db.String(50), default='Bre-B') # Bre-B, Nequi, Bancolombia, etc.
    estado = db.Column(db.String(20), default='PAGADO') # PAGADO, PENDIENTE
    fecha_pago = db.Column(db.DateTime, default=obtener_hora_bogota, nullable=False)
    registrado_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    registrador = db.relationship('User', foreign_keys=[registrado_por_id])

    def __init__(self, **kwargs):
        super(ServerPayment, self).__init__(**kwargs)


class CambioCelular(db.Model):
    __tablename__ = 'cambios_celulares'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    persona_nombre = db.Column(db.String(150), nullable=False)
    persona_documento = db.Column(db.String(50), nullable=True)
    persona_telefono = db.Column(db.String(50), nullable=True)
    observaciones = db.Column(db.Text, nullable=True)
    estado = db.Column(db.String(30), default='EN_ESPERA', nullable=False)  # EN_ESPERA, DEVUELTO, COMPLETADO
    nuevo_product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    resuelto_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    fecha_registro = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_resolucion = db.Column(db.DateTime, nullable=True)

    producto = db.relationship('Product', foreign_keys=[product_id], backref=db.backref('cambios_salientes', lazy=True))
    nuevo_producto = db.relationship('Product', foreign_keys=[nuevo_product_id], backref=db.backref('cambios_entrantes', lazy=True))
    usuario = db.relationship('User', foreign_keys=[usuario_id])
    resuelto_por = db.relationship('User', foreign_keys=[resuelto_por_id])

    def __init__(self, **kwargs):
        super(CambioCelular, self).__init__(**kwargs)


class Tecnico(db.Model):
    __tablename__ = 'tecnicos'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    telefono = db.Column(db.String(50), nullable=True)
    especialidad = db.Column(db.String(120), nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    def __init__(self, **kwargs):
        super(Tecnico, self).__init__(**kwargs)


class SoporteTecnico(db.Model):
    __tablename__ = 'soporte_tecnico'

    id = db.Column(db.Integer, primary_key=True)
    origen = db.Column(db.String(30), nullable=False, default='inventario')  # inventario, retoma, garantia, externo
    tipo_equipo = db.Column(db.String(40), nullable=True)  # celulares, tecnologia
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    retoma_id = db.Column(db.Integer, db.ForeignKey('retomas.id'), nullable=True)
    warranty_id = db.Column(db.Integer, db.ForeignKey('warranties.id'), nullable=True)
    servicio_id = db.Column(db.Integer, db.ForeignKey('servicios_soporte.id'), nullable=True)
    tecnico_id = db.Column(db.Integer, db.ForeignKey('tecnicos.id'), nullable=True)
    tecnico_nombre = db.Column(db.String(120), nullable=False)
    asesor_id = db.Column(db.Integer, db.ForeignKey('asesores.id'), nullable=True)
    asesor_nombre = db.Column(db.String(120), nullable=True)
    cliente_nombre = db.Column(db.String(150), nullable=True)
    cliente_telefono = db.Column(db.String(50), nullable=True)
    tipo_arreglo = db.Column(db.String(120), nullable=True)
    equipo_nombre = db.Column(db.String(200), nullable=False)
    imei = db.Column(db.String(60), nullable=True)
    falla_reportada = db.Column(db.Text, nullable=False)
    diagnostico = db.Column(db.Text, nullable=True)
    trabajo_realizado = db.Column(db.Text, nullable=True)
    costo_reparacion = db.Column(db.Numeric(10, 2), default=0.00, nullable=True)
    estado = db.Column(db.String(30), default='EN_SOPORTE', nullable=False)  # EN_SOPORTE, LISTO, DEVUELTO
    fecha_entrega_estimada = db.Column(db.Date, nullable=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    resuelto_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    fecha_ingreso = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_salida = db.Column(db.DateTime, nullable=True)

    producto = db.relationship('Product', foreign_keys=[product_id], backref=db.backref('soportes', lazy=True))
    retoma = db.relationship('Retoma', foreign_keys=[retoma_id], backref=db.backref('soportes', lazy=True))
    garantia = db.relationship('Warranty', foreign_keys=[warranty_id], backref=db.backref('soportes', lazy=True))
    servicio = db.relationship('ServicioSoporte', foreign_keys=[servicio_id])
    tecnico = db.relationship('Tecnico', foreign_keys=[tecnico_id])
    asesor = db.relationship('Asesor', foreign_keys=[asesor_id])
    usuario = db.relationship('User', foreign_keys=[usuario_id])
    resuelto_por = db.relationship('User', foreign_keys=[resuelto_por_id])

    def __init__(self, **kwargs):
        super(SoporteTecnico, self).__init__(**kwargs)


class ServicioSoporte(db.Model):
    __tablename__ = 'servicios_soporte'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    categoria = db.Column(db.String(80), nullable=False, default='Servicio Técnico')
    precio = db.Column(db.Numeric(10, 2), nullable=False, default=0.00)
    costo = db.Column(db.Numeric(10, 2), nullable=False, default=0.00)
    descripcion = db.Column(db.Text, nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    def __init__(self, **kwargs):
        super(ServicioSoporte, self).__init__(**kwargs)


class PerdidaVenta(db.Model):
    __tablename__ = 'perdidas_ventas'

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id', ondelete='CASCADE'), nullable=True, index=True)
    factura_cliente_id = db.Column(db.Integer, db.ForeignKey('facturas_bodega.id', ondelete='CASCADE'), nullable=True, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id', ondelete='SET NULL'), nullable=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id', ondelete='SET NULL'), nullable=True)
    producto_nombre = db.Column(db.String(200), nullable=False)
    producto_sku = db.Column(db.String(80), nullable=True)
    producto_imei = db.Column(db.String(80), nullable=True)
    tipo_inventario = db.Column(db.String(50), nullable=False, default='tienda')
    sede = db.Column(db.String(100), nullable=False, default='LOCAL 136')
    cantidad = db.Column(db.Integer, nullable=False, default=1)
    precio_costo = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    precio_venta = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    perdida_unitaria = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    perdida_total = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    motivo = db.Column(db.String(255), nullable=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha_registro = db.Column(db.DateTime, default=obtener_hora_bogota, nullable=False)

    venta = db.relationship('Sale', backref=db.backref('perdidas', lazy=True, cascade='all, delete-orphan'))
    factura_cliente = db.relationship('FacturaBodega', backref=db.backref('perdidas', lazy=True, cascade='all, delete-orphan'))
    producto = db.relationship('Product', foreign_keys=[product_id], lazy=True)
    variante = db.relationship('ProductVariant', foreign_keys=[variant_id], lazy=True)
    usuario = db.relationship('User', foreign_keys=[usuario_id], backref=db.backref('perdidas_autorizadas', lazy=True))

    def __init__(self, **kwargs):
        super(PerdidaVenta, self).__init__(**kwargs)


def registrar_perdida_si_aplica(
    producto,
    variante,
    cantidad,
    precio_venta_final,
    usuario,
    sale_id=None,
    factura_cliente_id=None,
    fecha_registro=None,
    motivo=None,
    es_obsequio=False
):
    """Registra una pérdida si un administrador vende por debajo del precio de costo."""
    from decimal import Decimal
    if es_obsequio or not producto:
        return None
    costo_raw = variante.precio_costo if (variante and variante.precio_costo is not None) else producto.precio_costo
    costo_u = Decimal(str(costo_raw or 0))
    precio_v = Decimal(str(precio_venta_final or 0))
    if costo_u <= 0 or precio_v >= costo_u:
        return None
    if not usuario or usuario.rol != 'admin':
        raise ValueError("Solo un administrador puede vender un producto por debajo de su precio de costo.")

    cant = int(cantidad or 1)
    perdida_u = costo_u - precio_v
    perdida_tot = perdida_u * cant
    nombre_prod = f"{producto.nombre} ({variante.nombre_variante})" if variante else producto.nombre

    perdida = PerdidaVenta(
        sale_id=sale_id,
        factura_cliente_id=factura_cliente_id,
        product_id=producto.id,
        variant_id=variante.id if variante else None,
        producto_nombre=nombre_prod,
        producto_sku=producto.sku,
        producto_imei=producto.imei,
        tipo_inventario=producto.tipo_inventario or 'tienda',
        sede=producto.sede or usuario.sucursal or 'LOCAL 136',
        cantidad=cant,
        precio_costo=costo_u,
        precio_venta=precio_v,
        perdida_unitaria=perdida_u,
        perdida_total=perdida_tot,
        motivo=(motivo or '').strip() or None,
        usuario_id=usuario.id,
        fecha_registro=fecha_registro or obtener_hora_bogota()
    )
    db.session.add(perdida)
    return perdida


class ComboRegalo(db.Model):
    __tablename__ = 'combos_regalo'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    codigo = db.Column(db.String(50), unique=True, nullable=True)
    descripcion = db.Column(db.Text, nullable=True)
    precio_venta = db.Column(db.Numeric(10, 2), nullable=False, default=0.00)
    sede = db.Column(db.String(100), nullable=False, default='TODAS')
    activo = db.Column(db.Boolean, default=True, nullable=False)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha_creacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', foreign_keys=[usuario_id], lazy=True)
    items = db.relationship('ComboRegaloItem', backref='combo', lazy=True, cascade='all, delete-orphan')

    def __init__(self, **kwargs):
        super(ComboRegalo, self).__init__(**kwargs)

    def stock_disponible(self, sucursal_usuario=None):
        """Calcula cuántos combos completos se pueden armar con el stock actual de accesorios."""
        if not self.items:
            return 0
        min_combos = None
        for it in self.items:
            prod = self._resolver_producto_para_sede(it.producto, sucursal_usuario)
            if not prod or it.cantidad <= 0:
                return 0
            if it.variant_id:
                var = ProductVariant.query.filter_by(product_id=prod.id, nombre_variante=it.variante.nombre_variante).first() if prod.id != it.product_id and it.variante else it.variante
                disp = var.cantidad_stock if var else 0
            else:
                disp = prod.cantidad_stock
            posibles = disp // it.cantidad
            if min_combos is None or posibles < min_combos:
                min_combos = posibles
        return max(0, min_combos or 0)

    def _resolver_producto_para_sede(self, prod_base, sucursal_usuario=None):
        if not prod_base:
            return None
        sede_combo = self.sede or 'TODAS'
        if sede_combo == 'TODAS' and sucursal_usuario:
            if (prod_base.sede or SEDE_BODEGA) == sucursal_usuario:
                return prod_base
            espejo = Product.query.filter_by(
                tipo_inventario='tienda',
                sede=sucursal_usuario,
                nombre=prod_base.nombre
            ).first()
            return espejo
        return prod_base


class ComboRegaloItem(db.Model):
    __tablename__ = 'combos_regalo_items'

    id = db.Column(db.Integer, primary_key=True)
    combo_id = db.Column(db.Integer, db.ForeignKey('combos_regalo.id', ondelete='CASCADE'), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id', ondelete='CASCADE'), nullable=False)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id', ondelete='SET NULL'), nullable=True)
    cantidad = db.Column(db.Integer, nullable=False, default=1)

    producto = db.relationship('Product', foreign_keys=[product_id], lazy=True)
    variante = db.relationship('ProductVariant', foreign_keys=[variant_id], lazy=True)

    def __init__(self, **kwargs):
        super(ComboRegaloItem, self).__init__(**kwargs)


class ExchangePartner(db.Model):
    __tablename__ = 'exchange_partners'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    contacto = db.Column(db.String(80), nullable=True)
    documento_o_nit = db.Column(db.String(50), nullable=True)
    direccion = db.Column(db.String(200), nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=obtener_hora_bogota)

    intercambios = db.relationship('DeviceExchange', backref='partner', lazy=True)

    def __init__(self, **kwargs):
        super(ExchangePartner, self).__init__(**kwargs)


class DeviceExchange(db.Model):
    __tablename__ = 'device_exchanges'

    id = db.Column(db.Integer, primary_key=True)
    partner_id = db.Column(db.Integer, db.ForeignKey('exchange_partners.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    asesor_id = db.Column(db.Integer, db.ForeignKey('asesores.id'), nullable=True)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    branch_id = db.Column(db.String(100), nullable=False, index=True)

    # Equipo que sale
    product_salida_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True, index=True)
    imei_salida = db.Column(db.String(60), nullable=True)
    modelo_salida = db.Column(db.String(180), nullable=True)
    costo_salida = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)

    # Equipo que entra
    product_entrada_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True, index=True)
    marca_entrada = db.Column(db.String(100), nullable=True)
    modelo_entrada = db.Column(db.String(120), nullable=True)
    color_entrada = db.Column(db.String(80), nullable=True)
    memoria_entrada = db.Column(db.String(60), nullable=True)
    imei1_entrada = db.Column(db.String(60), nullable=True)
    imei2_entrada = db.Column(db.String(60), nullable=True)
    costo_entrada = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    precio_minimo_entrada = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    precio_sugerido_entrada = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)

    # Control de flujo y estado
    tipo_flujo = db.Column(db.String(30), nullable=False, index=True)  # SALIDA_PRIMERO | ENTRADA_PRIMERO
    estado = db.Column(db.String(30), nullable=False, default='PENDIENTE', index=True)  # PENDIENTE | COMPLETADO | DEVUELTO
    motivo_salida = db.Column(db.Text, nullable=True)
    observacion_resolucion = db.Column(db.Text, nullable=True)
    fecha_salida = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_resolucion = db.Column(db.DateTime, nullable=True)

    usuario = db.relationship('User', foreign_keys=[user_id])
    asesor = db.relationship('Asesor', foreign_keys=[asesor_id])
    resolved_by = db.relationship('User', foreign_keys=[resolved_by_id])
    producto_salida = db.relationship('Product', foreign_keys=[product_salida_id])
    producto_entrada = db.relationship('Product', foreign_keys=[product_entrada_id])
    auditorias = db.relationship('DeviceExchangeAudit', backref='exchange', lazy=True, cascade='all, delete-orphan', order_by='DeviceExchangeAudit.fecha.desc()')

    def __init__(self, **kwargs):
        super(DeviceExchange, self).__init__(**kwargs)


class DeviceExchangeAudit(db.Model):
    __tablename__ = 'device_exchange_audits'

    id = db.Column(db.Integer, primary_key=True)
    exchange_id = db.Column(db.Integer, db.ForeignKey('device_exchanges.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    accion = db.Column(db.String(60), nullable=False)
    branch_id = db.Column(db.String(100), nullable=False)
    detalle = db.Column(db.Text, nullable=True)
    fecha = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', foreign_keys=[user_id])

    def __init__(self, **kwargs):
        super(DeviceExchangeAudit, self).__init__(**kwargs)


def resumir_ingresos_por_socio(ventas, abonos=None, gastos=None, facturas_credito=None):
    """Consolida ingresos cobrados, ganancia bruta/neta, abonos, créditos y gastos (solo Local) por socio."""
    ventas_local = _Decimal('0.00')
    ventas_santiago = _Decimal('0.00')
    ganancia_local = _Decimal('0.00')
    ganancia_santiago = _Decimal('0.00')
    conteo_local = 0
    conteo_santiago = 0
    conteo_divididas = 0

    for v in ventas or []:
        r = v.resumen_socio()
        ventas_local += r['monto_local']
        ventas_santiago += r['monto_santiago']
        ganancia_local += r['ganancia_local']
        ganancia_santiago += r['ganancia_santiago']
        if r['destino'] == 'DIVIDIDA':
            conteo_divididas += 1
            conteo_local += 1
            conteo_santiago += 1
        elif r['destino'] == 'SANTIAGO':
            conteo_santiago += 1
        else:
            conteo_local += 1

    abonos_local = _Decimal('0.00')
    abonos_santiago = _Decimal('0.00')
    for a in abonos or []:
        ra = a.resumen_socio()
        abonos_local += ra['monto_local']
        abonos_santiago += ra['monto_santiago']

    gastos_local = _Decimal('0.00')
    for g in gastos or []:
        gastos_local += _Decimal(str(g.monto or 0))

    creditos_local = _Decimal('0.00')
    creditos_santiago = _Decimal('0.00')
    for f in facturas_credito or []:
        df = calcular_distribucion_socio(
            f.monto_total or 0,
            getattr(f, 'costo_total', 0) or 0,
            getattr(f, 'destino_ganancia', 'LOCAL') or 'LOCAL',
            getattr(f, 'porcentaje_local', 100) if getattr(f, 'porcentaje_local', None) is not None else 100
        )
        creditos_local += df['monto_local']
        creditos_santiago += df['monto_santiago']

    ingresado_local = ventas_local + abonos_local
    ingresado_santiago = ventas_santiago + abonos_santiago
    ingresado_total = ingresado_local + ingresado_santiago
    utilidad_neta_local = ganancia_local - gastos_local
    utilidad_neta_santiago = ganancia_santiago

    return {
        'ventas_local': ventas_local,
        'ventas_santiago': ventas_santiago,
        'ventas_total': ventas_local + ventas_santiago,
        'ganancia_local': ganancia_local,
        'ganancia_santiago': ganancia_santiago,
        'ganancia_total': ganancia_local + ganancia_santiago,
        'abonos_local': abonos_local,
        'abonos_santiago': abonos_santiago,
        'abonos_total': abonos_local + abonos_santiago,
        'gastos_local': gastos_local,
        'utilidad_neta_local': utilidad_neta_local,
        'utilidad_neta_santiago': utilidad_neta_santiago,
        'ingresado_local': ingresado_local,
        'ingresado_santiago': ingresado_santiago,
        'ingresado_total': ingresado_total,
        'creditos_local': creditos_local,
        'creditos_santiago': creditos_santiago,
        'creditos_total': creditos_local + creditos_santiago,
        'conteo_local': conteo_local,
        'conteo_santiago': conteo_santiago,
        'conteo_divididas': conteo_divididas,
    }


class PendingDispatch(db.Model):
    __tablename__ = 'pending_dispatches'

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(db.String(100), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    receptor_nombre = db.Column(db.String(150), nullable=False, index=True)
    receptor_telefono = db.Column(db.String(50), nullable=True)
    receptor_documento = db.Column(db.String(50), nullable=True)
    estado = db.Column(db.String(30), nullable=False, default='PENDIENTE', index=True)  # PENDIENTE, PARCIAL, COMPLETADO, DEVUELTO
    destino_ganancia = db.Column(db.String(20), nullable=False, default='LOCAL', server_default='LOCAL')
    observacion = db.Column(db.Text, nullable=True)
    fecha_salida = db.Column(db.DateTime, default=obtener_hora_bogota)
    fecha_actualizacion = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', foreign_keys=[user_id], lazy=True)
    items = db.relationship('PendingDispatchItem', backref='dispatch', lazy=True, cascade='all, delete-orphan')
    auditorias = db.relationship('PendingDispatchAudit', backref='dispatch', lazy=True, cascade='all, delete-orphan')

    def __init__(self, **kwargs):
        super(PendingDispatch, self).__init__(**kwargs)

    @property
    def items_pendientes(self):
        return [it for it in (self.items or []) if it.estado_item == 'PENDIENTE']

    def recalcular_estado(self):
        estados = [it.estado_item for it in (self.items or [])]
        if not estados or all(e == 'PENDIENTE' for e in estados):
            self.estado = 'PENDIENTE'
        elif any(e == 'PENDIENTE' for e in estados):
            self.estado = 'PARCIAL'
        elif all(e == 'DEVUELTO' for e in estados):
            self.estado = 'DEVUELTO'
        else:
            self.estado = 'COMPLETADO'
        self.fecha_actualizacion = obtener_hora_bogota()


class PendingDispatchItem(db.Model):
    __tablename__ = 'pending_dispatch_items'

    id = db.Column(db.Integer, primary_key=True)
    dispatch_id = db.Column(db.Integer, db.ForeignKey('pending_dispatches.id', ondelete='CASCADE'), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id', ondelete='SET NULL'), nullable=True)
    variant_id = db.Column(db.Integer, db.ForeignKey('product_variants.id', ondelete='SET NULL'), nullable=True)
    combo_id = db.Column(db.Integer, db.ForeignKey('combos_regalo.id', ondelete='SET NULL'), nullable=True)
    es_combo = db.Column(db.Boolean, default=False, nullable=False)
    nombre_snapshot = db.Column(db.String(220), nullable=False)
    imei_snapshot = db.Column(db.String(100), nullable=True)
    cantidad = db.Column(db.Integer, nullable=False, default=1)
    precio_unitario_ref = db.Column(db.Numeric(12, 2), nullable=False, default=0.0)
    estado_item = db.Column(db.String(30), nullable=False, default='PENDIENTE', index=True)  # PENDIENTE, FACTURADO, MANEADO, CRUZADO, DEVUELTO
    sale_id = db.Column(db.Integer, db.ForeignKey('sales.id', ondelete='SET NULL'), nullable=True)
    maneo_id = db.Column(db.Integer, db.ForeignKey('maneos.id', ondelete='SET NULL'), nullable=True)
    factura_bodega_id = db.Column(db.Integer, db.ForeignKey('facturas_bodega.id', ondelete='SET NULL'), nullable=True)
    negocio_cruce = db.Column(db.String(200), nullable=True)
    valor_cruce = db.Column(db.Numeric(12, 2), nullable=True)
    observacion_cierre = db.Column(db.Text, nullable=True)
    fecha_cierre = db.Column(db.DateTime, nullable=True)
    cerrado_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)

    producto = db.relationship('Product', foreign_keys=[product_id], lazy=True)
    variante = db.relationship('ProductVariant', foreign_keys=[variant_id], lazy=True)
    combo = db.relationship('ComboRegalo', foreign_keys=[combo_id], lazy=True)
    cerrado_por = db.relationship('User', foreign_keys=[cerrado_por_id], lazy=True)

    def __init__(self, **kwargs):
        super(PendingDispatchItem, self).__init__(**kwargs)


class PendingDispatchAudit(db.Model):
    __tablename__ = 'pending_dispatch_audits'

    id = db.Column(db.Integer, primary_key=True)
    dispatch_id = db.Column(db.Integer, db.ForeignKey('pending_dispatches.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    accion = db.Column(db.String(60), nullable=False)
    branch_id = db.Column(db.String(100), nullable=False)
    detalle = db.Column(db.Text, nullable=True)
    fecha = db.Column(db.DateTime, default=obtener_hora_bogota)

    usuario = db.relationship('User', foreign_keys=[user_id], lazy=True)

    def __init__(self, **kwargs):
        super(PendingDispatchAudit, self).__init__(**kwargs)






