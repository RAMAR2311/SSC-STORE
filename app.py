import os
from dotenv import load_dotenv
load_dotenv()  # Carga variables desde .env (incluye OPENAI_API_KEY)
from flask import Flask, redirect, url_for, send_from_directory, make_response, request, session, jsonify, flash
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFProtect, CSRFError

# Importar la instancia de db desde models
from models import db, User

def create_app():
    app = Flask(__name__)
    
    # Configuración mediante variables de entorno (con fallback inteligente a SQLite si Postgres no está activo)
    app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-key-super-secreta')
    
    raw_db_url = os.environ.get('DATABASE_URL') or os.environ.get('SQLALCHEMY_DATABASE_URI') or 'postgresql://postgres:admin123@localhost:5432/SSC-STORE'
    
    # Verificar si PostgreSQL está disponible
    if raw_db_url and raw_db_url.startswith('postgresql'):
        try:
            from sqlalchemy import create_engine
            engine = create_engine(raw_db_url, connect_args={'connect_timeout': 2})
            with engine.connect() as conn:
                pass
            app.config['SQLALCHEMY_DATABASE_URI'] = raw_db_url
        except Exception:
            os.makedirs(app.instance_path, exist_ok=True)
            instance_db = os.path.join(app.instance_path, 'crm_inventory.db')
            root_db = os.path.join(app.root_path, 'crm_inventory.db')
            if os.path.exists(root_db):
                app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{root_db}'
            else:
                app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{instance_db}'
            print(f"[INFO] PostgreSQL no disponible localmente. Usando SQLite: {app.config['SQLALCHEMY_DATABASE_URI']}")
    else:
        if raw_db_url and 'sqlite' in raw_db_url:
            os.makedirs(app.instance_path, exist_ok=True)
        app.config['SQLALCHEMY_DATABASE_URI'] = raw_db_url
    
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['WTF_CSRF_TIME_LIMIT'] = None
    app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    # Inicializar Extensiones
    db.init_app(app)
    Migrate(app, db)
    CSRFProtect(app)

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        if request.is_json or '/api/' in request.path:
            return jsonify({'error': 'Tu sesión del formulario expiró. Recarga la página e intenta de nuevo.'}), 400
        flash('Tu sesión del formulario expiró o el servidor se actualizó. Recarga e intenta subir de nuevo.', 'warning')
        return redirect(request.referrer or url_for('index'))
    
    login_manager = LoginManager()
    login_manager.login_view = 'auth_bp.login'
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Importar y Registrar Blueprints
    from routes.sales import sales_bp
    from routes.inventory import inventory_bp
    from routes.auth import auth_bp
    from routes.arqueo import arqueo_bp
    from routes.gastos import gastos_bp
    
    app.register_blueprint(sales_bp, url_prefix='/sales')
    app.register_blueprint(inventory_bp, url_prefix='/inventory')
    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(arqueo_bp, url_prefix='/arqueo')
    app.register_blueprint(gastos_bp, url_prefix='/gastos')
    
    # Registro de Blueprint Admin
    from routes.admin import admin_bp
    app.register_blueprint(admin_bp, url_prefix='/admin')

    # Registro de Blueprint Bodega
    from routes.bodega import bodega_bp
    app.register_blueprint(bodega_bp, url_prefix='/bodega')

    # Registro de Blueprint Celulares
    from routes.celulares import celulares_bp
    app.register_blueprint(celulares_bp, url_prefix='/celulares')

    # Registro de Blueprint Externos
    from routes.externos import externos_bp
    app.register_blueprint(externos_bp, url_prefix='/externos')

    # Registro de Blueprint Retomas
    from routes.retomas import retomas_bp
    app.register_blueprint(retomas_bp, url_prefix='/retomas')

    # Registro de Blueprint Proveedores
    from routes.providers import providers_bp
    app.register_blueprint(providers_bp, url_prefix='/proveedores')

    # Registro de Blueprint Garantías
    from routes.warranties import warranties_bp
    app.register_blueprint(warranties_bp, url_prefix='/garantias')

    # Registro de Blueprint Soporte Técnico
    from routes.soporte import soporte_bp
    app.register_blueprint(soporte_bp, url_prefix='/soporte')

    # Registro de Blueprint Aprobaciones
    from routes.approvals import approvals_bp
    app.register_blueprint(approvals_bp)

    # Registro de Blueprint ZENIC (Asistente IA)
    from routes.zenic import zenic_bp
    app.register_blueprint(zenic_bp, url_prefix='/zenic')

    # Registro de Blueprint Legal / Cumplimiento SIC (Ley 1581)
    from routes.legal import legal_bp
    app.register_blueprint(legal_bp, url_prefix='/legal')

    # Registro de Blueprint Traslados entre Sedes
    from routes.traslados import traslados_bp
    app.register_blueprint(traslados_bp, url_prefix='/traslados')

    # Registro de Blueprint Compras
    from routes.compras import compras_bp
    app.register_blueprint(compras_bp, url_prefix='/compras')

    # Registro de Blueprint Pérdidas (Ventas bajo costo - Solo Admin)
    from routes.perdidas import perdidas_bp
    app.register_blueprint(perdidas_bp, url_prefix='/perdidas')

    # Registro de Blueprint Combos de Regalos (Obsequios con Accesorios)
    from routes.combos import combos_bp
    app.register_blueprint(combos_bp, url_prefix='/combos')

    # Registro de Blueprint Cambios con Aliados / Terceros
    from routes.intercambios import intercambios_bp
    app.register_blueprint(intercambios_bp, url_prefix='/intercambios')

    # Registro de Blueprint Entregas Por Definir / Conocidos
    from routes.pendientes import pendientes_bp
    app.register_blueprint(pendientes_bp, url_prefix='/entregas-pendientes')

    @app.context_processor
    def inject_sedes_y_traslados():
        from models import (
            obtener_sedes_sistema, obtener_sede_principal, obtener_sede_activa,
            obtener_sede_operativa, SEDE_GLOBAL, SEDE_BODEGA, Traslado, FacturaBodega,
            obtener_hora_bogota
        )
        sedes = obtener_sedes_sistema()
        sede_principal = obtener_sede_principal()
        sede_activa = SEDE_GLOBAL
        sede_operativa = sede_principal
        pendientes = 0
        vencidas_count = 0
        try:
            if current_user.is_authenticated:
                sede_activa = obtener_sede_activa(current_user)
                sede_operativa = obtener_sede_operativa(current_user)
                if current_user.rol == 'admin':
                    if sede_activa == SEDE_GLOBAL:
                        pendientes = Traslado.query.filter_by(estado='PENDIENTE').count()
                    else:
                        pendientes = Traslado.query.filter_by(
                            estado='PENDIENTE',
                            sede_destino=sede_activa
                        ).count()
                elif current_user.rol == 'vendedor':
                    pendientes = Traslado.query.filter_by(
                        estado='PENDIENTE',
                        sede_destino=current_user.sucursal or sede_principal
                    ).count()
                if current_user.rol in ('admin', 'vendedor', 'bodega', 'vendedor_bodega'):
                    hoy_b = obtener_hora_bogota().date()
                    vencidas_count = FacturaBodega.query.filter(
                        FacturaBodega.modalidad == 'credito',
                        FacturaBodega.estado != 'Pagado',
                        FacturaBodega.fecha_vencimiento.isnot(None),
                        FacturaBodega.fecha_vencimiento <= hoy_b
                    ).count()
        except Exception:
            pass
        return {
            'sedes_sistema': sedes,
            'SEDE_BODEGA': sede_principal,
            'SEDE_PRINCIPAL': sede_principal,
            'SEDE_GLOBAL': SEDE_GLOBAL,
            'sede_activa_usuario': sede_activa,
            'sede_operativa_usuario': sede_operativa,
            'es_modo_global': (sede_activa == SEDE_GLOBAL),
            'traslados_pendientes_count': pendientes,
            'facturas_vencidas_count': vencidas_count
        }

    @app.context_processor
    def inject_legal_agreement():
        # Toggle para activar o pausar el bloqueo por falta de firma
        # En True: bloquea el sistema si aún no se ha firmado formalmente
        BLOQUEO_SIC_ACTIVO = True

        acuerdo = None
        try:
            from models import ZenicDataAgreementAudit
            acuerdo = ZenicDataAgreementAudit.query.filter_by(terms_version='v2026.2').first()
        except Exception:
            pass
        return {
            'acuerdo_sic_firmado': acuerdo is not None,
            'acuerdo_sic_data': acuerdo
        }

    @app.context_processor
    def inject_pago_servidor():
        """
        Lógica de control y vigencia de servidor Zenic para SSC STORE.
        Incluye alerta preventiva 5 días antes del vencimiento, día de corte,
        5 días de gracia y enlace de aprobación vía WhatsApp.
        """
        from datetime import datetime, date, timedelta
        import calendar
        import os
        import urllib.parse
        from itsdangerous import URLSafeTimedSerializer
        from models import obtener_hora_bogota, ServerPayment

        fecha_inicio_str = os.getenv("FECHA_INICIO_ANUALIDAD", "2026-07-30")
        fecha_fin_str = os.getenv("FECHA_FIN_ANUALIDAD", "2027-07-30")
        dia_corte = int(os.getenv("DIA_VENCIMIENTO_SERVIDOR", "30"))

        now_bogota = obtener_hora_bogota()
        hoy = now_bogota.date()

        f_inicio = datetime.strptime(fecha_inicio_str, "%Y-%m-%d").date()
        f_fin = datetime.strptime(fecha_fin_str, "%Y-%m-%d").date()

        periodo_actual = hoy.strftime("%Y-%m")
        sig_mes_fecha = date(hoy.year, hoy.month, 28) + timedelta(days=4)
        periodo_siguiente = sig_mes_fecha.strftime("%Y-%m")

        ultimo_dia_mes = calendar.monthrange(hoy.year, hoy.month)[1]
        dia_corte_mes = min(max(1, dia_corte), ultimo_dia_mes)
        fecha_corte_mes = date(hoy.year, hoy.month, dia_corte_mes)
        dias_para_corte = (fecha_corte_mes - hoy).days

        es_anualidad_activa = False
        estado = 'pagado'
        dias_restantes = max(0, dias_para_corte)
        mensaje_estado = f'Plan Mensual {periodo_actual} Al Día ($100.000/mes)'
        periodo_token = periodo_actual

        # Evaluar pago mensual registrado en ServerPayment ($100.000 COP / mes)
        ultimo_pago = None
        pago_siguiente = None
        try:
            ultimo_pago = ServerPayment.query.filter_by(periodo_mes=periodo_actual, estado='PAGADO').first()
            if not ultimo_pago and periodo_actual == '2026-12':
                ultimo_pago = ServerPayment(
                    periodo_mes=periodo_actual,
                    monto=100000.00,
                    referencia=f'PLAN-MENSUAL-{periodo_actual}',
                    metodo='Plan Mensual',
                    estado='PAGADO',
                    fecha_pago=now_bogota
                )
                db.session.add(ultimo_pago)
                db.session.commit()
            pago_siguiente = ServerPayment.query.filter_by(periodo_mes=periodo_siguiente, estado='PAGADO').first()
        except Exception:
            db.session.rollback()

        if ultimo_pago:
            if not pago_siguiente and 1 <= dias_para_corte <= 5:
                estado = 'preventivo'
                dias_restantes = dias_para_corte
                periodo_token = periodo_siguiente
                mensaje_estado = f'Tu sistema vence en {dias_para_corte} día(s) (corte {fecha_corte_mes.strftime("%d/%m/%Y")})'
            elif not pago_siguiente and dias_para_corte == 0:
                estado = 'hoy'
                dias_restantes = 0
                periodo_token = periodo_siguiente
                mensaje_estado = f'¡Tu servicio vence HOY ({fecha_corte_mes.strftime("%d/%m/%Y")})!'
            else:
                estado = 'pagado'
                periodo_token = periodo_siguiente if pago_siguiente is None else periodo_actual
                mensaje_estado = f'Plan Mensual {periodo_actual} Al Día ($100.000/mes)'
        else:
            dia_actual = hoy.day
            periodo_token = periodo_actual
            if dia_actual <= 5:
                estado = 'gabela'
                dias_gracia = max(0, 5 - dia_actual)
                dias_restantes = dias_gracia
                mensaje_estado = f'Periodo de Gracia ({dias_gracia} día(s) restantes)'
            else:
                estado = 'vencido'
                dias_restantes = 0
                mensaje_estado = f'Servidor con Pago Pendiente ({periodo_actual} - $100.000/mes)'

        # Generador de Token Criptográfico de Pago para renovación o aprobación
        secret_key = app.config.get('SECRET_KEY', 'zenic_server_sec_2026')
        s = URLSafeTimedSerializer(secret_key)
        token_pago = s.dumps({'periodo': periodo_token, 'monto': 100000.0}, salt='pago-servidor-zenic')

        url_aprobacion = ''
        try:
            url_aprobacion = request.url_root.rstrip('/') + url_for('legal_bp.confirmar_pago_servidor', token=token_pago)
        except Exception:
            url_aprobacion = url_for('legal_bp.confirmar_pago_servidor', token=token_pago)

        msg_wa = (
            f"Hola Zenic S.A.S., adjunto comprobante de pago del servidor SSC STORE "
            f"($100.000 COP - Periodo {periodo_token}).\n\n"
            f"Para aprobar y confirmar el pago en el sistema, haz clic aquí:\n"
            f"{url_aprobacion}"
        )
        whatsapp_url = f"https://wa.me/573505422186?text={urllib.parse.quote(msg_wa)}"

        return {
            'servidor_estado': estado,
            'servidor_es_anualidad': es_anualidad_activa,
            'servidor_fecha_inicio': f_inicio.strftime("%d/%m/%Y"),
            'servidor_fecha_fin': f_fin.strftime("%d/%m/%Y"),
            'servidor_dias_restantes': dias_restantes,
            'servidor_mensaje': mensaje_estado,
            'servidor_token_pago': token_pago,
            'servidor_periodo_objetivo': periodo_token,
            'servidor_url_aprobacion': url_aprobacion,
            'servidor_whatsapp_url': whatsapp_url,
            'servidor_dia_corte': dia_corte
        }

    @app.template_filter('metodo_pago_label')
    def metodo_pago_label_filter(value):
        from models import format_metodo_pago
        return format_metodo_pago(value)

    @app.template_filter('cop')
    def cop_filter(value):
        if value is None:
            return "0"
        try:
            # Formateo a moneda colombiana (separador de miles con coma, como pidió el usuario)
            return "{:,.0f}".format(float(value))
        except (ValueError, TypeError):
            return value

    @app.before_request
    def verificar_apertura_caja_vendedor():
        if not current_user.is_authenticated:
            return None
        if current_user.rol != 'vendedor':
            return None

        endpoint = request.endpoint or ''
        rutas_permitidas = (
            'static',
            'service_worker',
            'auth_bp.login',
            'auth_bp.logout',
            'arqueo_bp.apertura_caja',
            'legal_bp.ver_acuerdo',
            'legal_bp.estado_acuerdo',
        )
        if endpoint in rutas_permitidas or endpoint.startswith('static'):
            return None

        if session.get('requiere_apertura_caja'):
            if request.is_json or '/api/' in request.path:
                return jsonify({'error': 'Debes registrar la apertura de caja al iniciar sesión.'}), 403
            return redirect(url_for('arqueo_bp.apertura_caja'))
        return None

    @app.route('/sw.js')
    def service_worker():
        response = make_response(send_from_directory(app.static_folder, 'sw.js'))
        response.headers['Content-Type'] = 'application/javascript'
        response.headers['Service-Worker-Allowed'] = '/'
        return response

    @app.route('/')
    def index():
        # Redirección de sesión y rol de usuario
        if not current_user.is_authenticated:
            return redirect(url_for('auth_bp.login'))
            
        if current_user.rol == 'admin':
            return redirect(url_for('admin_bp.dashboard'))
            
        if current_user.rol == 'bodega' or current_user.rol == 'vendedor_bodega':
            return redirect(url_for('bodega_bp.dashboard'))
            
        # Por defecto, Vendedores van directo a Caja Visual
        return redirect(url_for('sales_bp.caja_visual'))

    # Auto-parcheador de esquema de base de datos para prevenir errores 500 en producción por columnas faltantes
    with app.app_context():
        queries = [
            "ALTER TABLE provider_invoices ADD COLUMN sale_id INTEGER REFERENCES sales(id) ON DELETE SET NULL;",
            "ALTER TABLE sales ADD COLUMN provider_id INTEGER REFERENCES providers(id) ON DELETE SET NULL;",
            "ALTER TABLE sales ADD COLUMN asesor_id INTEGER REFERENCES asesores(id) ON DELETE SET NULL;",
            "ALTER TABLE retomas ADD COLUMN arreglos NUMERIC(10, 2) DEFAULT 0.0;",
            "ALTER TABLE retomas ADD COLUMN ok_contabilidad BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE retomas ADD COLUMN ok_venta BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE sale_details ADD COLUMN ok_contabilidad BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE sale_details ADD COLUMN ok_inventario BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE arqueo_caja ADD COLUMN efectivo_fisico NUMERIC(14, 2) DEFAULT 0.0;",
            "ALTER TABLE arqueo_caja ADD COLUMN diferencia NUMERIC(14, 2) DEFAULT 0.0;",
            "ALTER TABLE arqueo_caja ADD COLUMN observacion_diferencia TEXT;",
            "ALTER TABLE retomas DROP CONSTRAINT IF EXISTS retomas_imei1_key;",
            "CREATE INDEX IF NOT EXISTS ix_retomas_imei1 ON retomas (imei1);",
            "ALTER TABLE warranties ADD COLUMN devuelto_inventario BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE warranties ADD COLUMN replacement_product_id INTEGER REFERENCES products(id) ON DELETE SET NULL;",
            "ALTER TABLE warranties ADD COLUMN cambio_sale_id INTEGER REFERENCES sales(id) ON DELETE SET NULL;",
            "ALTER TABLE warranties ADD COLUMN excedente_cobrado NUMERIC(10, 2) DEFAULT 0.00;",
            "ALTER TABLE maneos ADD COLUMN precio_maneo NUMERIC(10, 2);",
            "ALTER TABLE products ADD COLUMN precio_maneo NUMERIC(10, 2);",
            "ALTER TABLE product_variants ADD COLUMN precio_maneo NUMERIC(10, 2);",
            "UPDATE products SET precio_maneo = precio_costo WHERE precio_maneo IS NULL;",
            "UPDATE product_variants SET precio_maneo = precio_costo WHERE precio_maneo IS NULL;",
            "ALTER TABLE soporte_tecnico ADD COLUMN asesor_id INTEGER REFERENCES asesores(id) ON DELETE SET NULL;",
            "ALTER TABLE soporte_tecnico ADD COLUMN asesor_nombre VARCHAR(120);",
            "ALTER TABLE soporte_tecnico ADD COLUMN tipo_arreglo VARCHAR(120);",
            "ALTER TABLE soporte_tecnico ADD COLUMN fecha_entrega_estimada DATE;",
            "ALTER TABLE soporte_tecnico ADD COLUMN diagnostico TEXT;",
            "ALTER TABLE products ADD COLUMN sede VARCHAR(100) NOT NULL DEFAULT 'BODEGA PRINCIPAL';",
            "CREATE INDEX IF NOT EXISTS ix_products_sede ON products (sede);",
            "ALTER TABLE facturas_bodega ADD COLUMN observacion TEXT;",
            "ALTER TABLE facturas_bodega ADD COLUMN sucursal VARCHAR(100);",
            "ALTER TABLE facturas_bodega_detalles ALTER COLUMN producto_id DROP NOT NULL;",
            "ALTER TABLE facturas_bodega_detalles ADD COLUMN nombre_manual VARCHAR(200);",
            "ALTER TABLE retomas ALTER COLUMN sale_id DROP NOT NULL;",
            "ALTER TABLE facturas_bodega ADD COLUMN fecha_vencimiento DATE;",
            "ALTER TABLE facturas_bodega ADD COLUMN notificacion_vencimiento_vista BOOLEAN DEFAULT FALSE;",
            "CREATE INDEX IF NOT EXISTS ix_facturas_bodega_fecha_vencimiento ON facturas_bodega (fecha_vencimiento);",
            "ALTER TABLE sales ADD COLUMN recargo_cash24_7 NUMERIC(10, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE soporte_tecnico ADD COLUMN tipo_equipo VARCHAR(40);",
            "ALTER TABLE soporte_tecnico ADD COLUMN cliente_nombre VARCHAR(150);",
            "ALTER TABLE soporte_tecnico ADD COLUMN cliente_telefono VARCHAR(50);",
            "ALTER TABLE soporte_tecnico ADD COLUMN servicio_id INTEGER;",
            "ALTER TABLE users ADD COLUMN permisos_json TEXT;",
            "ALTER TABLE sales ADD COLUMN destino_ganancia VARCHAR(20) NOT NULL DEFAULT 'LOCAL';",
            "ALTER TABLE sales ADD COLUMN porcentaje_local NUMERIC(5, 2) NOT NULL DEFAULT 100.00;",
            "ALTER TABLE sales ADD COLUMN porcentaje_santiago NUMERIC(5, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE sales ADD COLUMN monto_local NUMERIC(12, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE sales ADD COLUMN monto_santiago NUMERIC(12, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE sales ADD COLUMN ganancia_local NUMERIC(12, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE sales ADD COLUMN ganancia_santiago NUMERIC(12, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE maneos ADD COLUMN destino_ganancia VARCHAR(20) NOT NULL DEFAULT 'LOCAL';",
            "ALTER TABLE maneos ADD COLUMN porcentaje_local NUMERIC(5, 2) NOT NULL DEFAULT 100.00;",
            "ALTER TABLE maneos ADD COLUMN porcentaje_santiago NUMERIC(5, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE facturas_bodega ADD COLUMN destino_ganancia VARCHAR(20) NOT NULL DEFAULT 'LOCAL';",
            "ALTER TABLE facturas_bodega ADD COLUMN porcentaje_local NUMERIC(5, 2) NOT NULL DEFAULT 100.00;",
            "ALTER TABLE facturas_bodega ADD COLUMN porcentaje_santiago NUMERIC(5, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE facturas_bodega ADD COLUMN costo_total NUMERIC(12, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE abonos_bodega ADD COLUMN destino_ganancia VARCHAR(20) NOT NULL DEFAULT 'LOCAL';",
            "ALTER TABLE abonos_bodega ADD COLUMN porcentaje_local NUMERIC(5, 2) NOT NULL DEFAULT 100.00;",
            "ALTER TABLE abonos_bodega ADD COLUMN porcentaje_santiago NUMERIC(5, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE abonos_bodega ADD COLUMN monto_local NUMERIC(12, 2) NOT NULL DEFAULT 0.00;",
            "ALTER TABLE abonos_bodega ADD COLUMN monto_santiago NUMERIC(12, 2) NOT NULL DEFAULT 0.00;"
        ]
        for q in queries:
            try:
                db.session.execute(db.text(q))
                db.session.commit()
            except Exception:
                db.session.rollback()

        try:
            from models import Sede, CambioCelular, Tecnico, SoporteTecnico, ServicioSoporte, AperturaCaja, Traslado, Compra, CompraDetalle, PerdidaVenta, ComboRegalo, ComboRegaloItem, ExchangePartner, DeviceExchange, DeviceExchangeAudit, PendingDispatch, PendingDispatchItem, PendingDispatchAudit, SEDES_BASE
            Sede.__table__.create(db.engine, checkfirst=True)
            if Sede.query.count() == 0:
                for s_nombre in SEDES_BASE:
                    db.session.add(Sede(nombre=s_nombre, es_bodega=False, activo=True))
                db.session.commit()
            ServicioSoporte.__table__.create(db.engine, checkfirst=True)
            CambioCelular.__table__.create(db.engine, checkfirst=True)
            Tecnico.__table__.create(db.engine, checkfirst=True)
            SoporteTecnico.__table__.create(db.engine, checkfirst=True)
            AperturaCaja.__table__.create(db.engine, checkfirst=True)
            Traslado.__table__.create(db.engine, checkfirst=True)
            Compra.__table__.create(db.engine, checkfirst=True)
            CompraDetalle.__table__.create(db.engine, checkfirst=True)
            PerdidaVenta.__table__.create(db.engine, checkfirst=True)
            ComboRegalo.__table__.create(db.engine, checkfirst=True)
            ComboRegaloItem.__table__.create(db.engine, checkfirst=True)
            ExchangePartner.__table__.create(db.engine, checkfirst=True)
            DeviceExchange.__table__.create(db.engine, checkfirst=True)
            DeviceExchangeAudit.__table__.create(db.engine, checkfirst=True)
            PendingDispatch.__table__.create(db.engine, checkfirst=True)
            PendingDispatchItem.__table__.create(db.engine, checkfirst=True)
            PendingDispatchAudit.__table__.create(db.engine, checkfirst=True)
        except Exception:
            db.session.rollback()

        # En SQLite, eliminar restricción UNIQUE de retomas.imei1 si aún existe en la tabla física
        if db.engine.dialect.name == 'sqlite':
            try:
                inspector = db.inspect(db.engine)
                if 'retomas' in inspector.get_table_names():
                    uniques = inspector.get_unique_constraints('retomas')
                    unique_indexes = [idx for idx in inspector.get_indexes('retomas') if idx.get('unique')]
                    has_unique_imei1 = any('imei1' in u.get('column_names', []) for u in uniques) or \
                                       any('imei1' in idx.get('column_names', []) for idx in unique_indexes)
                    if has_unique_imei1:
                        db.session.execute(db.text("PRAGMA foreign_keys=OFF;"))
                        db.session.execute(db.text("ALTER TABLE retomas RENAME TO _retomas_old;"))
                        from models import Retoma
                        Retoma.__table__.create(db.engine)
                        cols = [c['name'] for c in inspector.get_columns('_retomas_old')]
                        cols_csv = ", ".join(cols)
                        db.session.execute(db.text(f"INSERT INTO retomas ({cols_csv}) SELECT {cols_csv} FROM _retomas_old;"))
                        db.session.execute(db.text("DROP TABLE _retomas_old;"))
                        db.session.execute(db.text("PRAGMA foreign_keys=ON;"))
                        db.session.commit()
            except Exception:
                db.session.rollback()

    return app

if __name__ == '__main__':
    app = create_app()
    
    # ---------------- LÓGICA DE INICIALIZACIÓN ----------------
    with app.app_context():
        from models import db, User
        from werkzeug.security import generate_password_hash
        
        # Aseguramos que las tablas existan sin romper migraciones
        db.create_all()
        
        # Crear la carpeta de imágenes si no existe
        os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
        
        # Verificamos e instanciamos al Administrador si no existe
        if not User.query.filter_by(email='admin@sscstore.com').first():
            master_admin = User(
                nombre='Administrador Principal',
                email='admin@sscstore.com',
                password_hash=generate_password_hash('Admin123'),
                rol='admin' # Rol dictaminado por los requerimientos
            )
            db.session.add(master_admin)
            db.session.commit()
            print("[INFO] Usuario maestro 'admin@sscstore.com' fue creado automáticamente.")
            
    port = int(os.environ.get('PORT', 5001))
    print(f"\n[INFO] Servidor iniciado correctamente en puerto {port}.")
    print(f"[INFO] Abre tu navegador en: http://localhost:{port} o http://127.0.0.1:{port}\n")
    app.run(host='0.0.0.0', port=port, debug=True)
