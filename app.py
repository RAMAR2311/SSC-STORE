import os
from dotenv import load_dotenv
load_dotenv()  # Carga variables desde .env (incluye OPENAI_API_KEY)
from flask import Flask, redirect, url_for
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFProtect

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
    app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    # Inicializar Extensiones
    db.init_app(app)
    Migrate(app, db)
    CSRFProtect(app)
    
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

    @app.context_processor
    def inject_legal_agreement():
        # Toggle para activar o pausar el bloqueo por falta de firma
        # En True: bloquea el sistema si aún no se ha firmado formalmente
        BLOQUEO_SIC_ACTIVO = True

        acuerdo = None
        try:
            from models import ZenicDataAgreementAudit
            acuerdo = ZenicDataAgreementAudit.query.filter_by(terms_version='v2026.1').first()
        except Exception:
            pass
        return {
            'acuerdo_sic_firmado': acuerdo is not None,
            'acuerdo_sic_data': acuerdo
        }

    @app.context_processor
    def inject_pago_servidor():
        """
        Lógica de control y vigencia de servidor Zenic para RED COVER COMUNICACIONES S.A.S.
        Modalidad: Anualidad Prepagada (2026-07-30 al 2027-07-30). Corte día 30.
        """
        from datetime import datetime, date, timedelta
        import os
        from itsdangerous import URLSafeTimedSerializer
        from models import obtener_hora_bogota, ServerPayment

        fecha_inicio_str = os.getenv("FECHA_INICIO_ANUALIDAD", "2026-07-30")
        fecha_fin_str = os.getenv("FECHA_FIN_ANUALIDAD", "2027-07-30")
        dia_corte = int(os.getenv("DIA_VENCIMIENTO_SERVIDOR", "30"))

        now_bogota = obtener_hora_bogota()
        hoy = now_bogota.date()

        f_inicio = datetime.strptime(fecha_inicio_str, "%Y-%m-%d").date()
        f_fin = datetime.strptime(fecha_fin_str, "%Y-%m-%d").date()

        # Generador de Token Criptográfico de Pago para renovación o confirmación
        secret_key = app.config.get('SECRET_KEY', 'zenic_server_sec_2026')
        s = URLSafeTimedSerializer(secret_key)
        periodo_actual = hoy.strftime("%Y-%m")
        token_pago = s.dumps({'periodo': periodo_actual, 'monto': 180000.0}, salt='pago-servidor-zenic')

        es_anualidad_activa = False
        estado = 'pagado'
        dias_restantes = 0
        mensaje_estado = 'Plan Anual Corporativo Activo (Paz y Salvo)'

        if hoy <= (f_fin - timedelta(days=8)):
            # Si hoy <= 2027-07-22: Paz y salvo anual total
            es_anualidad_activa = True
            estado = 'pagado'
            dias_restantes = (f_fin - hoy).days
            mensaje_estado = 'Plan Anual Corporativo Activo (Paz y Salvo)'
        elif (f_fin - timedelta(days=7)) <= hoy < f_fin:
            # Entre 2027-07-23 y 2027-07-29: Preventivo por vencer
            es_anualidad_activa = True
            estado = 'preventivo'
            dias_restantes = (f_fin - hoy).days
            mensaje_estado = f'Por Vencer Anualidad en {dias_restantes} días'
        elif hoy == f_fin:
            # El 2027-07-30: Vence hoy
            es_anualidad_activa = True
            estado = 'hoy'
            dias_restantes = 0
            mensaje_estado = '¡La Anualidad Vence Hoy!'
        else:
            # Posterior a 2027-07-30: Evaluar si ya tiene ServerPayment registrado
            ultimo_pago = None
            try:
                ultimo_pago = ServerPayment.query.filter_by(periodo_mes=periodo_actual, estado='PAGADO').first()
            except Exception:
                pass

            if ultimo_pago:
                estado = 'pagado'
                es_anualidad_activa = False
                mensaje_estado = f'Mensualidad {periodo_actual} Al Día'
            else:
                # Lógica de gabela de 5 días posterior al corte día 30
                dia_actual = hoy.day
                if dia_actual <= 5: # Primeros 5 días del mes de gracia
                    estado = 'gabela'
                    dias_gracia = 5 - dia_actual
                    mensaje_estado = f'Periodo de Gracia ({dias_gracia} días restantes)'
                else:
                    estado = 'vencido'
                    mensaje_estado = 'Servidor con Pago Pendiente'

        return {
            'servidor_estado': estado,
            'servidor_es_anualidad': es_anualidad_activa,
            'servidor_fecha_inicio': f_inicio.strftime("%d/%m/%Y"),
            'servidor_fecha_fin': f_fin.strftime("%d/%m/%Y"),
            'servidor_dias_restantes': dias_restantes,
            'servidor_mensaje': mensaje_estado,
            'servidor_token_pago': token_pago,
            'servidor_dia_corte': dia_corte
        }

    @app.template_filter('cop')
    def cop_filter(value):
        if value is None:
            return "0"
        try:
            # Formateo a moneda colombiana (separador de miles con coma, como pidió el usuario)
            return "{:,.0f}".format(float(value))
        except (ValueError, TypeError):
            return value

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
            "ALTER TABLE soporte_tecnico ADD COLUMN asesor_id INTEGER REFERENCES asesores(id) ON DELETE SET NULL;",
            "ALTER TABLE soporte_tecnico ADD COLUMN asesor_nombre VARCHAR(120);",
            "ALTER TABLE soporte_tecnico ADD COLUMN tipo_arreglo VARCHAR(120);",
            "ALTER TABLE soporte_tecnico ADD COLUMN fecha_entrega_estimada DATE;",
            "ALTER TABLE soporte_tecnico ADD COLUMN diagnostico TEXT;"
        ]
        for q in queries:
            try:
                db.session.execute(db.text(q))
                db.session.commit()
            except Exception:
                db.session.rollback()

        try:
            from models import CambioCelular, Tecnico, SoporteTecnico
            CambioCelular.__table__.create(db.engine, checkfirst=True)
            Tecnico.__table__.create(db.engine, checkfirst=True)
            SoporteTecnico.__table__.create(db.engine, checkfirst=True)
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
