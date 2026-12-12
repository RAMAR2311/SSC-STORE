import json
from flask import Blueprint, render_template, abort, request, redirect, url_for, flash, session
from flask_login import login_required, current_user
from models import (
    db, Product, ProductVariant, Sale, User, Maneo, SaleDetail, SalePayment,
    StockAdjustment, Expense, obtener_hora_bogota, Asesor, Vale, Sede,
    obtener_sedes_sistema, obtener_sede_activa, obtener_sede_operativa,
    obtener_sede_principal, SEDE_GLOBAL, PERMISOS_CATALOGO, PERMISOS_POR_ROL,
    normalizar_distribucion_socio, calcular_distribucion_socio, FacturaBodega, AbonoBodega,
    resumir_ingresos_por_socio
)
from sqlalchemy.sql import func
from werkzeug.security import generate_password_hash
from decorators import admin_required, permiso_required
from decimal import Decimal
from datetime import datetime, timedelta

admin_bp = Blueprint('admin_bp', __name__)

def _construir_permisos_json(rol, seleccionados):
    if rol == 'admin':
        return None
    sel_set = set(seleccionados or [])
    perm_dict = {p['key']: (p['key'] in sel_set) for p in PERMISOS_CATALOGO}
    return json.dumps(perm_dict)


@admin_bp.route('/vendedores', methods=['GET', 'POST'])
@login_required
@admin_required
def vendedores():
    if request.method == 'POST':
        nombre = request.form.get('nombre')
        email = request.form.get('email')
        telefono = request.form.get('telefono')
        password = request.form.get('password')
        rol = request.form.get('rol', 'vendedor')
        sucursal = request.form.get('sucursal') or ('GLOBAL' if rol == 'admin' else obtener_sede_principal())
        if rol != 'admin' and sucursal == 'GLOBAL':
            sucursal = obtener_sede_principal()
        has_perm_flag = request.form.get('permisos_configurados') == '1'
        permisos_sel = request.form.getlist('permisos[]')
        permisos_json = _construir_permisos_json(rol, permisos_sel) if has_perm_flag else None

        # Se previene registrar vendedores con un mismo email para preservar la unicidad de las credenciales de acceso
        if User.query.filter_by(email=email).first():
            flash('Acción Denegada: Ese correo ya le pertenece a otro usuario.', 'danger')
        else:
            try:
                # Se aplica un hash a la contraseña para evitar guardar texto plano, previniendo exposición en caso de brechas
                nuevo_usuario = User(
                    nombre=nombre.strip(),
                    email=email.strip(),
                    telefono=telefono.strip() if telefono else None,
                    password_hash=generate_password_hash(password),
                    rol=rol,
                    sucursal=sucursal,
                    permisos_json=permisos_json
                )
                db.session.add(nuevo_usuario)
                db.session.commit()
                flash(f"¡Usuario '{nombre}' registrado con rol '{rol}' exitosamente!", "success")
            except Exception as e:
                db.session.rollback()
                flash('Ocurrió un error en la base de datos al intentar registrar al usuario.', 'danger')
            
        return redirect(url_for('admin_bp.vendedores'))
        
    # Se pasa la lista para poblar la tabla HTML de gestión de personal
    # Mostramos todos los usuarios que no son eliminados
    lista_vendedores = User.query.filter(User.rol != 'eliminado').order_by(User.nombre).all()
    permisos_grupos = []
    seen_grupos = {}
    for p in PERMISOS_CATALOGO:
        g = p['grupo']
        if g not in seen_grupos:
            seen_grupos[g] = []
            permisos_grupos.append((g, seen_grupos[g]))
        seen_grupos[g].append(p)
    return render_template(
        'admin/vendedores.html',
        vendedores=lista_vendedores,
        permisos_catalogo=PERMISOS_CATALOGO,
        permisos_grupos=permisos_grupos,
        permisos_por_rol=PERMISOS_POR_ROL,
        sedes_sistema=obtener_sedes_sistema()
    )

@admin_bp.route('/vendedores/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_vendedor(id):
    usuario = User.query.get_or_404(id)
    if usuario.id == current_user.id:
        flash("No puedes eliminar tu propia cuenta.", "danger")
        return redirect(url_for('admin_bp.vendedores'))
        
    try:
        # En lugar de hacer un delete() duro que rompe las llaves foráneas (ventas, facturas), hacemos un soft delete
        usuario.rol = 'eliminado'
        usuario.email = f"eliminado_{usuario.id}_{usuario.email}"
        db.session.commit()
        flash(f"¡Usuario '{usuario.nombre}' eliminado exitosamente!", "success")
    except Exception as e:
        db.session.rollback()
        flash("Ocurrió un error al intentar eliminar el usuario.", "danger")
        
    return redirect(url_for('admin_bp.vendedores'))

@admin_bp.route('/vendedores/<int:id>/editar', methods=['POST'])
@login_required
@admin_required
def editar_vendedor(id):
    usuario = User.query.get_or_404(id)
        
    nombre = request.form.get('nombre')
    email = (request.form.get('email') or '').strip()
    telefono = request.form.get('telefono')
    rol = request.form.get('rol')
    sucursal = request.form.get('sucursal')
    password = request.form.get('password')
    
    if usuario.id == current_user.id and rol and rol != 'admin':
        flash("No puedes quitarte tus propios permisos de administrador.", "danger")
        return redirect(url_for('admin_bp.vendedores'))

    if email and email.lower() != (usuario.email or '').lower():
        duplicado_email = User.query.filter(db.func.lower(User.email) == email.lower(), User.id != usuario.id).first()
        if duplicado_email:
            flash(f"Acción Denegada: El correo '{email}' ya pertenece a otro usuario.", "danger")
            return redirect(url_for('admin_bp.vendedores'))
    
    try:
        if nombre:
            usuario.nombre = nombre.strip()
        if email:
            usuario.email = email
        if telefono is not None:
            usuario.telefono = telefono.strip()
        if rol:
            usuario.rol = rol
        if sucursal:
            usuario.sucursal = sucursal
        if usuario.rol != 'admin' and usuario.sucursal == 'GLOBAL':
            usuario.sucursal = obtener_sede_principal()
        if password and password.strip():
            usuario.password_hash = generate_password_hash(password)
        if request.form.get('permisos_configurados') == '1':
            rol_final = usuario.rol
            usuario.permisos_json = _construir_permisos_json(rol_final, request.form.getlist('permisos[]'))

        db.session.commit()
        flash(f"¡Usuario '{usuario.nombre}' actualizado exitosamente!", "success")
    except Exception as e:
        db.session.rollback()
        flash("Ocurrió un error al intentar actualizar el usuario.", "danger")
        
    return redirect(url_for('admin_bp.vendedores'))

def _reasignar_referencias_sede(nombre_origen, nombre_destino):
    from models import ArqueoCaja, AperturaCaja, SobranteLog, FacturaBodega, PerdidaVenta, Compra, ComboRegalo, Traslado
    User.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    Product.query.filter_by(sede=nombre_origen).update({'sede': nombre_destino})
    Expense.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    Sale.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    ArqueoCaja.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    AperturaCaja.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    SobranteLog.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    FacturaBodega.query.filter_by(sucursal=nombre_origen).update({'sucursal': nombre_destino})
    PerdidaVenta.query.filter_by(sede=nombre_origen).update({'sede': nombre_destino})
    Compra.query.filter_by(sede_destino=nombre_origen).update({'sede_destino': nombre_destino})
    ComboRegalo.query.filter_by(sede=nombre_origen).update({'sede': nombre_destino})
    Traslado.query.filter_by(sede_origen=nombre_origen).update({'sede_origen': nombre_destino})
    Traslado.query.filter_by(sede_destino=nombre_origen).update({'sede_destino': nombre_destino})


@admin_bp.route('/cambiar-sede', methods=['POST'])
@login_required
@admin_required
def cambiar_sede():
    sede_sel = (request.form.get('sede') or SEDE_GLOBAL).strip()
    next_url = (request.form.get('next') or '').strip()

    if sede_sel == SEDE_GLOBAL or sede_sel.upper() == 'GLOBAL':
        session['admin_sede_activa'] = SEDE_GLOBAL
        flash("Modo GLOBAL activado: puedes consultar y facturar de todas las sucursales.", "info")
    else:
        sede_obj = Sede.query.filter_by(nombre=sede_sel, activo=True).first()
        if not sede_obj:
            flash("La sucursal seleccionada no existe o está inactiva.", "warning")
        else:
            session['admin_sede_activa'] = sede_obj.nombre
            flash(f"Local activo cambiado a '{sede_obj.nombre}'.", "success")

    if next_url and next_url.startswith('/'):
        return redirect(next_url)

    dest = request.referrer or url_for('admin_bp.dashboard')
    if request.referrer:
        from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
        parsed = urlparse(request.referrer)
        q_params = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in ('sede', 'page')]
        dest = urlunparse(parsed._replace(query=urlencode(q_params)))
    return redirect(dest)


@admin_bp.route('/locales', methods=['GET', 'POST'])
@login_required
@admin_required
def locales():
    if request.method == 'POST':
        nombre = (request.form.get('nombre') or '').strip().upper()
        direccion = (request.form.get('direccion') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()

        if not nombre:
            flash("El nombre del local es obligatorio.", "danger")
            return redirect(url_for('admin_bp.locales'))

        existente = Sede.query.filter(db.func.upper(Sede.nombre) == nombre).first()
        if existente:
            flash(f"Ya existe un local registrado con el nombre '{nombre}'.", "warning")
            return redirect(url_for('admin_bp.locales'))

        try:
            nueva = Sede(
                nombre=nombre,
                direccion=direccion or None,
                telefono=telefono or None,
                es_bodega=False,
                activo=True
            )
            db.session.add(nueva)
            db.session.commit()
            flash(f"¡Local '{nombre}' creado exitosamente! Ya está disponible en todo el sistema.", "success")
        except Exception:
            db.session.rollback()
            flash("Ocurrió un error al crear el local.", "danger")

        return redirect(url_for('admin_bp.locales'))

    from models import ArqueoCaja, Traslado
    sedes = Sede.query.order_by(Sede.nombre.asc()).all()
    dependencias = {}
    for s in sedes:
        n_prod = Product.query.filter_by(sede=s.nombre).count()
        n_usr = User.query.filter(User.sucursal == s.nombre, User.rol != 'eliminado').count()
        n_ven = Sale.query.filter_by(sucursal=s.nombre).count()
        n_gas = Expense.query.filter_by(sucursal=s.nombre).count()
        n_arq = ArqueoCaja.query.filter_by(sucursal=s.nombre).count()
        n_tras = Traslado.query.filter((Traslado.sede_origen == s.nombre) | (Traslado.sede_destino == s.nombre)).count()
        dependencias[s.id] = {
            'productos': n_prod,
            'usuarios': n_usr,
            'ventas': n_ven,
            'gastos': n_gas,
            'arqueos': n_arq,
            'traslados': n_tras,
            'total': n_prod + n_usr + n_ven + n_gas + n_arq + n_tras
        }

    total_activas = sum(1 for s in sedes if s.activo)
    return render_template('admin/locales.html', sedes=sedes, dependencias=dependencias, total_activas=total_activas)

@admin_bp.route('/locales/<int:id>/editar', methods=['POST'])
@login_required
@admin_required
def editar_local(id):
    sede = Sede.query.get_or_404(id)
    nuevo_nombre = (request.form.get('nombre') or '').strip().upper()
    direccion = (request.form.get('direccion') or '').strip()
    telefono = (request.form.get('telefono') or '').strip()

    if not nuevo_nombre:
        flash("El nombre del local no puede estar vacío.", "danger")
        return redirect(url_for('admin_bp.locales'))

    duplicado = Sede.query.filter(db.func.upper(Sede.nombre) == nuevo_nombre, Sede.id != sede.id).first()
    if duplicado:
        flash(f"Ya existe otro local llamado '{nuevo_nombre}'.", "warning")
        return redirect(url_for('admin_bp.locales'))

    try:
        nombre_anterior = sede.nombre
        sede.nombre = nuevo_nombre
        sede.es_bodega = False
        sede.direccion = direccion or None
        sede.telefono = telefono or None

        if nombre_anterior != nuevo_nombre:
            _reasignar_referencias_sede(nombre_anterior, nuevo_nombre)
            if session.get('admin_sede_activa') == nombre_anterior:
                session['admin_sede_activa'] = nuevo_nombre

        db.session.commit()
        flash(f"¡Local '{sede.nombre}' actualizado exitosamente!", "success")
    except Exception:
        db.session.rollback()
        flash("Ocurrió un error al actualizar el local.", "danger")

    return redirect(url_for('admin_bp.locales'))

@admin_bp.route('/locales/<int:id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_local(id):
    sede = Sede.query.get_or_404(id)
    if sede.activo:
        otras_activas = Sede.query.filter(Sede.activo == True, Sede.id != sede.id).count()
        if otras_activas == 0:
            flash("Debe quedar al menos una sucursal activa en el sistema.", "warning")
            return redirect(url_for('admin_bp.locales'))

    try:
        sede.activo = not sede.activo
        if not sede.activo and session.get('admin_sede_activa') == sede.nombre:
            session['admin_sede_activa'] = SEDE_GLOBAL
        db.session.commit()
        estado = "activado" if sede.activo else "desactivado"
        flash(f"Local '{sede.nombre}' {estado} correctamente.", "info")
    except Exception:
        db.session.rollback()
        flash("Ocurrió un error al cambiar el estado del local.", "danger")

    return redirect(url_for('admin_bp.locales'))

@admin_bp.route('/locales/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_local(id):
    sede = Sede.query.get_or_404(id)
    otras_activas = Sede.query.filter(Sede.activo == True, Sede.id != sede.id).all()
    if not otras_activas:
        flash("No puedes eliminar la última sucursal activa. Crea o activa otra sucursal primero.", "warning")
        return redirect(url_for('admin_bp.locales'))

    sede_reemplazo = (request.form.get('sede_reemplazo') or '').strip()
    from models import ArqueoCaja, Traslado
    tiene_refs = (
        Product.query.filter_by(sede=sede.nombre).count() > 0 or
        User.query.filter(User.sucursal == sede.nombre, User.rol != 'eliminado').count() > 0 or
        Sale.query.filter_by(sucursal=sede.nombre).count() > 0 or
        Expense.query.filter_by(sucursal=sede.nombre).count() > 0 or
        ArqueoCaja.query.filter_by(sucursal=sede.nombre).count() > 0 or
        Traslado.query.filter((Traslado.sede_origen == sede.nombre) | (Traslado.sede_destino == sede.nombre)).count() > 0
    )

    if tiene_refs:
        destino_obj = Sede.query.filter(Sede.nombre == sede_reemplazo, Sede.id != sede.id).first()
        if not destino_obj:
            flash("Debes seleccionar una sucursal destino válida para reasignar el inventario y registros asociados.", "danger")
            return redirect(url_for('admin_bp.locales'))

    try:
        nombre_eliminado = sede.nombre
        if tiene_refs:
            _reasignar_referencias_sede(nombre_eliminado, sede_reemplazo)
        if session.get('admin_sede_activa') == nombre_eliminado:
            session['admin_sede_activa'] = SEDE_GLOBAL
        db.session.delete(sede)
        db.session.commit()
        if tiene_refs:
            flash(f"Sucursal '{nombre_eliminado}' eliminada y sus registros fueron reasignados a '{sede_reemplazo}'.", "success")
        else:
            flash(f"Sucursal '{nombre_eliminado}' eliminada permanentemente.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Ocurrió un error al eliminar la sucursal: {str(e)}", "danger")

    return redirect(url_for('admin_bp.locales'))

@admin_bp.route('/dashboard')
@login_required
@admin_required
def dashboard():
    # Se obtienen métricas clave para que el administrador tenga un resumen rápido de las operaciones del negocio
    total_productos = Product.query.count()
    productos_bajo_stock = Product.query.filter(Product.cantidad_stock <= 10).count()
    maneos_activos = Maneo.query.filter_by(estado='PENDIENTE').count()
    
    mes_filtro = request.args.get('mes')
    hoy = obtener_hora_bogota()

    fecha_limite_3m = hoy - timedelta(days=90)
    celulares_estancados_raw = Product.query.filter(
        Product.tipo_inventario == 'celulares',
        Product.cantidad_stock > 0,
        Product.fecha_creacion != None,
        Product.fecha_creacion <= fecha_limite_3m
    ).order_by(Product.fecha_creacion.asc()).all()

    celulares_estancados = []
    for c in celulares_estancados_raw:
        dias = (hoy - c.fecha_creacion).days if c.fecha_creacion else 0
        celulares_estancados.append({
            'id': c.id,
            'nombre': c.nombre,
            'marca': c.marca or '-',
            'modelo': c.modelo_celular or '-',
            'memoria': c.memoria or '-',
            'color': c.color or '-',
            'imei': c.imei or 'Sin IMEI',
            'inventario': c.inventario or 'Tienda',
            'fecha_creacion': c.fecha_creacion,
            'dias': dias,
            'precio_costo': float(c.precio_costo or 0),
            'precio_sugerido': float(c.precio_sugerido or 0)
        })
    celulares_estancados_count = len(celulares_estancados)
    
    import calendar
    modo_periodo = (request.args.get('modo_periodo') or 'mes').strip().lower()
    if modo_periodo not in ('dia', 'quincena', 'mes'):
        modo_periodo = 'mes'

    fecha_filtro = (request.args.get('fecha') or hoy.strftime('%Y-%m-%d')).strip()
    mes_filtro = (mes_filtro or hoy.strftime('%Y-%m')).strip()
    quincena_default = '1' if hoy.day <= 15 else '2'
    quincena_filtro = (request.args.get('quincena') or quincena_default).strip()
    if quincena_filtro not in ('1', '2'):
        quincena_filtro = quincena_default

    if modo_periodo == 'dia':
        try:
            f_dt = datetime.strptime(fecha_filtro, '%Y-%m-%d')
        except Exception:
            f_dt = hoy
            fecha_filtro = hoy.strftime('%Y-%m-%d')
        inicio_periodo = f_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        fin_periodo = inicio_periodo + timedelta(days=1)
        texto_periodo = f"Hoy ({f_dt.strftime('%d/%m/%Y')})" if f_dt.date() == hoy.date() else f"Día {f_dt.strftime('%d/%m/%Y')}"
    elif modo_periodo == 'quincena':
        try:
            año, mes = map(int, mes_filtro.split('-'))
        except Exception:
            año, mes = hoy.year, hoy.month
            mes_filtro = hoy.strftime('%Y-%m')
        ultimo_dia = calendar.monthrange(año, mes)[1]
        if quincena_filtro == '1':
            inicio_periodo = datetime(año, mes, 1, 0, 0, 0)
            fin_periodo = datetime(año, mes, 16, 0, 0, 0)
            if año == hoy.year and mes == hoy.month and hoy.day <= 15:
                texto_periodo = f"1ª Quincena (1 al {hoy.day} corrido)"
            else:
                texto_periodo = f"1ª Quincena (1 al 15/{mes:02d})"
        else:
            inicio_periodo = datetime(año, mes, 16, 0, 0, 0)
            fin_periodo = datetime(año, mes, ultimo_dia, 0, 0, 0) + timedelta(days=1)
            if año == hoy.year and mes == hoy.month and hoy.day >= 16:
                texto_periodo = f"2ª Quincena (16 al {hoy.day} corrido)"
            else:
                texto_periodo = f"2ª Quincena (16 al {ultimo_dia}/{mes:02d})"
    else:
        try:
            año, mes = map(int, mes_filtro.split('-'))
            inicio_periodo = datetime(año, mes, 1, 0, 0, 0)
            if mes == 12:
                fin_periodo = datetime(año + 1, 1, 1, 0, 0, 0)
            else:
                fin_periodo = datetime(año, mes + 1, 1, 0, 0, 0)
            texto_periodo = "Mes Actual" if (año == hoy.year and mes == hoy.month) else f"Mes {mes_filtro}"
        except Exception:
            inicio_periodo = hoy.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            fin_periodo = hoy.replace(year=hoy.year + 1, month=1, day=1) if hoy.month == 12 else hoy.replace(month=hoy.month + 1, day=1)
            mes_filtro = hoy.strftime('%Y-%m')
            texto_periodo = "Mes Actual"
    
    from models import Provider, Warranty, PriceApproval
    from sqlalchemy.orm import joinedload

    socio_filtro = (request.args.get('socio') or 'TODOS').strip().upper()
    if socio_filtro not in ('TODOS', 'LOCAL', 'SANTIAGO'):
        socio_filtro = 'TODOS'

    sede_activa = obtener_sede_activa(current_user)
    q_ventas = Sale.query.options(
        joinedload(Sale.detalles).joinedload(SaleDetail.producto),
        joinedload(Sale.detalles).joinedload(SaleDetail.variante)
    ).filter(Sale.fecha_venta >= inicio_periodo, Sale.fecha_venta < fin_periodo)
    if sede_activa != SEDE_GLOBAL:
        q_ventas = q_ventas.filter(Sale.sucursal == sede_activa)
    ventas_periodo = q_ventas.all()

    q_abonos = AbonoBodega.query.options(joinedload(AbonoBodega.factura)).filter(
        AbonoBodega.fecha_abono >= inicio_periodo, AbonoBodega.fecha_abono < fin_periodo
    )
    abonos_periodo = q_abonos.all()

    q_gastos = Expense.query.filter(
        Expense.fecha_gasto >= inicio_periodo, Expense.fecha_gasto < fin_periodo
    )
    if sede_activa != SEDE_GLOBAL:
        q_gastos = q_gastos.filter(Expense.sucursal == sede_activa)
    gastos_periodo = q_gastos.all()

    q_cred = FacturaBodega.query.filter(
        FacturaBodega.modalidad == 'credito',
        FacturaBodega.fecha_subida >= inicio_periodo,
        FacturaBodega.fecha_subida < fin_periodo
    )
    if sede_activa != SEDE_GLOBAL:
        q_cred = q_cred.filter(FacturaBodega.sucursal == sede_activa)
    creditos_periodo = q_cred.all()

    resumen_socio = resumir_ingresos_por_socio(
        ventas_periodo,
        abonos=abonos_periodo,
        gastos=gastos_periodo,
        facturas_credito=creditos_periodo
    )

    if socio_filtro == 'LOCAL':
        total_ventas = float(resumen_socio['ingresado_local'])
        conteo_ventas = resumen_socio['conteo_local']
    elif socio_filtro == 'SANTIAGO':
        total_ventas = float(resumen_socio['ingresado_santiago'])
        conteo_ventas = resumen_socio['conteo_santiago']
    else:
        total_ventas = float(resumen_socio['ingresado_total'])
        conteo_ventas = len(ventas_periodo)

    proveedores_activos = Provider.query.count()
    garantias_pendientes = Warranty.query.filter_by(resolution='Pendiente').count()
    aprobaciones_pendientes = PriceApproval.query.filter_by(estado='pendiente').count()

    return render_template('admin/dashboard.html', 
                           total_productos=total_productos,
                           productos_bajo_stock=productos_bajo_stock,
                           celulares_estancados=celulares_estancados,
                           celulares_estancados_count=celulares_estancados_count,
                           total_ventas=total_ventas,
                           conteo_ventas=conteo_ventas,
                           mes_filtro=mes_filtro,
                           modo_periodo=modo_periodo,
                           fecha_filtro=fecha_filtro,
                           quincena_filtro=quincena_filtro,
                           fecha_inicio_str=inicio_periodo.strftime('%Y-%m-%d'),
                           fecha_fin_str=(fin_periodo - timedelta(days=1)).strftime('%Y-%m-%d'),
                           texto_periodo=texto_periodo,
                           socio_filtro=socio_filtro,
                           resumen_socio=resumen_socio,
                           maneos_activos=maneos_activos,
                           proveedores_activos=proveedores_activos,
                           garantias_pendientes=garantias_pendientes,
                           aprobaciones_pendientes=aprobaciones_pendientes)

@admin_bp.route('/aprobaciones')
@login_required
@admin_required
def aprobaciones():
    from models import PriceApproval
    from flask import request
    
    page = request.args.get('page', 1, type=int)
    paginated_lista = PriceApproval.query.order_by(PriceApproval.fecha_solicitud.desc()).paginate(page=page, per_page=25, error_out=False)
    return render_template('admin/aprobaciones.html', aprobaciones=paginated_lista)
@admin_bp.route('/maneos')
@login_required
@permiso_required('maneos')
def maneos():
    lista_maneos = Maneo.query.order_by(Maneo.fecha_prestamo.desc()).all()
    # Priorizar PENDIENTE temporalmente
    lista_maneos.sort(key=lambda m: 0 if m.estado == 'PENDIENTE' else 1)
    
    # Obtener productos activos con stock > 0 para el selector rápido de préstamos
    productos = Product.query.filter(Product.cantidad_stock > 0).order_by(Product.tipo_inventario.desc(), Product.nombre).all()
    locales_vecinos_recientes = []
    vistos_lv = set()
    for m in lista_maneos:
        lv = (m.local_vecino or '').strip()
        if lv and lv.lower() not in vistos_lv:
            vistos_lv.add(lv.lower())
            locales_vecinos_recientes.append(lv)
        if len(locales_vecinos_recientes) >= 12:
            break
    from models import ComboRegalo
    combos_activos = ComboRegalo.query.filter_by(activo=True).order_by(ComboRegalo.nombre).all()
    return render_template('admin/maneos.html', maneos=lista_maneos, productos=productos, locales_vecinos_recientes=locales_vecinos_recientes, combos_activos=combos_activos)


@admin_bp.route('/maneos/buscar-productos', methods=['GET'])
@login_required
@permiso_required('maneos')
def maneos_buscar_productos():
    from flask import jsonify
    from sqlalchemy import or_
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify([])

    term = f"%{q}%"
    prods = Product.query.filter(
        or_(
            Product.cantidad_stock > 0,
            Product.variantes.any(ProductVariant.cantidad_stock > 0)
        ),
        or_(
            Product.imei.ilike(term),
            Product.imei2.ilike(term),
            Product.sku.ilike(term),
            Product.nombre.ilike(term),
            Product.modelo_celular.ilike(term),
            Product.variantes.any(ProductVariant.nombre_variante.ilike(term))
        )
    ).order_by(Product.fecha_creacion.desc()).limit(15).all()

    return jsonify([
        {
            'id': p.id,
            'nombre': p.nombre,
            'codigo': p.imei or p.sku,
            'sku': p.sku,
            'imei': p.imei or '',
            'imei2': p.imei2 or '',
            'sede': p.sede or '',
            'stock': p.total_stock,
            'precio_maneo': float(p.obtener_precio_maneo() or 0),
            'tipo_inventario': p.tipo_inventario
        }
        for p in prods
    ])

@admin_bp.route('/maneos/prestar', methods=['POST'])
@login_required
@permiso_required('maneos')
def maneos_prestar():
    sku = request.form.get('sku', '').strip()
    cantidad = int(request.form.get('cantidad', 1))
    local_vecino = request.form.get('local_vecino', '').strip()
    variant_id_str = request.form.get('variant_id')

    if not sku:
        flash('Asegúrate de escanear o ingresar un SKU o IMEI válido.', 'danger')
        return redirect(url_for('admin_bp.maneos'))

    if not local_vecino:
        flash('Debes especificar el nombre del local vecino o persona.', 'danger')
        return redirect(url_for('admin_bp.maneos'))

    # Buscar por SKU, IMEI o IMEI2 (o nombre como respaldo para accesorios sin serial)
    from sqlalchemy import or_
    producto = Product.query.filter(
        or_(
            Product.sku == sku,
            Product.imei == sku,
            Product.imei2 == sku
        )
    ).first()

    if not producto:
        producto = Product.query.filter(
            Product.cantidad_stock > 0,
            Product.nombre.ilike(f"%{sku}%")
        ).order_by(Product.fecha_creacion.desc()).first()

    # Si no se encontró directo, intentar buscar en variantes si tiene IMEI o subcategoría
    if not producto:
        variante_busqueda = ProductVariant.query.filter(ProductVariant.nombre_variante.ilike(f"%{sku}%")).first()
        if variante_busqueda:
            producto = variante_busqueda.producto
            if not variant_id_str:
                variant_id_str = str(variante_busqueda.id)

    if not producto:
        flash(f'Error: No se encontró ningún producto o celular con el SKU o IMEI "{sku}".', 'danger')
        return redirect(url_for('admin_bp.maneos'))




    es_celular = (producto.tipo_inventario == 'celulares' or bool(producto.imei))
    if es_celular:
        cantidad = 1 # Cada celular físico con IMEI se presta de forma individual

    # Determinar si se seleccionó una variante
    variante = None
    if variant_id_str and variant_id_str.strip():
        variante = ProductVariant.query.get(int(variant_id_str))
        if not variante or variante.product_id != producto.id:
            flash('La subcategoría seleccionada no pertenece a este producto.', 'danger')
            return redirect(url_for('admin_bp.maneos'))



        
        if variante.cantidad_stock < cantidad:
            flash(f'Stock insuficiente en la subcategoría "{variante.nombre_variante}" para prestar {cantidad} uds. (Stock actual: {variante.cantidad_stock}).', 'danger')
            return redirect(url_for('admin_bp.maneos'))



    else:
        if producto.cantidad_stock < cantidad:
            flash(f'Stock insuficiente para prestar {cantidad} unids. (Stock actual: {producto.cantidad_stock}).', 'danger')
            return redirect(url_for('admin_bp.maneos'))




    try:
        # Descontar stock de la variante o del producto base
        if variante:
            stock_anterior = variante.cantidad_stock
            variante.cantidad_stock -= cantidad
            producto.cantidad_stock -= cantidad
        else:
            stock_anterior = producto.cantidad_stock
            producto.cantidad_stock -= cantidad

        precio_maneo_raw = (request.form.get('precio_maneo') or '').replace(',', '').replace('.', '').replace('$', '').strip()
        if precio_maneo_raw.isdigit() and float(precio_maneo_raw) >= 0:
            precio_maneo_val = float(precio_maneo_raw)
        else:
            precio_maneo_val = float(producto.obtener_precio_maneo(variante))

        dest_prestar, pct_loc_prestar, pct_san_prestar = normalizar_distribucion_socio(
            request.form.get('destino_ganancia', 'LOCAL'),
            request.form.get('porcentaje_local', 100)
        )

        nuevo_maneo = Maneo(
            product_id=producto.id,
            variant_id=variante.id if variante else None,
            local_vecino=local_vecino,
            cantidad=cantidad,
            precio_maneo=precio_maneo_val,
            estado='PENDIENTE',
            destino_ganancia=dest_prestar,
            porcentaje_local=pct_loc_prestar,
            porcentaje_santiago=pct_san_prestar
        )
        db.session.add(nuevo_maneo)

        # Registro detallado en el Kardex
        detalle_extra = ''
        if es_celular and producto.imei:
            detalle_extra = f' [IMEI: {producto.imei}]'
        elif variante:
            detalle_extra = f' [{variante.nombre_variante}]'

        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f'Préstamo (Maneo) a {local_vecino}{detalle_extra}',
            stock_anterior=stock_anterior,
            stock_nuevo=variante.cantidad_stock if variante else producto.cantidad_stock
        )
        db.session.add(ajuste)

        db.session.commit()
        flash(f'Maneo de "{producto.nombre}" prestado a {local_vecino} registrado y stock descontado exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el maneo: {str(e)}', 'danger')

    return redirect(url_for('admin_bp.maneos'))


@admin_bp.route('/maneos/<int:id>/cambiar-socio', methods=['POST'])
@login_required
@permiso_required('maneos')
def maneos_cambiar_socio(id):
    maneo = Maneo.query.get_or_404(id)
    dest = (request.form.get('destino_ganancia') or 'LOCAL').strip().upper()
    if dest not in ('LOCAL', 'SANTIAGO'):
        dest = 'LOCAL'
    pct_loc = Decimal('100.00') if dest == 'LOCAL' else Decimal('0.00')
    pct_san = Decimal('0.00') if dest == 'LOCAL' else Decimal('100.00')
    try:
        maneo.destino_ganancia = dest
        maneo.porcentaje_local = pct_loc
        maneo.porcentaje_santiago = pct_san

        if maneo.estado == 'FACTURADO':
            q_venta = Sale.query.join(SaleDetail).filter(
                SaleDetail.product_id == maneo.product_id,
                SaleDetail.cantidad_vendida == maneo.cantidad
            )
            if maneo.fecha_resolucion:
                q_venta = q_venta.filter(
                    Sale.fecha_venta >= maneo.fecha_resolucion - timedelta(minutes=5),
                    Sale.fecha_venta <= maneo.fecha_resolucion + timedelta(minutes=5)
                )
            venta_rel = q_venta.order_by(Sale.id.desc()).first()
            if venta_rel:
                venta_rel.aplicar_distribucion_socio(dest, pct_loc)

        db.session.commit()
        flash(f'Maneo #{maneo.id} actualizado a {"Santiago" if dest == "SANTIAGO" else "Local"}.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar socio del maneo: {str(e)}', 'danger')
    return redirect(url_for('admin_bp.maneos'))




@admin_bp.route('/maneos/facturar/<int:id>', methods=['POST'])
@login_required
@permiso_required('maneos')
def maneos_facturar(id):
    maneo = Maneo.query.get_or_404(id)
    if maneo.estado != 'PENDIENTE':
        flash('Este maneo ya fue resuelto.', 'warning')
        return redirect(url_for('admin_bp.maneos'))



    
    # Determinar el precio fijo de maneo establecido (o costo como respaldo)
    if maneo.precio_maneo is not None and float(maneo.precio_maneo) > 0:
        precio_venta = float(maneo.precio_maneo)
    else:
        precio_venta = float(maneo.producto.obtener_precio_maneo(maneo.variante))
        maneo.precio_maneo = precio_venta

    cantidad_vendida = int(request.form.get('cantidad_vendida', maneo.cantidad))

    if cantidad_vendida <= 0 or cantidad_vendida > maneo.cantidad:
        flash(f'Operación rechazada: La cantidad vendida ({cantidad_vendida}) es inválida.', 'danger')
        return redirect(url_for('admin_bp.maneos'))




    try:
        cantidad_no_vendida = maneo.cantidad - cantidad_vendida

        maneo.estado = 'FACTURADO'
        maneo.fecha_resolucion = obtener_hora_bogota()

        # Si hubo un cobro parcial, las unidades restantes vuelven al inventario
        if cantidad_no_vendida > 0:
            if maneo.variante:
                stock_anterior = maneo.variante.cantidad_stock
                maneo.variante.cantidad_stock += cantidad_no_vendida
                stock_nuevo = maneo.variante.cantidad_stock
            else:
                stock_anterior = maneo.producto.cantidad_stock
                maneo.producto.cantidad_stock += cantidad_no_vendida
                stock_nuevo = maneo.producto.cantidad_stock

            variante_label = f' [{maneo.variante.nombre_variante}]' if maneo.variante else ''
            ajuste_retorno = StockAdjustment(
                product_id=maneo.product_id,
                admin_id=current_user.id,
                tipo_movimiento=f'Dev. Parcial de Maneo ({maneo.local_vecino}){variante_label}',
                stock_anterior=stock_anterior,
                stock_nuevo=stock_nuevo
            )
            db.session.add(ajuste_retorno)
            
            # Actualizamos la cantidad del maneo a la realmente facturada para que el historial sea claro
            maneo.cantidad = cantidad_vendida

        metodo_pago_seleccionado = request.form.get('metodo_pago', 'efectivo')
        pagos_metodos = request.form.getlist('pagos_metodo[]')
        pagos_montos_raw = request.form.getlist('pagos_monto[]')

        combo_id = request.form.get('combo_id', type=int)
        combo_precio_raw = str(request.form.get('combo_precio') or '').replace('$', '').replace(',', '').replace('.', '').strip()
        combo_precio = float(combo_precio_raw) if combo_precio_raw.isdigit() else 0.0
        combo_obj = None
        if combo_id:
            from models import ComboRegalo
            combo_obj = ComboRegalo.query.get(combo_id)
            if not combo_obj or not combo_obj.items:
                db.session.rollback()
                flash('El combo obsequio seleccionado no es válido o no tiene productos.', 'danger')
                return redirect(url_for('admin_bp.maneos'))

        total_venta_calc = round((float(precio_venta) * cantidad_vendida) + (combo_precio if combo_obj else 0.0), 2)
        pagos_finales = []
        if pagos_metodos and pagos_montos_raw and len(pagos_metodos) == len(pagos_montos_raw):
            suma_pagos = 0.0
            for mp, m_raw in zip(pagos_metodos, pagos_montos_raw):
                m_clean = str(m_raw or '').replace(',', '').replace('.', '').strip()
                if not m_clean:
                    continue
                m_val = float(m_clean)
                if m_val > 0:
                    pagos_finales.append((mp.strip() or 'efectivo', m_val))
                    suma_pagos += m_val
            if not pagos_finales or abs(suma_pagos - total_venta_calc) > 1.0:
                db.session.rollback()
                flash(f'La suma de los métodos de pago (${suma_pagos:,.0f}) debe coincidir con el total a cobrar (${total_venta_calc:,.0f}).', 'danger')
                return redirect(url_for('admin_bp.maneos'))



        else:
            pagos_finales = [(metodo_pago_seleccionado, total_venta_calc)]

        metodo_principal = pagos_finales[0][0] if len(pagos_finales) == 1 else 'mixto'

        sucursal_actual = obtener_sede_operativa(current_user)
        es_celular = (maneo.producto.tipo_inventario == 'celulares' or bool(maneo.producto.imei))

        # Registrar la venta real del Maneo
        nueva_venta = Sale(
            vendedor_id=current_user.id,
            monto_total=total_venta_calc,
            metodo_pago=metodo_principal,
            sucursal=sucursal_actual,
            tipo_venta='celulares' if es_celular else 'general'
        )
        db.session.add(nueva_venta)
        db.session.flush() # forzar DB a darnos un ID para nueva_venta
        
        dest_maneo, pct_loc_maneo, pct_san_maneo = normalizar_distribucion_socio(
            request.form.get('destino_ganancia') or getattr(maneo, 'destino_ganancia', 'LOCAL') or 'LOCAL',
            request.form.get('porcentaje_local') if request.form.get('porcentaje_local') not in (None, '') else getattr(maneo, 'porcentaje_local', 100)
        )
        maneo.destino_ganancia = dest_maneo
        maneo.porcentaje_local = pct_loc_maneo
        maneo.porcentaje_santiago = pct_san_maneo

        detalle = SaleDetail(
            sale_id=nueva_venta.id,
            product_id=maneo.product_id,
            variant_id=maneo.variant_id,
            cantidad_vendida=cantidad_vendida,
            precio_venta_final=precio_venta
        )
        db.session.add(detalle)

        if combo_obj:
            for ci, comp in enumerate(combo_obj.items):
                prod_base = combo_obj._resolver_producto_para_sede(comp.producto, sucursal_actual)
                if not prod_base:
                    raise ValueError(f"El accesorio '{comp.producto.nombre if comp.producto else 'N/A'}' del combo no está disponible en {sucursal_actual}.")
                producto_c = Product.query.with_for_update().get(prod_base.id)
                cant_comp = comp.cantidad
                variante_comp = None
                if comp.variant_id and comp.variante:
                    if producto_c.id != comp.product_id:
                        variante_comp = ProductVariant.query.with_for_update().filter_by(
                            product_id=producto_c.id,
                            nombre_variante=comp.variante.nombre_variante
                        ).first()
                    else:
                        variante_comp = ProductVariant.query.with_for_update().get(comp.variant_id)

                if variante_comp:
                    if cant_comp > variante_comp.cantidad_stock:
                        raise ValueError(f"Stock insuficiente en '{producto_c.nombre} - {variante_comp.nombre_variante}' para el combo '{combo_obj.nombre}'.")
                    s_ant_c = variante_comp.cantidad_stock
                    variante_comp.cantidad_stock -= cant_comp
                    producto_c.cantidad_stock -= cant_comp
                    s_new_c = variante_comp.cantidad_stock
                else:
                    if cant_comp > producto_c.cantidad_stock:
                        raise ValueError(f"Stock insuficiente en '{producto_c.nombre}' para el combo '{combo_obj.nombre}'.")
                    s_ant_c = producto_c.cantidad_stock
                    producto_c.cantidad_stock -= cant_comp
                    s_new_c = producto_c.cantidad_stock

                db.session.add(StockAdjustment(
                    product_id=producto_c.id,
                    admin_id=current_user.id,
                    tipo_movimiento=f"Combo Obsequio Maneo #{maneo.id} '{combo_obj.nombre}'",
                    stock_anterior=s_ant_c,
                    stock_nuevo=s_new_c
                ))
                precio_det_c = round(combo_precio / cant_comp, 2) if (ci == 0 and combo_precio > 0) else 0.0
                db.session.add(SaleDetail(
                    sale_id=nueva_venta.id,
                    product_id=producto_c.id,
                    variant_id=variante_comp.id if variante_comp else None,
                    cantidad_vendida=cant_comp,
                    precio_venta_final=precio_det_c
                ))

        db.session.flush()
        nueva_venta.aplicar_distribucion_socio(dest_maneo, pct_loc_maneo)

        # Registrar los pagos en SalePayment (soporta único o múltiples métodos)
        for mp_item, monto_item in pagos_finales:
            pago = SalePayment(
                sale_id=nueva_venta.id,
                metodo_pago=mp_item,
                monto=monto_item
            )
            db.session.add(pago)

        # Facturación automática al proveedor si es un celular/externo con proveedor y costo
        prod = maneo.producto
        if prod.proveedor and prod.tipo_inventario in ['celulares', 'externos']:
            from models import Provider, ProviderInvoice
            provider_obj = Provider.query.filter(Provider.nombre.ilike(prod.proveedor.strip())).first()
            if provider_obj and prod.precio_costo and prod.precio_costo > 0:
                ref_factura = prod.modelo_celular if prod.modelo_celular else prod.nombre
                if prod.imei:
                    ref_factura = f"{ref_factura} (IMEI: {prod.imei})"
                factura_prov = ProviderInvoice(
                    provider_id=provider_obj.id,
                    sale_id=nueva_venta.id,
                    monto_total=(prod.precio_costo * cantidad_vendida),
                    numero_factura=ref_factura,
                    descripcion=f"Facturación Maneo #{maneo.id} (Local: {maneo.local_vecino})"
                )
                db.session.add(factura_prov)
        
        db.session.commit()

        if cantidad_no_vendida > 0:
            flash(f'Maneo facturado parcialmente. Se registró la venta de ${precio_venta * cantidad_vendida} y se devolvieron {cantidad_no_vendida} uds al inventario.', 'success')
        else:
            flash(f'Maneo facturado totalmente. Se registró la venta de ${precio_venta * cantidad_vendida} en la caja.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al facturar el maneo.', 'danger')

    return redirect(url_for('admin_bp.maneos'))




@admin_bp.route('/maneos/devolver/<int:id>', methods=['POST'])
@login_required
@permiso_required('maneos')
def maneos_devolver(id):
    maneo = Maneo.query.get_or_404(id)
    if maneo.estado != 'PENDIENTE':
        flash('Este maneo ya fue resuelto.', 'warning')
        return redirect(url_for('admin_bp.maneos'))




    cantidad_devuelta = int(request.form.get('cantidad_devuelta', maneo.cantidad))

    if cantidad_devuelta <= 0:
        flash('La cantidad a devolver debe ser mayor a 0.', 'danger')
        return redirect(url_for('admin_bp.maneos'))




    if cantidad_devuelta > maneo.cantidad:
        flash(f'No puedes devolver más de {maneo.cantidad} unidades (las que están prestadas).', 'danger')
        return redirect(url_for('admin_bp.maneos'))




    try:
        # Devolver stock a la variante o al producto base
        if maneo.variante:
            stock_anterior = maneo.variante.cantidad_stock
            maneo.variante.cantidad_stock += cantidad_devuelta
            stock_nuevo = maneo.variante.cantidad_stock
        else:
            stock_anterior = maneo.producto.cantidad_stock
            maneo.producto.cantidad_stock += cantidad_devuelta
            stock_nuevo = maneo.producto.cantidad_stock

        variante_label = f' [{maneo.variante.nombre_variante}]' if maneo.variante else ''

        # Registro en el Kardex del retorno
        ajuste = StockAdjustment(
            product_id=maneo.product_id,
            admin_id=current_user.id,
            tipo_movimiento=f'Devolución de Maneo ({maneo.local_vecino}){variante_label}',
            stock_anterior=stock_anterior,
            stock_nuevo=stock_nuevo
        )
        db.session.add(ajuste)

        # Determinar si es devolución total o parcial
        if cantidad_devuelta >= maneo.cantidad:
            # Devolución total: se cierra el maneo
            maneo.estado = 'DEVUELTO'
            maneo.fecha_resolucion = obtener_hora_bogota()
            db.session.commit()
            flash(f'Maneo cerrado. Se devolvieron {cantidad_devuelta} unidades al inventario.', 'success')
        else:
            # Devolución parcial: se reduce la cantidad y el maneo sigue PENDIENTE
            unidades_restantes = maneo.cantidad - cantidad_devuelta
            maneo.cantidad = unidades_restantes
            db.session.commit()
            flash(f'Devolución parcial registrada. Se devolvieron {cantidad_devuelta} uds al inventario. Quedan {unidades_restantes} uds pendientes de cobrar.', 'info')

    except Exception as e:
        db.session.rollback()
        flash('Error al procesar la devolución.', 'danger')

    return redirect(url_for('admin_bp.maneos'))



@admin_bp.route('/balance-financiero', methods=['GET', 'POST'])
@login_required
@admin_required
def balance_financiero():
    if request.method == 'POST':
        fecha_inicio_str = request.form.get('fecha_inicio')
        fecha_fin_str = request.form.get('fecha_fin')
        ambito = request.form.get('ambito', 'consolidado')
    else:
        fecha_inicio_str = request.args.get('fecha_inicio')
        fecha_fin_str = request.args.get('fecha_fin')
        ambito = request.args.get('ambito', 'consolidado')

    hoy = obtener_hora_bogota()
    import calendar
    if not fecha_inicio_str or not fecha_fin_str:
        # Por defecto, el mes actual
        primer_dia = hoy.replace(day=1)
        ultimo_dia_mes = calendar.monthrange(hoy.year, hoy.month)[1]
        ultimo_dia = hoy.replace(day=ultimo_dia_mes)
        
        fecha_inicio_str = primer_dia.strftime('%Y-%m-%d')
        fecha_fin_str = ultimo_dia.strftime('%Y-%m-%d')

    from datetime import datetime, timedelta, timedelta
    try:
        inicio_dt = datetime.strptime(fecha_inicio_str, '%Y-%m-%d')
        fin_dt = datetime.strptime(fecha_fin_str, '%Y-%m-%d')
        # Avanzamos límite al inicio del siguiente día matemáticamente
        fin_dt_query = fin_dt + timedelta(days=1)
    except ValueError:
        flash("Formato de fecha inválido.", "danger")
        return redirect(url_for('admin_bp.dashboard'))

    from models import Retoma, Cliente, Provider, Expense, Sale, SaleDetail, Product

    # ----------------------------------------------------
    # VALIDAR ÁMBITO (Consolidado / Global o cualquier sucursal)
    # ----------------------------------------------------
    sedes_sistema = obtener_sedes_sistema()
    sede_defecto = obtener_sede_principal()
    ambito_raw = (request.args.get('ambito') or 'consolidado').strip()
    if ambito_raw.lower() in ('consolidado', 'global', ''):
        ambito = 'consolidado'
    elif ambito_raw.lower() == 'local_136' and 'LOCAL 136' in sedes_sistema:
        ambito = 'LOCAL 136'
    elif ambito_raw.lower() == 'local_197' and 'LOCAL 197' in sedes_sistema:
        ambito = 'LOCAL 197'
    elif ambito_raw in sedes_sistema:
        ambito = ambito_raw
    else:
        ambito = 'consolidado'

    # ----------------------------------------------------
    # 1. CARGA DE VENTAS SEGÚN PERÍODO
    # ----------------------------------------------------
    ventas_query = Sale.query.filter(Sale.fecha_venta >= inicio_dt, Sale.fecha_venta < fin_dt_query).all()

    def calcular_metricas_ventas(lista_ventas):
        brutas = Decimal('0.00')
        costos = Decimal('0.00')
        efectivo = Decimal('0.00')
        transferencia = Decimal('0.00')
        retoma = Decimal('0.00')

        for v in lista_ventas:
            for d in v.detalles:
                cant = d.cantidad_vendida or 1
                pv = Decimal(str(d.precio_venta_final or 0))
                brutas += (pv * cant)

                if d.nombre_manual:
                    costos += Decimal(str(d.precio_costo_manual or 0)) * cant
                elif d.variant_id:
                    var = d.variante
                    p = d.producto or (var.producto if var else None)
                    c_u = (var.precio_costo if (var and var.precio_costo is not None) else (p.precio_costo if p else Decimal('0.00'))) or Decimal('0.00')
                    costos += Decimal(str(c_u)) * cant
                elif d.product_id:
                    p = d.producto
                    if p:
                        costos += Decimal(str(p.precio_costo or 0)) * cant

            if v.pagos:
                for p in v.pagos:
                    if p.metodo_pago == 'efectivo':
                        efectivo += Decimal(str(p.monto or 0))
                    elif p.metodo_pago != 'retoma':
                        transferencia += Decimal(str(p.monto or 0))
            else:
                if v.metodo_pago == 'efectivo':
                    efectivo += Decimal(str(v.monto_total or 0))
                elif v.metodo_pago != 'retoma':
                    transferencia += Decimal(str(v.monto_total or 0))

            for r in v.retomas_asociadas:
                retoma += Decimal(str(r.valor_retoma or 0))

        utilidad = brutas - costos
        margen = (utilidad / brutas * 100) if brutas > 0 else Decimal('0.00')

        return {
            'ventas_brutas': float(brutas),
            'costos_directos': float(costos),
            'utilidad_bruta': float(utilidad),
            'margen_bruto_pct': float(margen),
            'ventas_efectivo': float(efectivo),
            'ventas_transferencia': float(transferencia),
            'ventas_retoma': float(retoma),
            'cantidad_ventas': len(lista_ventas)
        }

    ventas_por_sede = {s: [] for s in sedes_sistema}
    for v in ventas_query:
        s_v = (v.sucursal or '').strip() or sede_defecto
        if s_v not in ventas_por_sede:
            ventas_por_sede[s_v] = []
        ventas_por_sede[s_v].append(v)

    resumen_ventas_sede = {s: calcular_metricas_ventas(lst) for s, lst in ventas_por_sede.items()}
    res_consolidado = calcular_metricas_ventas(ventas_query)
    res_activo = res_consolidado if ambito == 'consolidado' else resumen_ventas_sede.get(ambito, calcular_metricas_ventas([]))

    # ----------------------------------------------------
    # 2. GASTOS Y COSTOS INDIRECTOS
    # ----------------------------------------------------
    gastos_base = Expense.query.filter(Expense.fecha_gasto >= inicio_dt, Expense.fecha_gasto < fin_dt_query).all()

    def _sede_gasto(g):
        if g.sucursal and g.sucursal.strip():
            return g.sucursal.strip()
        if g.usuario and g.usuario.sucursal:
            return g.usuario.sucursal.strip()
        return sede_defecto

    if ambito == 'consolidado':
        gastos_auditar = gastos_base
    else:
        gastos_auditar = [g for g in gastos_base if _sede_gasto(g) == ambito]

    costos_indirectos = sum(Decimal(str(g.monto or 0)) for g in gastos_auditar if g.tipo_gasto == 'Costo Indirecto')
    gastos_operacionales = sum(
        Decimal(str(g.monto or 0)) for g in gastos_auditar
        if g.tipo_gasto == 'Gasto Diario' and (g.categoria or '').strip().lower() != 'pago prod. externo'
    )

    # ----------------------------------------------------
    # 3. CONSOLIDACIÓN P&L (RESULTADOS OPERATIVOS)
    # ----------------------------------------------------
    total_ingresos = Decimal(str(res_activo['ventas_brutas']))
    costos_directos = Decimal(str(res_activo['costos_directos']))
    utilidad_bruta = Decimal(str(res_activo['utilidad_bruta']))
    margen_bruto_pct = res_activo['margen_bruto_pct']

    total_salidas = costos_directos + costos_indirectos + gastos_operacionales
    balance_neto = total_ingresos - total_salidas
    margen_neto_pct = float((balance_neto / total_ingresos * 100)) if total_ingresos > 0 else 0.0

    # ----------------------------------------------------
    # 4. BALANCE GENERAL PATRIMONIAL (SITUACIÓN A LA FECHA)
    # ----------------------------------------------------
    inventario_por_sede = {s: Decimal('0.00') for s in sedes_sistema}
    inventario_celulares_propios = Decimal('0.00')
    inventario_celulares_externos = Decimal('0.00')
    inventario_accesorios = Decimal('0.00')

    detalle_accesorios = []
    productos_stock = Product.query.filter(Product.cantidad_stock > 0).all()
    for p in productos_stock:
        if p.variantes:
            val_p = sum(
                Decimal(str((v.precio_costo if v.precio_costo is not None else p.precio_costo) or 0)) * v.cantidad_stock
                for v in p.variantes
            )
        else:
            val_p = Decimal(str(p.precio_costo or 0)) * p.cantidad_stock

        sede_p = (p.sede or '').strip()
        if not sede_p or sede_p == 'BODEGA PRINCIPAL':
            sede_p = (p.inventario or '').strip() if (p.inventario and p.inventario.strip() in sedes_sistema) else sede_defecto
        if sede_p not in inventario_por_sede:
            inventario_por_sede[sede_p] = Decimal('0.00')
        inventario_por_sede[sede_p] += val_p

        if ambito != 'consolidado' and sede_p != ambito:
            continue

        # Clasificación transparente:
        # 1. Celulares Externos (consignación/prestados no enviados al inventario propio)
        if p.tipo_inventario == 'externos' or (p.sku and p.sku.startswith('EXT-')):
            inventario_celulares_externos += val_p
        # 2. Celulares Propios (con IMEI, modelo celular o tipo celulares)
        elif p.tipo_inventario == 'celulares' or bool(p.imei) or bool(p.modelo_celular):
            inventario_celulares_propios += val_p
        # 3. Accesorios y otros artículos de tienda
        else:
            inventario_accesorios += val_p
            if p.variantes:
                for v in p.variantes:
                    if (v.cantidad_stock or 0) > 0:
                        c_u = float(v.precio_costo or p.precio_costo or 0)
                        detalle_accesorios.append({
                            'id': p.id,
                            'nombre': f"{p.nombre} ({v.nombre_variante})",
                            'sku': p.sku,
                            'stock': v.cantidad_stock,
                            'costo_u': c_u,
                            'costo_total': c_u * v.cantidad_stock,
                            'inventario': sede_p
                        })
            else:
                c_u = float(p.precio_costo or 0)
                detalle_accesorios.append({
                    'id': p.id,
                    'nombre': p.nombre,
                    'sku': p.sku,
                    'stock': p.cantidad_stock,
                    'costo_u': c_u,
                    'costo_total': c_u * p.cantidad_stock,
                    'inventario': sede_p
                })

    inventario_celulares_total = inventario_celulares_propios + inventario_celulares_externos
    inventario_total = sum(inventario_por_sede.values(), Decimal('0.00'))
    inventario_activo = inventario_total if ambito == 'consolidado' else inventario_por_sede.get(ambito, Decimal('0.00'))

    cartera_clientes = sum(Decimal(str(c.deuda_total or 0)) for c in Cliente.query.all() if (c.deuda_total or 0) > 0)
    cuentas_por_pagar_proveedores = sum(
        Decimal(str(prov.saldo_pendiente or 0)) for prov in Provider.query.all() if (prov.saldo_pendiente or 0) > 0
    )

    total_activos = inventario_activo + cartera_clientes
    total_pasivos = cuentas_por_pagar_proveedores
    patrimonio_neto = total_activos - total_pasivos

    sedes_ordenadas = list(dict.fromkeys(list(sedes_sistema) + list(resumen_ventas_sede.keys()) + list(inventario_por_sede.keys())))

    datos_financieros = {
        'ambito': ambito,
        'sedes_lista': sedes_ordenadas,
        'resumen_por_sede': resumen_ventas_sede,
        'inventario_por_sede': {k: float(v) for k, v in inventario_por_sede.items()},
        # Métricas del ámbito activo
        'total_ingresos': float(total_ingresos),
        'ventas_efectivo': res_activo['ventas_efectivo'],
        'ventas_transferencia': res_activo['ventas_transferencia'],
        'ventas_retoma': res_activo['ventas_retoma'],
        'cantidad_ventas': res_activo['cantidad_ventas'],
        'costos_directos': float(costos_directos),
        'utilidad_bruta': float(utilidad_bruta),
        'margen_bruto_pct': float(margen_bruto_pct),
        'costos_indirectos': float(costos_indirectos),
        'gastos_operacionales': float(gastos_operacionales),
        'total_salidas': float(total_salidas),
        'balance_neto': float(balance_neto),
        'margen_neto_pct': float(margen_neto_pct),
        # Balance General Patrimonial
        'inventario_valorado_total': float(inventario_total),
        'inventario_valorado_activo': float(inventario_activo),
        'inventario_valorado_celulares': float(inventario_celulares_total),
        'inventario_celulares_propios': float(inventario_celulares_propios),
        'inventario_celulares_externos': float(inventario_celulares_externos),
        'inventario_valorado_accesorios': float(inventario_accesorios),
        'detalle_accesorios': detalle_accesorios,
        'conteo_accesorios': len(detalle_accesorios),
        'cartera_clientes': float(cartera_clientes),
        'total_activos': float(total_activos),
        'cuentas_por_pagar_proveedores': float(cuentas_por_pagar_proveedores),
        'total_pasivos': float(total_pasivos),
        'patrimonio_neto': float(patrimonio_neto)
    }

    return render_template(
        'admin/balance_reporte.html',
        fecha_inicio=fecha_inicio_str,
        fecha_fin=fecha_fin_str,
        fecha_generacion=hoy.strftime('%Y-%m-%d %H:%M'),
        datos=datos_financieros
    )

@admin_bp.route('/limpiar-accesorios-prueba', methods=['POST'])
@login_required
@admin_required
def limpiar_accesorios_prueba():
    prods = Product.query.filter(
        Product.tipo_inventario.notin_(['celulares', 'externos']),
        (Product.imei == None) | (Product.imei == '')
    ).all()

    modificados = 0
    for p in prods:
        if p.cantidad_stock > 0:
            p.cantidad_stock = 0
            modificados += 1
        if p.variantes:
            for v in p.variantes:
                if (v.cantidad_stock or 0) > 0:
                    v.cantidad_stock = 0
                    modificados += 1

    try:
        db.session.commit()
        flash(f'Inventario de accesorios/prueba ajustado a 0 unidades con éxito ({modificados} ítems actualizados).', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al ajustar inventario: {str(e)}', 'danger')

    fecha_inicio = request.form.get('fecha_inicio', '')
    fecha_fin = request.form.get('fecha_fin', '')
    ambito = request.form.get('ambito', 'consolidado')
    return redirect(url_for('admin_bp.balance_financiero', fecha_inicio=fecha_inicio, fecha_fin=fecha_fin, ambito=ambito))

@admin_bp.route('/ventas-vendedores', methods=['GET'])
@login_required
@admin_required
def ventas_vendedores():
    from models import Asesor, Sale
    import calendar
    from datetime import datetime, timedelta
    
    # Obtener todos los asesores (ordenados por nombre)
    asesores_lista = Asesor.query.order_by(Asesor.nombre).all()
    
    asesor_id = request.args.get('asesor_id', type=int)
    mes_seleccionado = request.args.get('mes', '').strip()
    valor_comision_str = request.args.get('valor_comision', '20000').strip()
    
    try:
        val_comision_num = Decimal(valor_comision_str.replace('.', '').replace(',', '').replace('$', ''))
    except:
        val_comision_num = Decimal('20000')

    # Si no hay mes seleccionado, por defecto usar el mes actual
    if not mes_seleccionado:
        mes_seleccionado = obtener_hora_bogota().strftime('%Y-%m')
        
    ventas = []
    ventas_procesadas = []
    asesor_filtro = None
    total_ventas_mes = Decimal('0.0')
    total_celulares_mes = 0
    total_monto_celulares = Decimal('0.0')
    total_comision_mes = Decimal('0.0')
    
    if asesor_id:
        asesor_filtro = Asesor.query.get(asesor_id)
        if asesor_filtro:
            try:
                year, month = map(int, mes_seleccionado.split('-'))
                last_day = calendar.monthrange(year, month)[1]
                start_date = datetime(year, month, 1, 0, 0, 0)
                end_date = datetime(year, month, last_day, 23, 59, 59)
                
                # Obtener todas las ventas asociadas al asesor en ese rango de fechas
                ventas = Sale.query.filter(
                    Sale.asesor_id == asesor_id,
                    Sale.fecha_venta >= start_date,
                    Sale.fecha_venta <= end_date
                ).order_by(Sale.fecha_venta.desc()).all()
                
                total_ventas_mes = sum(v.monto_total for v in ventas)

                for v in ventas:
                    cant_celulares_venta = 0
                    monto_celulares_venta = Decimal('0.0')
                    celulares_list = []

                    for d in v.detalles:
                        if d.producto and d.producto.tipo_inventario in ['celulares', 'externos']:
                            cant = d.cantidad_vendida or 1
                            cant_celulares_venta += cant
                            monto_celulares_venta += Decimal(str(d.precio_venta_final)) * Decimal(str(cant))
                            celulares_list.append({
                                'nombre': d.producto.nombre,
                                'imei': d.producto.imei or 'N/A',
                                'cantidad': cant,
                                'precio': d.precio_venta_final
                            })

                    total_celulares_mes += cant_celulares_venta
                    total_monto_celulares += monto_celulares_venta

                    ventas_procesadas.append({
                        'sale': v,
                        'cant_celulares': cant_celulares_venta,
                        'monto_celulares': monto_celulares_venta,
                        'celulares_list': celulares_list,
                        'comision_venta': Decimal(str(cant_celulares_venta)) * val_comision_num
                    })

                total_comision_mes = Decimal(str(total_celulares_mes)) * val_comision_num
                
                # Vales del mes para el asesor consultado
                total_vales_mes = db.session.query(func.coalesce(func.sum(Vale.monto), 0)).filter(
                    Vale.asesor_id == asesor_id,
                    Vale.estado == 'aprobado',
                    Vale.fecha_solicitud >= start_date,
                    Vale.fecha_solicitud <= end_date
                ).scalar() or Decimal('0.0')
                total_vales_mes = Decimal(str(total_vales_mes))
            except Exception as e:
                flash(f"Error al procesar las fechas del mes seleccionado: {str(e)}", 'danger')
                total_vales_mes = Decimal('0.0')
    else:
        total_vales_mes = Decimal('0.0')
                
    return render_template(
        'admin/ventas_vendedores.html',
        asesores=asesores_lista,
        asesor_id=asesor_id,
        asesor_filtro=asesor_filtro,
        mes_seleccionado=mes_seleccionado,
        valor_comision=int(val_comision_num),
        ventas=ventas,
        ventas_procesadas=ventas_procesadas,
        total_ventas_mes=total_ventas_mes,
        total_celulares_mes=total_celulares_mes,
        total_monto_celulares=total_monto_celulares,
        total_comision_mes=total_comision_mes,
        total_vales_mes=total_vales_mes
    )

@admin_bp.route('/asesores', methods=['GET', 'POST'])
@login_required
@admin_required
def asesores():
    from models import Asesor
    if request.method == 'POST':
        nombre = request.form.get('nombre')
        if not nombre or not nombre.strip():
            flash('Acción Denegada: El nombre del asesor no puede estar vacío.', 'danger')
        else:
            try:
                nuevo_asesor = Asesor(nombre=nombre.strip(), activo=True)
                db.session.add(nuevo_asesor)
                db.session.commit()
                flash(f"¡Asesor '{nombre.strip()}' registrado exitosamente!", "success")
            except Exception as e:
                db.session.rollback()
                flash('Ocurrió un error al registrar el asesor.', 'danger')
        return redirect(url_for('admin_bp.asesores'))
        
    lista_asesores = Asesor.query.order_by(Asesor.nombre).all()
    return render_template('admin/asesores.html', asesores=lista_asesores)

@admin_bp.route('/asesores/<int:id>/editar', methods=['POST'])
@login_required
@admin_required
def editar_asesor(id):
    from models import Asesor
    asesor = Asesor.query.get_or_404(id)
    nombre = request.form.get('nombre')
    if not nombre or not nombre.strip():
        flash('El nombre del asesor no puede estar vacío.', 'danger')
    else:
        try:
            asesor.nombre = nombre.strip()
            db.session.commit()
            flash('Asesor actualizado correctamente.', 'success')
        except Exception as e:
            db.session.rollback()
            flash('Error al actualizar el asesor.', 'danger')
    return redirect(url_for('admin_bp.asesores'))

@admin_bp.route('/asesores/<int:id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_asesor(id):
    from models import Asesor
    asesor = Asesor.query.get_or_404(id)
    try:
        asesor.activo = not asesor.activo
        db.session.commit()
        estado = "activado" if asesor.activo else "desactivado"
        flash(f"Asesor '{asesor.nombre}' {estado} correctamente.", "success")
    except Exception as e:
        db.session.rollback()
        flash('Error al cambiar el estado del asesor.', 'danger')
    return redirect(url_for('admin_bp.asesores'))

@admin_bp.route('/asesores/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_asesor(id):
    from models import Asesor, Sale, Vale
    asesor = Asesor.query.get_or_404(id)
    try:
        Sale.query.filter_by(asesor_id=asesor.id).update({'asesor_id': None})
        Vale.query.filter_by(asesor_id=asesor.id).delete()
        db.session.delete(asesor)
        db.session.commit()
        flash(f"Asesor '{asesor.nombre}' eliminado correctamente.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar el asesor: {str(e)}', 'danger')
    return redirect(url_for('admin_bp.asesores'))

# ==========================================
# MÓDULO PERSONAL: VALES (ADMINISTRACIÓN)
# ==========================================
@admin_bp.route('/vales', methods=['GET'])
@login_required
@admin_required
def vales():
    asesor_id = request.args.get('asesor_id', type=int)
    estado = request.args.get('estado', '').strip()
    page = request.args.get('page', 1, type=int)

    query = Vale.query

    if asesor_id:
        query = query.filter(Vale.asesor_id == asesor_id)
    if estado:
        query = query.filter(Vale.estado == estado)

    query = query.order_by(Vale.fecha_solicitud.desc())
    paginated_vales = query.paginate(page=page, per_page=20, error_out=False)

    asesores = Asesor.query.order_by(Asesor.nombre).all()

    # Contadores y totales estadísticos
    total_pendientes = Vale.query.filter_by(estado='pendiente').count()
    total_aprobados_monto = db.session.query(func.coalesce(func.sum(Vale.monto), 0)).filter(Vale.estado == 'aprobado')
    if asesor_id:
        total_aprobados_monto = total_aprobados_monto.filter(Vale.asesor_id == asesor_id)
    total_aprobados_monto = total_aprobados_monto.scalar()

    return render_template('admin/vales.html',
                           vales=paginated_vales,
                           asesores=asesores,
                           asesor_id=asesor_id,
                           estado_filtro=estado,
                           total_pendientes=total_pendientes,
                           total_aprobados_monto=total_aprobados_monto)

@admin_bp.route('/vales/<int:id>/aprobar', methods=['POST'])
@login_required
@admin_required
def aprobar_vale(id):
    vale = Vale.query.get_or_404(id)
    if vale.estado != 'pendiente':
        flash('Esta solicitud ya ha sido procesada previamente.', 'warning')
        return redirect(url_for('admin_bp.vales'))

    observacion = request.form.get('observacion', '').strip() or None
    try:
        vale.estado = 'aprobado'
        vale.admin_id = current_user.id
        vale.observacion_admin = observacion
        vale.fecha_resolucion = obtener_hora_bogota()
        db.session.commit()
        flash(f"Vale de ${float(vale.monto):,.0f} para '{vale.asesor.nombre}' APROBADO exitosamente.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al aprobar el vale: {str(e)}", "danger")

    return redirect(url_for('admin_bp.vales'))

@admin_bp.route('/vales/<int:id>/rechazar', methods=['POST'])
@login_required
@admin_required
def rechazar_vale(id):
    vale = Vale.query.get_or_404(id)
    if vale.estado != 'pendiente':
        flash('Esta solicitud ya ha sido procesada previamente.', 'warning')
        return redirect(url_for('admin_bp.vales'))

    observacion = request.form.get('observacion', '').strip() or 'Rechazado por el Administrador.'
    try:
        vale.estado = 'rechazado'
        vale.admin_id = current_user.id
        vale.observacion_admin = observacion
        vale.fecha_resolucion = obtener_hora_bogota()
        db.session.commit()
        flash(f"Vale de ${float(vale.monto):,.0f} para '{vale.asesor.nombre}' RECHAZADO.", "info")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al rechazar el vale: {str(e)}", "danger")

    return redirect(url_for('admin_bp.vales'))

