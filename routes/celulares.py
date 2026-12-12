from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, current_app, send_file, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from models import db, Product, Sale, SaleDetail, SalePayment, ProductVariant, ArqueoCaja, Maneo, StockAdjustment, CambioCelular, SoporteTecnico, SEDE_BODEGA, SEDE_GLOBAL, obtener_sedes_sistema, obtener_sede_activa, obtener_sede_operativa, obtener_sede_principal, resolver_sede_desde_valor, Cliente, FacturaBodega, FacturaBodegaDetalle, AbonoBodega, SaleClient, registrar_perdida_si_aplica, resolver_precio_maneo
from decorators import admin_required, admin_or_vendedor_required, permiso_required
from datetime import datetime
import pytz
import os
from werkzeug.utils import secure_filename
from decimal import Decimal

celulares_bp = Blueprint('celulares_bp', __name__)

def obtener_hora_bogota():
    return datetime.now(pytz.timezone('America/Bogota')).replace(tzinfo=None)

def _inventario_redirect_endpoint(tipo_inv):
    return 'celulares_bp.inventario_tecnologia' if tipo_inv == 'tecnologia' else 'celulares_bp.inventario'

@celulares_bp.route('/inventario')
@login_required
@permiso_required('inv_ver', 'inv_ingresar', 'inv_editar')
def inventario():
    return _render_inventario_por_tipo('celulares')

@celulares_bp.route('/tecnologia/inventario')
@login_required
@permiso_required('inv_ver', 'inv_ingresar', 'inv_editar')
def inventario_tecnologia():
    return _render_inventario_por_tipo('tecnologia')

def _render_inventario_por_tipo(tipo_inv='celulares'):
    q = request.args.get('q', '').strip()
    # Permitir filtrar por múltiples referencias
    referencias_seleccionadas = request.args.getlist('referencias')
    # Soporte por si viene una sola referencia como 'referencia' o separada por comas
    if not referencias_seleccionadas and request.args.get('referencia'):
        referencias_seleccionadas = [r.strip() for r in request.args.get('referencia').split(',') if r.strip()]
    estado = request.args.get('estado', 'activos').strip()
    sede_arg = request.args.get('sede')
    if sede_arg == 'TODAS':
        sede_filtro = ''
    elif sede_arg and sede_arg.strip():
        sede_filtro = sede_arg.strip()
    else:
        sede_act = obtener_sede_activa(current_user)
        sede_filtro = '' if sede_act == SEDE_GLOBAL else sede_act
    page = request.args.get('page', 1, type=int)
    per_page = 20

    # Query for all items of this inventory type to calculate KPIs
    q_kpis = Product.query.filter_by(tipo_inventario=tipo_inv)
    if sede_filtro:
        q_kpis = q_kpis.filter_by(sede=sede_filtro)
    todos_celulares = q_kpis.all()
    
    stock_activo = 0
    costo_total = 0.0
    ventas_estimadas = 0.0
    
    for c in todos_celulares:
        if c.cantidad_stock > 0:
            stock_activo += c.cantidad_stock
            costo_total += float(c.precio_costo) * c.cantidad_stock
            ventas_estimadas += float(c.precio_sugerido) * c.cantidad_stock

    # Obtener lista única y ordenada de referencias de acuerdo con el estado filtrado
    ref_filter = [
        Product.tipo_inventario == tipo_inv,
        Product.modelo_celular != None,
        Product.modelo_celular != ''
    ]

    if estado == 'activos':
        ref_filter.append(Product.cantidad_stock > 0)
    elif estado == 'maneo':
        ref_filter.append(Product.maneos.any(Maneo.estado == 'PENDIENTE'))
    elif estado == 'soporte':
        ref_filter.append(Product.soportes.any(SoporteTecnico.estado.in_(['EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE'])))
    elif estado == 'vendidos':
        ref_filter.append(Product.cantidad_stock == 0)
        ref_filter.append(~Product.maneos.any(Maneo.estado == 'PENDIENTE'))
        ref_filter.append(~Product.soportes.any(SoporteTecnico.estado.in_(['EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE'])))

    referencias_query = db.session.query(Product.modelo_celular).filter(*ref_filter).distinct().order_by(Product.modelo_celular.asc()).all()
    referencias_disponibles = [r[0] for r in referencias_query if r[0]]

    for r_sel in referencias_seleccionadas:
        if r_sel and r_sel not in referencias_disponibles:
            referencias_disponibles.append(r_sel)
    referencias_disponibles.sort()

    # Equipos actualmente prestados a locales vecinos (Maneo pendiente)
    celulares_en_maneo = Product.query.filter(
        Product.tipo_inventario == tipo_inv,
        Product.maneos.any(Maneo.estado == 'PENDIENTE')
    ).count()

    # Equipos actualmente en Soporte Técnico
    celulares_en_soporte = Product.query.filter(
        Product.tipo_inventario == tipo_inv,
        Product.soportes.any(SoporteTecnico.estado.in_(['EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE']))
    ).count()

    from sqlalchemy.orm import selectinload, joinedload

    # Base query for table with eager loading of ventas, maneos y soportes
    base_query = Product.query.options(
        selectinload(Product.detalles_venta).joinedload(SaleDetail.venta),
        selectinload(Product.maneos),
        selectinload(Product.soportes)
    ).filter_by(tipo_inventario=tipo_inv)
    if sede_filtro:
        base_query = base_query.filter_by(sede=sede_filtro)

    if estado == 'activos':
        base_query = base_query.filter(Product.cantidad_stock > 0)
    elif estado == 'maneo':
        base_query = base_query.filter(Product.maneos.any(Maneo.estado == 'PENDIENTE'))
    elif estado == 'soporte':
        base_query = base_query.filter(Product.soportes.any(SoporteTecnico.estado.in_(['EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE'])))
    elif estado == 'vendidos':
        # Vendidos reales: sin stock y que no estén en préstamo de maneo ni soporte técnico
        base_query = base_query.filter(
            Product.cantidad_stock == 0,
            ~Product.maneos.any(Maneo.estado == 'PENDIENTE'),
            ~Product.soportes.any(SoporteTecnico.estado.in_(['EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE']))
        )

    if referencias_seleccionadas:
        base_query = base_query.filter(Product.modelo_celular.in_(referencias_seleccionadas))

    if q:
        base_query = base_query.filter(
            or_(
                Product.marca.ilike(f'%{q}%'),
                Product.modelo_celular.ilike(f'%{q}%'),
                Product.imei.ilike(f'%{q}%'),
                Product.imei2.ilike(f'%{q}%'),
                Product.proveedor.ilike(f'%{q}%'),
            )
        )

    paginacion = base_query.order_by(Product.fecha_creacion.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    # Resumen por referencia (SOLO celulares activos en stock) + desglose por capacidad
    resumen_refs_map = {}
    for c in todos_celulares:
        if c.cantidad_stock <= 0:
            continue
        ref = (c.modelo_celular or '').strip()
        if not ref:
            continue
        if ref not in resumen_refs_map:
            resumen_refs_map[ref] = {
                'referencia': ref,
                'cantidad_activos': 0,
                'precios_activos': [],
                'capacidades': {}
            }
        entry = resumen_refs_map[ref]
        entry['cantidad_activos'] += 1
        p_sug = float(c.precio_sugerido or 0)
        entry['precios_activos'].append(p_sug)

        cap = (c.memoria or 'Sin especificar').strip() or 'Sin especificar'
        if cap not in entry['capacidades']:
            entry['capacidades'][cap] = {'cantidad': 0, 'precios': []}
        entry['capacidades'][cap]['cantidad'] += 1
        entry['capacidades'][cap]['precios'].append(p_sug)

    referencias_resumen = []
    for ref in sorted(resumen_refs_map.keys()):
        entry = resumen_refs_map[ref]
        p_act = entry['precios_activos']
        caps_list = []
        for cap_name in sorted(entry['capacidades'].keys()):
            c_info = entry['capacidades'][cap_name]
            caps_list.append({
                'capacidad': cap_name,
                'cantidad': c_info['cantidad'],
                'precio_min': int(min(c_info['precios'])) if c_info['precios'] else 0,
                'precio_max': int(max(c_info['precios'])) if c_info['precios'] else 0,
            })
        referencias_resumen.append({
            'referencia': ref,
            'cantidad_activos': entry['cantidad_activos'],
            'precio_min_activo': int(min(p_act)) if p_act else 0,
            'precio_max_activo': int(max(p_act)) if p_act else 0,
            'capacidades': caps_list
        })

    locales_vecinos_recientes = []
    try:
        rows_lv = db.session.query(Maneo.local_vecino).order_by(Maneo.fecha_prestamo.desc()).limit(50).all()
        vistos_lv = set()
        for (lv_raw,) in rows_lv:
            lv = (lv_raw or '').strip()
            if lv and lv.lower() not in vistos_lv:
                vistos_lv.add(lv.lower())
                locales_vecinos_recientes.append(lv)
            if len(locales_vecinos_recientes) >= 10:
                break
    except Exception:
        pass

    return render_template('celulares/inventario.html', 
                           tipo_modulo=tipo_inv,
                           celulares=paginacion.items,
                           paginacion=paginacion,
                           q=q,
                           referencias_seleccionadas=referencias_seleccionadas,
                           referencia=referencias_seleccionadas[0] if len(referencias_seleccionadas) == 1 else '',
                           referencias_disponibles=referencias_disponibles,
                           referencias_resumen=referencias_resumen,
                           estado=estado,
                           sede_filtro=sede_filtro,
                           stock_activo=stock_activo,
                           costo_total=costo_total,
                           ventas_estimadas=ventas_estimadas,
                           celulares_en_maneo=celulares_en_maneo,
                           celulares_en_soporte=celulares_en_soporte,
                           locales_vecinos_recientes=locales_vecinos_recientes)

@celulares_bp.route('/prestar/<int:id>', methods=['POST'])
@login_required
def prestar_celular(id):
    celular = Product.query.get_or_404(id)
    if celular.tipo_inventario not in ('celulares', 'tecnologia') and not celular.imei:
        flash('El producto seleccionado no es un dispositivo válido.', 'danger')
        return redirect(url_for('celulares_bp.inventario'))

    if celular.cantidad_stock <= 0:
        flash(f'El celular "{celular.nombre}" no tiene unidades disponibles en stock para prestar.', 'danger')
        return redirect(url_for('celulares_bp.inventario'))

    local_vecino = request.form.get('local_vecino', '').strip()
    if not local_vecino:
        flash('Debes indicar el nombre del local vecino o persona que recibe el celular.', 'danger')
        return redirect(url_for('celulares_bp.inventario'))

    try:
        stock_anterior = celular.cantidad_stock
        celular.cantidad_stock -= 1

        precio_maneo_raw = (request.form.get('precio_maneo') or '').replace(',', '').replace('.', '').replace('$', '').strip()
        if precio_maneo_raw.isdigit() and float(precio_maneo_raw) >= 0:
            precio_maneo_val = float(precio_maneo_raw)
        else:
            precio_maneo_val = float(celular.obtener_precio_maneo())

        nuevo_maneo = Maneo(
            product_id=celular.id,
            local_vecino=local_vecino,
            cantidad=1,
            precio_maneo=precio_maneo_val,
            estado='PENDIENTE'
        )
        db.session.add(nuevo_maneo)

        ajuste = StockAdjustment(
            product_id=celular.id,
            admin_id=current_user.id,
            tipo_movimiento=f'Préstamo (Maneo) a {local_vecino} [IMEI: {celular.imei or celular.sku}]',
            stock_anterior=stock_anterior,
            stock_nuevo=celular.cantidad_stock
        )
        db.session.add(ajuste)

        db.session.commit()
        flash(f'Celular {celular.nombre} (IMEI: {celular.imei}) entregado como préstamo a "{local_vecino}".', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el préstamo del celular: {str(e)}', 'danger')

    return redirect(url_for(_inventario_redirect_endpoint(celular.tipo_inventario), estado='maneo'))


from sqlalchemy.exc import IntegrityError

@celulares_bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
@admin_or_vendedor_required
def nuevo_celular():
    tipo_modulo = request.values.get('tipo', 'celulares').strip()
    if tipo_modulo not in ('celulares', 'tecnologia'):
        tipo_modulo = 'celulares'

    if request.method == 'POST':
        marca = request.form.get('marca', '').strip()
        modelo_celular = request.form.get('modelo_celular', '').strip()
        color = request.form.get('color', '').strip()
        bateria = request.form.get('bateria', '').strip()
        memoria = request.form.get('memoria', '').strip()
        imei = request.form.get('imei', '').strip() or None
        imei2 = request.form.get('imei2', '').strip() or None
        proveedor = request.form.get('proveedor', '').strip()
        inventario = request.form.get('inventario', '').strip()
        sede = (request.form.get('sede') or obtener_sede_operativa(current_user)).strip()

        if imei:
            existente = Product.query.filter_by(imei=imei).first()
            if existente:
                flash(f'El IMEI "{imei}" ya se encuentra registrado en el sistema (Producto: {existente.nombre}). No se pueden duplicar IMEIs.', 'danger')
                return render_template('celulares/form_celular.html', celular=None, tipo_modulo=tipo_modulo)
        
        precio_costo_str = request.form.get('precio_costo', '0').replace(',', '')
        precio_sugerido_str = request.form.get('precio_sugerido', '0').replace(',', '')
        precio_minimo_str = request.form.get('precio_minimo', '0').replace(',', '')
        precio_maneo_str = request.form.get('precio_maneo', '').replace(',', '').replace('.', '').strip()
        costo_val = float(precio_costo_str) if precio_costo_str else 0.0
        maneo_val = resolver_precio_maneo(precio_maneo_str, costo_val)
        
        default_disp = 'Computador' if tipo_modulo == 'tecnologia' else 'Celular'
        tipo_dispositivo = request.form.get('tipo_dispositivo', default_disp).strip()
        if tipo_dispositivo and tipo_dispositivo != 'Otro':
            nombre_completo = f"{tipo_dispositivo} {marca} {modelo_celular} {color} {memoria}".strip()
        else:
            nombre_completo = f"{marca} {modelo_celular} {color} {memoria}".strip()
            
        prefijo_sku = 'TEC' if tipo_modulo == 'tecnologia' else 'CEL'
        sku_base = f"{prefijo_sku}-{datetime.now().strftime('%Y%m%d%H%M%S')}"

        imagen_filename = None
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                filename = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{filename}"
                upload_folder = current_app.config['UPLOAD_FOLDER']
                if not os.path.exists(upload_folder):
                    os.makedirs(upload_folder)
                file.save(os.path.join(upload_folder, filename))
                imagen_filename = filename
        
        nuevo = Product(
            nombre=nombre_completo,
            sku=sku_base,
            tipo_inventario=tipo_modulo,
            sede=sede,
            cantidad_stock=1, # Siempre 1 porque es un registro único
            precio_costo=costo_val,
            precio_minimo=float(precio_minimo_str) if precio_minimo_str else 0.0,
            precio_maneo=maneo_val,
            precio_sugerido=float(precio_sugerido_str) if precio_sugerido_str else 0.0,
            marca=marca,
            modelo_celular=modelo_celular,
            color=color,
            bateria=bateria,
            memoria=memoria,
            imei=imei,
            imei2=imei2,
            proveedor=proveedor,
            inventario=inventario,
            imagen=imagen_filename
        )
        
        try:
            db.session.add(nuevo)
            db.session.commit()
            flash(f'{tipo_dispositivo} ingresado al inventario exitosamente.', 'success')
            return redirect(url_for(_inventario_redirect_endpoint(tipo_modulo)))
            
        except IntegrityError:
            db.session.rollback()
            flash(f'El IMEI "{imei}" ya existe registrado en la base de datos.', 'danger')
        except Exception as e:
            db.session.rollback()
            flash(f'Error al registrar el dispositivo: {str(e)}', 'danger')

    return render_template('celulares/form_celular.html', celular=None, tipo_modulo=tipo_modulo)

@celulares_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_required
@permiso_required('inv_editar')
def editar_celular(id):
    celular = Product.query.get_or_404(id)
    if celular.tipo_inventario not in ('celulares', 'tecnologia'):
        flash('El producto seleccionado no pertenece a este inventario.', 'danger')
        return redirect(url_for('celulares_bp.inventario'))
    tipo_modulo = celular.tipo_inventario
        
    if request.method == 'POST':
        imei_val = request.form.get('imei', '').strip() or None
        imei2_val = request.form.get('imei2', '').strip() or None

        if imei_val:
            existente = Product.query.filter(Product.imei == imei_val, Product.id != id).first()
            if existente:
                flash(f'El IMEI "{imei_val}" ya pertenece a otro dispositivo registrado ({existente.nombre}).', 'danger')
                return render_template('celulares/form_celular.html', celular=celular, tipo_modulo=tipo_modulo)

        celular.marca = request.form.get('marca', '').strip()
        celular.modelo_celular = request.form.get('modelo_celular', '').strip()
        celular.color = request.form.get('color', '').strip()
        celular.bateria = request.form.get('bateria', '').strip()
        celular.memoria = request.form.get('memoria', '').strip()
        celular.imei = imei_val
        celular.imei2 = imei2_val
        celular.proveedor = request.form.get('proveedor', '').strip()
        celular.inventario = request.form.get('inventario', '').strip()
        if request.form.get('sede'):
            celular.sede = request.form.get('sede').strip()
        
        tipo_dispositivo = request.form.get('tipo_dispositivo', 'Celular').strip()
        if tipo_dispositivo and tipo_dispositivo != 'Otro':
            celular.nombre = f"{tipo_dispositivo} {celular.marca} {celular.modelo_celular} {celular.color} {celular.memoria}".strip()
        else:
            celular.nombre = f"{celular.marca} {celular.modelo_celular} {celular.color} {celular.memoria}".strip()
            
        precio_costo_str = request.form.get('precio_costo', '0').replace(',', '')
        precio_sugerido_str = request.form.get('precio_sugerido', '0').replace(',', '')
        precio_minimo_str = request.form.get('precio_minimo', '0').replace(',', '')
        precio_maneo_str = request.form.get('precio_maneo', '').replace(',', '').replace('.', '').strip()
        
        costo_val = float(precio_costo_str) if precio_costo_str else 0.0
        celular.precio_costo = costo_val
        celular.precio_minimo = float(precio_minimo_str) if precio_minimo_str else 0.0
        celular.precio_maneo = resolver_precio_maneo(precio_maneo_str, costo_val)
        celular.precio_sugerido = float(precio_sugerido_str) if precio_sugerido_str else 0.0
        
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                filename = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{filename}"
                upload_folder = current_app.config['UPLOAD_FOLDER']
                if not os.path.exists(upload_folder):
                    os.makedirs(upload_folder)
                file.save(os.path.join(upload_folder, filename))
                celular.imagen = filename
            
        try:
            db.session.commit()
            flash('Dispositivo actualizado exitosamente.', 'success')
            return redirect(url_for(_inventario_redirect_endpoint(tipo_modulo)))
        except IntegrityError:
            db.session.rollback()
            flash(f'El IMEI "{imei_val}" ya pertenece a otro dispositivo registrado.', 'danger')
        except Exception as e:
            db.session.rollback()
            flash(f'Error al actualizar: {str(e)}', 'danger')
            
    return render_template('celulares/form_celular.html', celular=celular, tipo_modulo=tipo_modulo)

@celulares_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_required('inv_editar')
def eliminar_celular(id):
    celular = Product.query.get_or_404(id)
    if celular.tipo_inventario not in ('celulares', 'tecnologia'):
        flash('No es un dispositivo válido de este módulo', 'danger')
        return redirect(url_for('celulares_bp.inventario'))
    tipo_modulo = celular.tipo_inventario
        
    if celular.detalles_venta:
        flash('No se puede eliminar porque ya tiene ventas asociadas.', 'danger')
        return redirect(url_for(_inventario_redirect_endpoint(tipo_modulo)))
        
    
    try:
        db.session.delete(celular)
        db.session.commit()
        flash('Dispositivo eliminado exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar el dispositivo: {str(e)}', 'danger')
        
    return redirect(url_for(_inventario_redirect_endpoint(tipo_modulo)))
        
@celulares_bp.route('/editar_masivo', methods=['POST'])
@login_required
@admin_required
def editar_masivo_celulares():
    ids_raw = request.form.getlist('celular_ids')
    # También soportar IDs separados por coma si vienen de un solo campo
    if not ids_raw and request.form.get('celular_ids_str'):
        ids_raw = [x.strip() for x in request.form.get('celular_ids_str').split(',') if x.strip()]
        
    nueva_marca = request.form.get('nueva_marca', '').strip()
    nueva_referencia = request.form.get('nueva_referencia', '').strip()

    if not ids_raw:
        flash('No se seleccionó ningún equipo para la edición masiva.', 'warning')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    if not nueva_marca and not nueva_referencia:
        flash('Debes indicar al menos una nueva Marca o Referencia.', 'warning')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    try:
        ids = [int(i) for i in ids_raw]
    except ValueError:
        flash('Identificadores de equipos inválidos.', 'danger')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    equipos = Product.query.filter(Product.id.in_(ids), Product.tipo_inventario.in_(['celulares', 'tecnologia'])).all()

    if not equipos:
        flash('No se encontraron los equipos seleccionados en la base de datos.', 'danger')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    actualizados = 0
    for eq in equipos:
        if nueva_marca:
            eq.marca = nueva_marca
        if nueva_referencia:
            eq.modelo_celular = nueva_referencia

        # Reconstruir el nombre descriptivo respetando tipo, color y memoria
        nombre_base = eq.nombre or ''
        tipo = 'Celular'
        for prefijo in ['Computador', 'Laptop', 'Tablet', 'iPad', 'Gafas Inteligentes', 'Smartwatch', 'Reloj', 'Consola', 'Otro', 'Celular']:
            if nombre_base.startswith(prefijo):
                tipo = prefijo
                break

        partes = []
        if tipo and tipo != 'Otro':
            partes.append(tipo)
        if eq.marca:
            partes.append(eq.marca)
        if eq.modelo_celular:
            partes.append(eq.modelo_celular)
        if eq.color:
            partes.append(eq.color)
        if eq.memoria:
            partes.append(eq.memoria)

        eq.nombre = ' '.join(partes).strip()
        actualizados += 1

    try:
        db.session.commit()
        flash(f'¡Se actualizaron exitosamente {actualizados} equipos de forma masiva!', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al realizar la actualización masiva: {str(e)}', 'danger')

    return redirect(request.referrer or url_for('celulares_bp.inventario'))


@celulares_bp.route('/precio-masivo-referencia', methods=['POST'])
@login_required
@admin_required
def precio_masivo_referencia():
    referencia = request.form.get('referencia', '').strip()
    capacidad = request.form.get('capacidad', '').strip()
    precio_raw = request.form.get('nuevo_precio_sugerido', '').replace(',', '').replace('.', '').strip()
    solo_activos = request.form.get('solo_activos') == 'on'

    if not referencia:
        flash('Debes seleccionar una referencia de celular.', 'warning')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    try:
        nuevo_precio = Decimal(precio_raw)
        if nuevo_precio <= 0:
            raise ValueError('Precio debe ser mayor a cero')
    except Exception:
        flash('Debes ingresar un precio sugerido válido mayor a 0.', 'danger')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    tipo_modulo = request.form.get('tipo_modulo', 'celulares').strip()
    if tipo_modulo not in ('celulares', 'tecnologia'):
        tipo_modulo = 'celulares'

    query = Product.query.filter(
        Product.tipo_inventario == tipo_modulo,
        Product.modelo_celular == referencia
    )
    if capacidad and capacidad != 'TODAS':
        if capacidad == 'Sin especificar':
            query = query.filter(or_(Product.memoria == None, Product.memoria == ''))
        else:
            query = query.filter(Product.memoria == capacidad)
    if solo_activos:
        query = query.filter(Product.cantidad_stock > 0)

    equipos = query.all()
    if not equipos:
        flash(f'No se encontraron celulares{" activos" if solo_activos else ""} con la referencia "{referencia}".', 'warning')
        return redirect(request.referrer or url_for('celulares_bp.inventario'))

    try:
        for eq in equipos:
            eq.precio_sugerido = nuevo_precio
        db.session.commit()
        precio_fmt = f"${int(nuevo_precio):,}".replace(',', '.')
        flash(f'Precio sugerido actualizado a {precio_fmt} para {len(equipos)} celular(es) de referencia "{referencia}".', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar precios masivamente: {str(e)}', 'danger')

    return redirect(request.referrer or url_for('celulares_bp.inventario'))

def _verificar_acceso_clientes():
    return current_user.rol == 'admin' or current_user.tiene_permiso('clientes') or current_user.rol in ('bodega', 'vendedor_bodega')


@celulares_bp.route('/clientes')
@login_required
def clientes():
    if not _verificar_acceso_clientes():
        abort(403)

    clientes_cuenta = Cliente.query.order_by(Cliente.nombre_o_razon_social.asc()).all()
    docs_cuentas = {c.documento_o_nit: c.id for c in clientes_cuenta if c.documento_o_nit}

    # Compradores históricos POS (SaleClient) para mantener CRM/Garantías
    subquery = db.session.query(
        db.func.max(SaleClient.id)
    ).group_by(SaleClient.documento).subquery()
    compradores_pos = SaleClient.query.filter(
        SaleClient.id.in_(subquery)
    ).order_by(SaleClient.nombre.asc()).all()

    cartera_total = sum((Decimal(str(c.deuda_total or 0)) for c in clientes_cuenta if (c.deuda_total or 0) > 0), Decimal('0'))
    clientes_con_deuda = sum(1 for c in clientes_cuenta if (c.deuda_total or 0) > 0)

    return render_template(
        'celulares/clientes.html',
        clientes_cuenta=clientes_cuenta,
        compradores_pos=compradores_pos,
        docs_cuentas=docs_cuentas,
        cartera_total=cartera_total,
        clientes_con_deuda=clientes_con_deuda
    )


@celulares_bp.route('/clientes/detalle/<documento>')
@login_required
def detalle_cliente(documento):
    if not _verificar_acceso_clientes():
        abort(403)
    registros = SaleClient.query.filter_by(documento=documento).order_by(SaleClient.id.desc()).all()
    if not registros:
        flash('Cliente no encontrado en historial de compras.', 'warning')
        return redirect(url_for('celulares_bp.clientes'))
    cliente_info = registros[0]
    cuenta_cliente = Cliente.query.filter_by(documento_o_nit=documento).first()
    return render_template(
        'celulares/detalle_cliente.html',
        cliente=cliente_info,
        registros=registros,
        cuenta_cliente=cuenta_cliente
    )


@celulares_bp.route('/api/cliente/buscar')
@login_required
def api_buscar_cliente():
    documento = request.args.get('documento', '').strip()
    if not documento:
        return jsonify({'encontrado': False})
    cliente = SaleClient.query.filter_by(documento=documento).order_by(SaleClient.id.desc()).first()
    if cliente:
        return jsonify({
            'encontrado': True,
            'nombre': cliente.nombre,
            'telefono': cliente.telefono,
            'email': cliente.email or '',
            'direccion': cliente.direccion or ''
        })
    cuenta = Cliente.query.filter_by(documento_o_nit=documento).first()
    if cuenta:
        return jsonify({
            'encontrado': True,
            'nombre': cuenta.nombre_o_razon_social,
            'telefono': cuenta.telefono,
            'email': cuenta.email or '',
            'direccion': cuenta.direccion or ''
        })
    return jsonify({'encontrado': False})


@celulares_bp.route('/api/clientes', methods=['GET'])
@login_required
def api_listar_clientes():
    if not _verificar_acceso_clientes():
        return jsonify({'error': 'Acceso denegado'}), 403
    q = (request.args.get('q') or '').strip()
    query = Cliente.query
    if q:
        patron = f"%{q}%"
        query = query.filter(or_(
            Cliente.nombre_o_razon_social.ilike(patron),
            Cliente.documento_o_nit.ilike(patron),
            Cliente.telefono.ilike(patron)
        ))
    clientes_lista = query.order_by(Cliente.nombre_o_razon_social.asc()).limit(100).all()
    return jsonify([
        {
            'id': c.id,
            'nombre': c.nombre_o_razon_social,
            'documento': c.documento_o_nit,
            'telefono': c.telefono,
            'email': c.email or '',
            'direccion': c.direccion or '',
            'deuda_total': float(c.deuda_total or 0),
            'estado_global': c.estado_global
        }
        for c in clientes_lista
    ])


@celulares_bp.route('/api/notificaciones-vencimientos', methods=['GET'])
@login_required
def api_notificaciones_vencimientos():
    if not _verificar_acceso_clientes():
        return jsonify({'total_vencidas': 0, 'todas': [], 'pendientes_toast': []})

    hoy = obtener_hora_bogota().date()
    facturas_vencidas = FacturaBodega.query.join(Cliente).filter(
        FacturaBodega.modalidad == 'credito',
        FacturaBodega.estado != 'Pagado',
        FacturaBodega.fecha_vencimiento.isnot(None),
        FacturaBodega.fecha_vencimiento <= hoy
    ).order_by(FacturaBodega.fecha_vencimiento.asc()).all()

    todas = []
    pendientes_toast = []
    for f in facturas_vencidas:
        saldo = float(f.saldo_pendiente or 0)
        if saldo <= 0:
            continue
        dias_mora = (hoy - f.fecha_vencimiento).days
        item = {
            'factura_id': f.id,
            'numero_factura': f.numero_factura,
            'cliente_id': f.cliente_id,
            'cliente_nombre': f.cliente.nombre_o_razon_social if f.cliente else 'Cliente',
            'telefono': f.cliente.telefono if f.cliente else '',
            'saldo_pendiente': saldo,
            'fecha_vencimiento': f.fecha_vencimiento.strftime('%d/%m/%Y'),
            'dias_mora': dias_mora,
            'estado_texto': 'Vence hoy' if dias_mora == 0 else f'Vencida hace {dias_mora} día(s)',
            'notificacion_vista': bool(f.notificacion_vencimiento_vista),
            'cuenta_url': url_for('celulares_bp.gestion_cuenta', cliente_id=f.cliente_id)
        }
        todas.append(item)
        if not f.notificacion_vencimiento_vista:
            pendientes_toast.append(item)

    return jsonify({
        'total_vencidas': len(todas),
        'todas': todas,
        'pendientes_toast': pendientes_toast
    })


@celulares_bp.route('/api/notificaciones-vencimientos/<int:factura_id>/marcar-vista', methods=['POST'])
@login_required
def marcar_vencimiento_visto(factura_id):
    if not _verificar_acceso_clientes():
        return jsonify({'error': 'Acceso denegado'}), 403
    f = FacturaBodega.query.get_or_404(factura_id)
    f.notificacion_vencimiento_vista = True
    db.session.commit()
    return jsonify({'success': True})


@celulares_bp.route('/clientes/crear', methods=['POST'])
@login_required
def crear_cliente():
    if not _verificar_acceso_clientes():
        if request.is_json:
            return jsonify({'error': 'Acceso denegado'}), 403
        abort(403)

    if request.is_json:
        data = request.get_json(silent=True) or {}
        nombre = (data.get('nombre') or '').strip()
        documento = (data.get('documento') or '').strip()
        telefono = (data.get('telefono') or '').strip()
        email = (data.get('email') or '').strip() or None
        direccion = (data.get('direccion') or '').strip() or None
    else:
        nombre = (request.form.get('nombre') or '').strip()
        documento = (request.form.get('documento') or '').strip()
        telefono = (request.form.get('telefono') or '').strip()
        email = (request.form.get('email') or '').strip() or None
        direccion = (request.form.get('direccion') or '').strip() or None

    if not nombre or not documento or not telefono:
        msg = 'Nombre, Documento/NIT y Teléfono son obligatorios.'
        if request.is_json:
            return jsonify({'error': msg}), 400
        flash(msg, 'danger')
        return redirect(url_for('celulares_bp.clientes'))

    existente = Cliente.query.filter_by(documento_o_nit=documento).first()
    if existente:
        msg = f'Ya existe un cliente registrado con el documento {documento} ({existente.nombre_o_razon_social}).'
        if request.is_json:
            return jsonify({'error': msg, 'cliente_id': existente.id}), 400
        flash(msg, 'warning')
        return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=existente.id))

    try:
        nuevo = Cliente(
            nombre_o_razon_social=nombre,
            documento_o_nit=documento,
            telefono=telefono,
            email=email,
            direccion=direccion,
            creado_por_id=current_user.id
        )
        db.session.add(nuevo)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        if request.is_json:
            return jsonify({'error': f'Error al crear cliente: {str(e)}'}), 500
        flash('Error al registrar el cliente.', 'danger')
        return redirect(url_for('celulares_bp.clientes'))

    if request.is_json:
        return jsonify({
            'success': True,
            'cliente': {
                'id': nuevo.id,
                'nombre': nuevo.nombre_o_razon_social,
                'documento': nuevo.documento_o_nit,
                'telefono': nuevo.telefono,
                'email': nuevo.email or '',
                'direccion': nuevo.direccion or '',
                'deuda_total': 0.0,
                'estado_global': nuevo.estado_global
            }
        }), 201

    flash(f'Cliente "{nuevo.nombre_o_razon_social}" registrado exitosamente.', 'success')
    return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=nuevo.id))


@celulares_bp.route('/clientes/<int:cliente_id>/editar', methods=['POST'])
@login_required
def editar_cliente(cliente_id):
    if not _verificar_acceso_clientes():
        abort(403)
    cliente = Cliente.query.get_or_404(cliente_id)
    nombre = (request.form.get('nombre') or '').strip()
    documento = (request.form.get('documento') or '').strip()
    telefono = (request.form.get('telefono') or '').strip()
    email = (request.form.get('email') or '').strip() or None
    direccion = (request.form.get('direccion') or '').strip() or None

    if not nombre or not documento or not telefono:
        flash('Nombre, Documento y Teléfono son obligatorios.', 'danger')
        return redirect(request.referrer or url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))

    dup = Cliente.query.filter_by(documento_o_nit=documento).first()
    if dup and dup.id != cliente.id:
        flash(f'Otro cliente ya usa el documento {documento}.', 'warning')
        return redirect(request.referrer or url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))

    try:
        cliente.nombre_o_razon_social = nombre
        cliente.documento_o_nit = documento
        cliente.telefono = telefono
        cliente.email = email
        cliente.direccion = direccion
        db.session.commit()
        flash(f'Datos de "{cliente.nombre_o_razon_social}" actualizados.', 'success')
    except Exception:
        db.session.rollback()
        flash('Error al actualizar el cliente.', 'danger')

    return redirect(request.referrer or url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))


@celulares_bp.route('/clientes/<int:cliente_id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_cliente(cliente_id):
    cliente = Cliente.query.get_or_404(cliente_id)
    if (cliente.deuda_total or 0) > 0:
        flash(f'No se puede eliminar a "{cliente.nombre_o_razon_social}" porque tiene una deuda pendiente de ${cliente.deuda_total:,.0f}.', 'danger')
        return redirect(url_for('celulares_bp.clientes'))
    try:
        for f in list(cliente.facturas):
            db.session.delete(f)
        for a in list(cliente.abonos):
            db.session.delete(a)
        db.session.delete(cliente)
        db.session.commit()
        flash('Cliente eliminado correctamente.', 'success')
    except Exception:
        db.session.rollback()
        flash('Error al eliminar el cliente.', 'danger')
    return redirect(url_for('celulares_bp.clientes'))


def _generar_token_cuenta_cliente(cliente_id):
    from itsdangerous import URLSafeSerializer
    s = URLSafeSerializer(current_app.config['SECRET_KEY'], salt='cuenta-cliente-ssc')
    return s.dumps({'cliente_id': int(cliente_id)})


def construir_whatsapp_cuenta(cliente, ultimo_abono=None, ultima_factura=None):
    import re
    from urllib.parse import quote
    token = _generar_token_cuenta_cliente(cliente.id)
    public_url = url_for('celulares_bp.cuenta_publica', token=token, _external=True)
    deuda = float(cliente.deuda_total or 0)

    facturas_pend = [
        f for f in (cliente.facturas or [])
        if f.modalidad == 'credito' and f.estado != 'Pagado' and float(f.saldo_pendiente or 0) > 0
    ]
    fechas_venc = [f.fecha_vencimiento for f in facturas_pend if f.fecha_vencimiento]
    proximo_venc = min(fechas_venc) if fechas_venc else None

    if deuda <= 0:
        detalle_pago = f"Confirmamos tu pago/abono de ${float(ultimo_abono.monto):,.0f}. " if ultimo_abono else ""
        mensaje = (
            f"Hola {cliente.nombre_o_razon_social}, te saludamos de SSC STORE.\n"
            f"{detalle_pago}Tu cuenta está completamente al día (Paz y salvo ✅).\n"
            f"Consulta tu estado de cuenta aquí: {public_url}"
        )
    else:
        if ultimo_abono:
            intro = f"Confirmamos tu pago/abono de ${float(ultimo_abono.monto):,.0f}."
        elif ultima_factura:
            intro = f"Se registró tu crédito #{ultima_factura.numero_factura} por ${float(ultima_factura.monto_total):,.0f}."
        else:
            intro = "Te compartimos el resumen actualizado de tu cuenta."
        linea_venc = f"\nFecha límite de pago: {proximo_venc.strftime('%d/%m/%Y')}." if proximo_venc else ""
        mensaje = (
            f"Hola {cliente.nombre_o_razon_social}, te saludamos de SSC STORE.\n"
            f"{intro}\n"
            f"Saldo pendiente actual: ${deuda:,.0f}.{linea_venc}\n"
            f"Consulta tus facturas y pagos en tiempo real aquí: {public_url}"
        )

    digits = re.sub(r'\D', '', cliente.telefono or '')
    if len(digits) == 10:
        digits = f"57{digits}"
    base_wa = f"https://wa.me/{digits}" if digits else "https://wa.me/"
    return {
        'whatsapp_url': f"{base_wa}?text={quote(mensaje)}",
        'public_url': public_url,
        'mensaje': mensaje,
        'esta_paz_y_salvo': (deuda <= 0),
        'proximo_vencimiento': proximo_venc,
    }


@celulares_bp.route('/cuenta/publica/<token>', methods=['GET'])
def cuenta_publica(token):
    from itsdangerous import URLSafeSerializer, BadSignature
    s = URLSafeSerializer(current_app.config['SECRET_KEY'], salt='cuenta-cliente-ssc')
    try:
        data = s.loads(token)
        cliente_id = int(data['cliente_id'])
    except (BadSignature, KeyError, TypeError, ValueError):
        abort(404)

    cliente = Cliente.query.get_or_404(cliente_id)
    ahora = obtener_hora_bogota()
    hoy_date = ahora.date()
    facturas_pendientes = sorted(
        [f for f in cliente.facturas if f.modalidad == 'credito' and f.estado != 'Pagado' and float(f.saldo_pendiente or 0) > 0],
        key=lambda f: f.fecha_vencimiento or datetime.max.date()
    )
    fechas_venc = [f.fecha_vencimiento for f in facturas_pendientes if f.fecha_vencimiento]
    proximo_vencimiento = min(fechas_venc) if fechas_venc else None
    tiene_vencidas = any(f.fecha_vencimiento and f.fecha_vencimiento < hoy_date for f in facturas_pendientes)
    abonos = sorted(cliente.abonos, key=lambda a: a.fecha_abono or datetime.min, reverse=True)

    return render_template(
        'celulares/cuenta_publica.html',
        cliente=cliente,
        deuda_total=float(cliente.deuda_total or 0),
        facturas_pendientes=facturas_pendientes,
        proximo_vencimiento=proximo_vencimiento,
        tiene_vencidas=tiene_vencidas,
        abonos=abonos,
        ahora=ahora,
        hoy_date=hoy_date
    )


@celulares_bp.route('/clientes/<int:cliente_id>/cuenta')
@login_required
def gestion_cuenta(cliente_id):
    if not _verificar_acceso_clientes():
        abort(403)
    cliente = Cliente.query.get_or_404(cliente_id)
    facturas = sorted(
        cliente.facturas,
        key=lambda f: f.fecha_subida or datetime.min,
        reverse=True
    )
    abonos = sorted(
        cliente.abonos,
        key=lambda a: a.fecha_abono or datetime.min,
        reverse=True
    )
    sede_activa = obtener_sede_activa(current_user)
    q_prod = Product.query.filter(Product.tipo_inventario.in_(['tienda', 'celulares', 'tecnologia']))
    if sede_activa != SEDE_GLOBAL:
        q_prod = q_prod.filter(Product.sede == sede_activa)
    productos = [p for p in q_prod.order_by(Product.nombre.asc()).all() if p.total_stock > 0]
    sale_client_registros = SaleClient.query.filter_by(documento=cliente.documento_o_nit).order_by(SaleClient.id.desc()).all()
    wa_info = construir_whatsapp_cuenta(
        cliente,
        ultimo_abono=(abonos[0] if abonos else None),
        ultima_factura=(facturas[0] if facturas else None)
    )

    return render_template(
        'celulares/gestion_cuenta.html',
        cliente=cliente,
        facturas=facturas,
        abonos=abonos,
        productos=productos,
        sale_client_registros=sale_client_registros,
        wa_info=wa_info,
        mostrar_wa_modal=(request.args.get('wa') == '1'),
        hoy=obtener_hora_bogota().strftime('%Y-%m-%d'),
        hoy_date=obtener_hora_bogota().date()
    )


@celulares_bp.route('/clientes/<int:cliente_id>/cargar_factura', methods=['POST'])
@login_required
def cargar_factura_cliente(cliente_id):
    if not _verificar_acceso_clientes():
        abort(403)
    cliente = Cliente.query.get_or_404(cliente_id)

    modo_factura = (request.form.get('modo_factura') or 'manual').strip()
    num_factura = (request.form.get('numero_factura') or '').strip().upper()
    modalidad = (request.form.get('modalidad') or 'credito').strip()
    if modalidad not in ('credito', 'contado'):
        modalidad = 'credito'
    observacion = (request.form.get('observacion') or '').strip() or None
    fecha_str = (request.form.get('fecha_factura') or '').strip()
    fecha_venc_str = (request.form.get('fecha_vencimiento') or '').strip()

    fecha_venc_obj = None
    if fecha_venc_str:
        try:
            fecha_venc_obj = datetime.strptime(fecha_venc_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_venc_obj = None

    abono_str = (request.form.get('abono_inicial') or '0').replace('.', '').replace(',', '').strip()
    metodo_abono = (request.form.get('metodo_pago_abono') or 'efectivo').strip()
    try:
        abono_inicial = Decimal(abono_str or '0')
    except Exception:
        abono_inicial = Decimal('0')

    ahora = obtener_hora_bogota()
    fecha_obj = ahora
    if fecha_str:
        try:
            f_date = datetime.strptime(fecha_str, '%Y-%m-%d')
            fecha_obj = f_date.replace(hour=ahora.hour, minute=ahora.minute, second=ahora.second)
        except ValueError:
            pass

    if not num_factura:
        ult = FacturaBodega.query.order_by(FacturaBodega.id.desc()).first()
        sig = (ult.id + 1) if ult else 1
        num_factura = f"CTA-{sig:05d}"

    archivo_ruta_bd = None
    archivo = request.files.get('archivo_factura')
    if archivo and archivo.filename:
        ext = archivo.filename.rsplit('.', 1)[-1].lower() if '.' in archivo.filename else ''
        if ext not in ('pdf', 'png', 'jpg', 'jpeg', 'webp'):
            flash('Archivo no permitido. Usa PDF o imagen (PNG, JPG, WEBP).', 'danger')
            return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id))
        filename = secure_filename(archivo.filename)
        unique_filename = f"cta_{cliente.id}_{num_factura}_{ahora.strftime('%Y%m%d%H%M%S')}_{filename}"
        upload_path = os.path.join(current_app.config['UPLOAD_FOLDER'], 'facturas')
        os.makedirs(upload_path, exist_ok=True)
        archivo.save(os.path.join(upload_path, unique_filename))
        archivo_ruta_bd = f"uploads/facturas/{unique_filename}"

    try:
        detalles_a_crear = []
        if modo_factura == 'inventario':
            productos_ids = request.form.getlist('producto_id[]')
            variantes_ids = request.form.getlist('variant_id[]')
            cantidades = request.form.getlist('cantidad[]')
            precios_raw = request.form.getlist('precio_unitario[]')

            if not productos_ids or len(productos_ids) != len(cantidades) or len(productos_ids) != len(precios_raw):
                raise ValueError('Debes agregar al menos un producto válido del inventario.')

            monto_total = Decimal('0')
            for idx, p_id_str in enumerate(productos_ids):
                if not p_id_str:
                    continue
                p_id = int(p_id_str)
                cant = int(cantidades[idx] or 0)
                precio_clean = (precios_raw[idx] or '0').replace('.', '').replace(',', '').strip()
                precio_u = Decimal(precio_clean or '0')
                v_id_str = variantes_ids[idx] if idx < len(variantes_ids) else ''
                var_id = int(v_id_str) if v_id_str and str(v_id_str).strip() else None

                if cant <= 0 or precio_u < 0:
                    raise ValueError('Cantidad debe ser mayor a 0 y el precio no puede ser negativo.')

                prod = Product.query.with_for_update().get(p_id)
                if not prod:
                    raise ValueError(f'Producto ID {p_id} no encontrado.')

                if var_id:
                    var = ProductVariant.query.with_for_update().get(var_id)
                    if not var or var.product_id != prod.id:
                        raise ValueError(f'Subcategoría inválida para {prod.nombre}.')
                    if var.cantidad_stock < cant:
                        raise ValueError(f'Stock insuficiente en "{prod.nombre} - {var.nombre_variante}". Disponible: {var.cantidad_stock}.')
                    s_ant = var.cantidad_stock
                    var.cantidad_stock -= cant
                    prod.cantidad_stock = sum(v.cantidad_stock for v in prod.variantes)
                    db.session.add(StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Cargo Cuenta Cliente #{num_factura} ({var.nombre_variante})",
                        stock_anterior=s_ant,
                        stock_nuevo=var.cantidad_stock
                    ))
                else:
                    if prod.cantidad_stock < cant:
                        raise ValueError(f'Stock insuficiente para "{prod.nombre}". Disponible: {prod.cantidad_stock}.')
                    s_ant = prod.cantidad_stock
                    prod.cantidad_stock -= cant
                    db.session.add(StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Cargo Cuenta Cliente #{num_factura}",
                        stock_anterior=s_ant,
                        stock_nuevo=prod.cantidad_stock
                    ))

                monto_total += (precio_u * cant)
                detalles_a_crear.append({
                    'producto_id': prod.id,
                    'variant_id': var_id,
                    'cantidad': cant,
                    'precio_venta': precio_u
                })

            if not detalles_a_crear:
                raise ValueError('Agrega al menos un producto a la factura.')
        else:
            monto_raw = (request.form.get('monto_total') or '0').replace('.', '').replace(',', '').strip()
            try:
                monto_total = Decimal(monto_raw or '0')
            except Exception:
                monto_total = Decimal('0')
            if monto_total <= 0:
                raise ValueError('El monto total de la factura debe ser mayor a $0.')

        if modalidad == 'contado':
            abono_inicial = monto_total
            estado_fact = 'Pagado'
        else:
            if abono_inicial >= monto_total:
                abono_inicial = monto_total
                estado_fact = 'Pagado'
            elif abono_inicial > 0:
                estado_fact = 'Parcial'
            else:
                estado_fact = 'Pendiente'

        nueva_fact = FacturaBodega(
            cliente_id=cliente.id,
            usuario_id=current_user.id,
            numero_factura=num_factura,
            archivo_ruta=archivo_ruta_bd,
            monto_total=monto_total,
            modalidad=modalidad,
            estado=estado_fact,
            observacion=observacion,
            sucursal=obtener_sede_operativa(current_user),
            fecha_vencimiento=fecha_venc_obj,
            fecha_subida=fecha_obj
        )
        db.session.add(nueva_fact)
        db.session.flush()

        for det in detalles_a_crear:
            db.session.add(FacturaBodegaDetalle(
                factura_id=nueva_fact.id,
                producto_id=det['producto_id'],
                variant_id=det['variant_id'],
                cantidad=det['cantidad'],
                precio_venta=det['precio_venta']
            ))

        if abono_inicial > 0:
            db.session.add(AbonoBodega(
                cliente_id=cliente.id,
                factura_id=nueva_fact.id,
                usuario_id=current_user.id,
                monto=abono_inicial,
                metodo_pago=metodo_abono,
                observacion=f"Abono inicial Factura #{num_factura}",
                fecha_abono=fecha_obj
            ))

        db.session.commit()
        flash(f'Factura #{num_factura} por ${float(monto_total):,.0f} cargada a la cuenta de {cliente.nombre_o_razon_social}.', 'success')
        return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id, wa='1'))
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al cargar la factura: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id))


@celulares_bp.route('/clientes/<int:cliente_id>/abono', methods=['POST'])
@login_required
def registrar_abono_cliente(cliente_id):
    if not _verificar_acceso_clientes():
        abort(403)
    cliente = Cliente.query.get_or_404(cliente_id)

    factura_id = request.form.get('factura_id')
    monto_str = (request.form.get('monto_abono') or '0').replace('.', '').replace(',', '').strip()
    metodo_pago = (request.form.get('metodo_pago') or 'efectivo').strip()
    observacion = (request.form.get('observacion') or '').strip()
    fecha_str = (request.form.get('fecha_abono') or '').strip()

    try:
        monto_abono = Decimal(monto_str or '0')
    except Exception:
        monto_abono = Decimal('0')

    if monto_abono <= 0:
        flash('El monto del abono debe ser mayor a $0.', 'danger')
        return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id))

    ahora = obtener_hora_bogota()
    fecha_dt = ahora
    if fecha_str:
        try:
            f_temp = datetime.strptime(fecha_str, '%Y-%m-%d')
            fecha_dt = f_temp.replace(hour=ahora.hour, minute=ahora.minute, second=ahora.second)
        except ValueError:
            pass

    try:
        if factura_id:
            factura = FacturaBodega.query.get_or_404(int(factura_id))
            if factura.cliente_id != cliente.id:
                abort(403)
            if monto_abono > factura.saldo_pendiente:
                flash(f'El monto (${float(monto_abono):,.0f}) supera el saldo pendiente de la factura (${float(factura.saldo_pendiente):,.0f}).', 'danger')
                return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id))

            db.session.add(AbonoBodega(
                cliente_id=cliente.id,
                factura_id=factura.id,
                usuario_id=current_user.id,
                monto=monto_abono,
                metodo_pago=metodo_pago,
                observacion=observacion or f"Abono a Factura #{factura.numero_factura}",
                fecha_abono=fecha_dt
            ))
            db.session.flush()
            factura.estado = 'Pagado' if factura.saldo_pendiente <= 0 else 'Parcial'
            db.session.commit()
            flash(f'Abono de ${float(monto_abono):,.0f} aplicado a la Factura #{factura.numero_factura}.', 'success')
            return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id, wa='1'))
        else:
            # Abono global en cascada de la factura más antigua a la más reciente
            monto_restante = monto_abono
            facturas_pendientes = FacturaBodega.query.filter_by(
                cliente_id=cliente.id, modalidad='credito'
            ).filter(FacturaBodega.estado != 'Pagado').order_by(FacturaBodega.fecha_subida.asc()).all()

            if not facturas_pendientes:
                db.session.add(AbonoBodega(
                    cliente_id=cliente.id,
                    factura_id=None,
                    usuario_id=current_user.id,
                    monto=monto_abono,
                    metodo_pago=metodo_pago,
                    observacion=observacion or "Abono a cuenta (Sin facturas pendientes)",
                    fecha_abono=fecha_dt
                ))
            else:
                for f in facturas_pendientes:
                    if monto_restante <= 0:
                        break
                    deuda = f.saldo_pendiente
                    if deuda <= 0:
                        continue
                    pago_aplicado = min(monto_restante, deuda)
                    obs_item = f"{observacion} | Pago Fac. #{f.numero_factura}" if observacion else f"Abono cuenta Fac. #{f.numero_factura}"
                    db.session.add(AbonoBodega(
                        cliente_id=cliente.id,
                        factura_id=f.id,
                        usuario_id=current_user.id,
                        monto=pago_aplicado,
                        metodo_pago=metodo_pago,
                        observacion=obs_item,
                        fecha_abono=fecha_dt
                    ))
                    monto_restante -= pago_aplicado
                    f.estado = 'Pagado' if pago_aplicado >= deuda else 'Parcial'

                if monto_restante > 0:
                    db.session.add(AbonoBodega(
                        cliente_id=cliente.id,
                        factura_id=None,
                        usuario_id=current_user.id,
                        monto=monto_restante,
                        metodo_pago=metodo_pago,
                        observacion=f"{observacion} (Saldo a favor)" if observacion else "Excedente de abono a cuenta",
                        fecha_abono=fecha_dt
                    ))

            db.session.commit()
            flash(f'Abono de ${float(monto_abono):,.0f} registrado correctamente en la cuenta de {cliente.nombre_o_razon_social}.', 'success')
            return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id, wa='1'))
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el abono: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente.id))


@celulares_bp.route('/abonos/<int:abono_id>/editar', methods=['POST'])
@login_required
def editar_abono_cliente(abono_id):
    abono = AbonoBodega.query.get_or_404(abono_id)
    cliente_id = abono.cliente_id

    monto_str = (request.form.get('monto_abono') or '0').replace('.', '').replace(',', '').strip()
    try:
        monto_nuevo = Decimal(monto_str or '0')
    except Exception:
        monto_nuevo = abono.monto

    metodo_pago = (request.form.get('metodo_pago') or abono.metodo_pago or 'efectivo').strip()
    observacion = (request.form.get('observacion') or '').strip()
    fecha_str = (request.form.get('fecha_abono') or '').strip()

    if monto_nuevo <= 0:
        flash('El monto del abono debe ser mayor a $0.', 'danger')
        return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))

    if abono.factura:
        otros_abonos = sum(a.monto for a in abono.factura.abonos if a.id != abono.id)
        max_permitido = Decimal(abono.factura.monto_total or 0) - Decimal(otros_abonos or 0)
        if monto_nuevo > max_permitido:
            flash(f'El monto supera el saldo pendiente de la factura (${float(max_permitido):,.0f}).', 'danger')
            return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))

    try:
        abono.monto = monto_nuevo
        abono.metodo_pago = metodo_pago
        abono.observacion = observacion

        if fecha_str:
            try:
                nueva_fecha = datetime.strptime(fecha_str, '%Y-%m-%d')
                if abono.fecha_abono:
                    abono.fecha_abono = abono.fecha_abono.replace(
                        year=nueva_fecha.year, month=nueva_fecha.month, day=nueva_fecha.day
                    )
                else:
                    abono.fecha_abono = nueva_fecha
            except ValueError:
                pass

        db.session.commit()

        if abono.factura:
            if abono.factura.saldo_pendiente <= 0:
                abono.factura.estado = 'Pagado'
            elif abono.factura.saldo_pendiente < abono.factura.monto_total:
                abono.factura.estado = 'Parcial'
            else:
                abono.factura.estado = 'Pendiente'
            db.session.commit()

        flash('Abono actualizado correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar el abono: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))


@celulares_bp.route('/abonos/<int:abono_id>/eliminar', methods=['POST'])
@login_required
def eliminar_abono_cliente(abono_id):
    abono = AbonoBodega.query.get_or_404(abono_id)
    cliente_id = abono.cliente_id
    factura = abono.factura

    try:
        db.session.delete(abono)
        db.session.commit()

        if factura:
            if factura.saldo_pendiente <= 0:
                factura.estado = 'Pagado'
            elif factura.saldo_pendiente < factura.monto_total:
                factura.estado = 'Parcial'
            else:
                factura.estado = 'Pendiente'
            db.session.commit()

        flash('Abono eliminado correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar el abono: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))


@celulares_bp.route('/clientes/facturas/<int:factura_id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_factura_cliente(factura_id):
    factura = FacturaBodega.query.get_or_404(factura_id)
    cliente_id = factura.cliente_id
    num_fact = factura.numero_factura

    try:
        for det in factura.detalles:
            if det.producto_id:
                prod = Product.query.with_for_update().get(det.producto_id)
                if prod:
                    if det.variant_id:
                        var = ProductVariant.query.with_for_update().get(det.variant_id)
                        if var:
                            s_ant = var.cantidad_stock
                            var.cantidad_stock += det.cantidad
                            prod.cantidad_stock = sum(v.cantidad_stock for v in prod.variantes)
                            db.session.add(StockAdjustment(
                                product_id=prod.id,
                                admin_id=current_user.id,
                                tipo_movimiento=f"Reintegro Eliminación Factura #{num_fact} ({var.nombre_variante})",
                                stock_anterior=s_ant,
                                stock_nuevo=var.cantidad_stock
                            ))
                    else:
                        s_ant = prod.cantidad_stock
                        prod.cantidad_stock += det.cantidad
                        db.session.add(StockAdjustment(
                            product_id=prod.id,
                            admin_id=current_user.id,
                            tipo_movimiento=f"Reintegro Eliminación Factura #{num_fact}",
                            stock_anterior=s_ant,
                            stock_nuevo=prod.cantidad_stock
                        ))
        db.session.delete(factura)
        db.session.commit()
        flash(f'Factura #{num_fact} eliminada correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar la factura: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_id))

@celulares_bp.route('/venta', methods=['GET', 'POST'])
@login_required
def venta():
    # Mostrar solo celulares que están en stock
    celulares_disponibles = Product.query.filter(
        Product.tipo_inventario.in_(['celulares', 'tecnologia']),
        Product.cantidad_stock > 0
    ).all()
    
    if request.method == 'POST':
        celular_id = request.form.get('celular_id')
        precio_venta_final = float(request.form.get('precio_venta_final', 0.0))
        
        # Pagos mixtos
        metodos_pago = request.form.getlist('metodo_pago[]')
        montos_pago = request.form.getlist('monto_pago[]')
        
        if not celular_id or not metodos_pago or not montos_pago:
            flash('Datos incompletos para la venta.', 'danger')
            return redirect(url_for('celulares_bp.venta'))
            
        celular = Product.query.get(celular_id)
        if not celular or celular.cantidad_stock < 1:
            flash('El celular seleccionado no está disponible en stock.', 'danger')
            return redirect(url_for('celulares_bp.venta'))
            
        if precio_venta_final < float(celular.precio_minimo) and current_user.rol != 'admin':
            flash(f'El precio de venta no puede ser menor al mínimo permitido (${celular.precio_minimo:,.2f}).', 'danger')
            return redirect(url_for('celulares_bp.venta'))
            
        # Crear la Venta General (Se registrará en cajas)
        nueva_venta = Sale(
            vendedor_id=current_user.id,
            monto_total=precio_venta_final,
            # metode_pago is legacy, we can put the primary one or 'mixto'
            metodo_pago=metodos_pago[0] if len(metodos_pago) == 1 else 'mixto',
            tipo_venta='celulares'
        )
        db.session.add(nueva_venta)
        db.session.flush()
        
        # Registrar pagos
        suma_pagos = 0.0
        for mp, monto in zip(metodos_pago, montos_pago):
            monto_float = float(monto)
            if monto_float > 0:
                pago = SalePayment(
                    sale_id=nueva_venta.id,
                    metodo_pago=mp,
                    monto=monto_float
                )
                db.session.add(pago)
                suma_pagos += monto_float
                
        if abs(suma_pagos - precio_venta_final) > 0.01:
            db.session.rollback()
            flash('La suma de los métodos de pago no coincide con el total de la venta.', 'danger')
            return redirect(url_for('celulares_bp.venta'))
            
        # Registrar detalle
        detalle = SaleDetail(
            sale_id=nueva_venta.id,
            product_id=celular.id,
            cantidad_vendida=1,
            precio_venta_final=precio_venta_final
        )
        db.session.add(detalle)
        
        # Descontar stock
        celular.cantidad_stock -= 1

        # Registrar en Módulo de Pérdidas si administrador vendió por debajo del costo
        if current_user.rol == 'admin':
            registrar_perdida_si_aplica(
                producto=celular,
                variante=None,
                cantidad=1,
                precio_venta_final=precio_venta_final,
                usuario=current_user,
                sale_id=nueva_venta.id
            )

        # Registrar factura al proveedor si corresponde
        if celular.proveedor:
            from models import Provider, ProviderInvoice
            provider_obj = Provider.query.filter(Provider.nombre.ilike(celular.proveedor.strip())).first()
            if provider_obj and celular.precio_costo and float(celular.precio_costo) > 0:
                ref_factura = celular.modelo_celular if celular.modelo_celular else celular.nombre
                if celular.imei:
                    ref_factura = f"{ref_factura} (IMEI: {celular.imei})"
                factura_prov = ProviderInvoice(
                    provider_id=provider_obj.id,
                    sale_id=nueva_venta.id,
                    monto_total=float(celular.precio_costo),
                    numero_factura=ref_factura,
                    descripcion=f"Venta #{nueva_venta.id}"
                )
                db.session.add(factura_prov)
        
        try:
            db.session.commit()
            flash('Venta de celular registrada exitosamente.', 'success')
            return redirect(url_for('celulares_bp.historial_ventas'))
        except Exception as e:
            db.session.rollback()
            flash(f'Error al registrar la venta: {str(e)}', 'danger')
            
    return render_template('celulares/venta.html', celulares=celulares_disponibles)

@celulares_bp.route('/ventas/historial')
@login_required
def historial_ventas():
    filtro_inventario = request.args.get('inventario', '').strip()
    
    # Obtener opciones únicas de inventario para el filtro
    inventarios_disponibles = db.session.query(Product.inventario).filter(
        Product.tipo_inventario.in_(['celulares', 'tecnologia']),
        Product.inventario != None,
        Product.inventario != ''
    ).distinct().all()
    inventarios_disponibles = [inv[0] for inv in inventarios_disponibles if inv[0]]

    # Obtener las ventas donde haya al menos un detalle de un producto tipo 'celulares' o 'tecnologia'
    query = Sale.query.join(SaleDetail).join(Product).filter(
        Product.tipo_inventario.in_(['celulares', 'tecnologia'])
    )
    
    if filtro_inventario:
        query = query.filter(Product.inventario == filtro_inventario)
        
    ventas_celulares = query.order_by(Sale.fecha_venta.desc()).all()
    
    # Para la vista, queremos mostrar datos específicos
    datos_historial = []
    for v in ventas_celulares:
        # En caso de ventas mixtas, filtramos solo los detalles de celulares/tecnologia
        detalles_cel = [d for d in v.detalles if d.producto and d.producto.tipo_inventario in ('celulares', 'tecnologia')]
        for d in detalles_cel:
            datos_historial.append({
                'id_detalle': d.id,
                'id_venta': v.id,
                'fecha': v.fecha_venta,
                'vendedor': v.vendedor.nombre,
                'celular': f"{d.producto.nombre} (IMEI: {d.producto.imei or 'N/A'})",
                'inventario': d.producto.inventario or 'N/A',
                'precio_venta': d.precio_venta_final,
                'metodo_pago': v.metodo_pago_display,
                'ok_contabilidad': getattr(d, 'ok_contabilidad', False),
                'ok_inventario': getattr(d, 'ok_inventario', False)
            })
            
    return render_template('celulares/historial_ventas.html', 
                           historial=datos_historial, 
                           inventarios_disponibles=inventarios_disponibles,
                           filtro_inventario=filtro_inventario)

@celulares_bp.route('/toggle_ok_contabilidad/<int:detail_id>', methods=['POST'])
@login_required
@admin_required
def toggle_ok_contabilidad(detail_id):
    detalle = SaleDetail.query.get_or_404(detail_id)
    detalle.ok_contabilidad = not detalle.ok_contabilidad
    db.session.commit()
    return jsonify({'success': True, 'ok_contabilidad': detalle.ok_contabilidad})

@celulares_bp.route('/toggle_ok_inventario/<int:detail_id>', methods=['POST'])
@login_required
@admin_required
def toggle_ok_inventario(detail_id):
    detalle = SaleDetail.query.get_or_404(detail_id)
    detalle.ok_inventario = not detalle.ok_inventario
    db.session.commit()
    return jsonify({'success': True, 'ok_inventario': detalle.ok_inventario})



import pandas as pd
import io

@celulares_bp.route('/exportar_excel')
@login_required
@admin_required
def exportar_excel():
    estado = request.args.get('estado', 'todos').strip()
    tipo_modulo = request.args.get('tipo', 'celulares').strip()
    if tipo_modulo not in ('celulares', 'tecnologia'):
        tipo_modulo = 'celulares'
    fecha_inicio_str = request.args.get('fecha_inicio', '').strip()
    fecha_fin_str = request.args.get('fecha_fin', '').strip()

    from sqlalchemy.orm import selectinload, joinedload
    query = Product.query.options(
        selectinload(Product.detalles_venta).joinedload(SaleDetail.venta).joinedload(Sale.vendedor),
        selectinload(Product.detalles_venta).joinedload(SaleDetail.venta).joinedload(Sale.cliente),
        selectinload(Product.detalles_venta).joinedload(SaleDetail.venta).joinedload(Sale.asesor),
        selectinload(Product.maneos)
    ).filter_by(tipo_inventario=tipo_modulo)

    # Filtrar por estado si aplica
    if estado == 'activos':
        query = query.filter(Product.cantidad_stock > 0)
    elif estado == 'maneo':
        query = query.filter(Product.maneos.any(Maneo.estado == 'PENDIENTE'))
    elif estado == 'vendidos':
        query = query.filter(
            Product.cantidad_stock == 0,
            ~Product.maneos.any(Maneo.estado == 'PENDIENTE')
        )

    # Filtrar por rango de fechas (Fecha de Creación o Fecha de Venta si está vendido)
    if fecha_inicio_str:
        try:
            dt_inicio = datetime.strptime(fecha_inicio_str, '%Y-%m-%d')
            query = query.filter(Product.fecha_creacion >= dt_inicio)
        except ValueError:
            pass

    if fecha_fin_str:
        try:
            dt_fin = datetime.strptime(fecha_fin_str + ' 23:59:59', '%Y-%m-%d %H:%M:%S')
            query = query.filter(Product.fecha_creacion <= dt_fin)
        except ValueError:
            pass

    productos = query.order_by(Product.fecha_creacion.desc()).all()

    filas = []
    for p in productos:
        # Determinar estado
        maneo_pendiente = next((m for m in p.maneos if m.estado == 'PENDIENTE'), None)
        if maneo_pendiente:
            estado_desc = f"EN MANEO (Prestado a {maneo_pendiente.local_vecino})"
        elif p.cantidad_stock > 0:
            estado_desc = "ACTIVO / EN STOCK"
        else:
            estado_desc = "VENDIDO"

        # Datos de venta si existe
        ultima_venta = None
        if p.detalles_venta:
            for det in p.detalles_venta:
                if det and getattr(det, 'venta', None):
                    ultima_venta = det.venta
                    break

        fecha_venta_str = ultima_venta.fecha.strftime('%d/%m/%Y %H:%M') if (ultima_venta and getattr(ultima_venta, 'fecha', None)) else 'N/A'
        ticket_id = f"#{ultima_venta.id}" if (ultima_venta and getattr(ultima_venta, 'id', None)) else 'N/A'
        vendedor_nombre = ultima_venta.vendedor.nombre if (ultima_venta and getattr(ultima_venta, 'vendedor', None) and getattr(ultima_venta.vendedor, 'nombre', None)) else 'N/A'
        asesor_nombre = ultima_venta.asesor.nombre if (ultima_venta and getattr(ultima_venta, 'asesor', None) and getattr(ultima_venta.asesor, 'nombre', None)) else 'N/A'
        cliente_nombre = ultima_venta.cliente.nombre if (ultima_venta and getattr(ultima_venta, 'cliente', None) and getattr(ultima_venta.cliente, 'nombre', None)) else 'N/A'
        cliente_doc = ultima_venta.cliente.documento if (ultima_venta and getattr(ultima_venta, 'cliente', None) and getattr(ultima_venta.cliente, 'documento', None)) else 'N/A'
        cliente_tel = ultima_venta.cliente.telefono if (ultima_venta and getattr(ultima_venta, 'cliente', None) and getattr(ultima_venta.cliente, 'telefono', None)) else 'N/A'

        filas.append({
            'ID Dispositivo': p.id,
            'Estado': estado_desc,
            'Stock Actual': p.cantidad_stock,
            'Marca': p.marca or 'N/A',
            'Referencia (Modelo)': p.modelo_celular or 'N/A',
            'Capacidad': p.memoria or 'N/A',
            'Color': p.color or 'N/A',
            'Batería': p.bateria or 'N/A',
            'IMEI 1': p.imei or 'N/A',
            'IMEI 2': p.imei2 or 'N/A',
            'Tipo / Clasificación': p.inventario or 'N/A',
            'Proveedor': p.proveedor or 'N/A',
            'Precio Costo': float(p.precio_costo or 0),
            'Precio Mínimo': float(p.precio_minimo or 0),
            'Precio Maneo': float(p.obtener_precio_maneo()),
            'Precio Sugerido': float(p.precio_sugerido or 0),
            'Fecha Ingreso': p.fecha_creacion.strftime('%d/%m/%Y %H:%M') if p.fecha_creacion else 'N/A',
            'Ticket Venta': ticket_id,
            'Fecha Venta': fecha_venta_str,
            'Vendedor (Caja)': vendedor_nombre,
            'Asesor': asesor_nombre,
            'Cliente': cliente_nombre,
            'Doc. Cliente': cliente_doc,
            'Tel. Cliente': cliente_tel
        })

    df = pd.DataFrame(filas)

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Inventario Celulares')

    output.seek(0)
    nombre_archivo = f"inventario_celulares_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        output,
        download_name=nombre_archivo,
        as_attachment=True,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


_CATALOGO_DISPOSITIVOS_EXCEL = {
    "APPLE": {
        "iPhone 11": ("Celular", ["Negro (Black)", "Blanco (White)", "Verde (Green - tono menta pastel)", "Amarillo (Yellow)", "Morado / Malva (Purple)", "Rojo ((PRODUCT)RED)"]),
        "iPhone 11 Pro": ("Celular", ["Gris espacial (Space Gray)", "Plata (Silver)", "Oro (Gold)", "Verde noche (Midnight Green)"]),
        "iPhone 11 Pro Max": ("Celular", ["Gris espacial (Space Gray)", "Plata (Silver)", "Oro (Gold)", "Verde noche (Midnight Green)"]),
        "iPhone 12": ("Celular", ["Negro (Black)", "Blanco (White)", "Azul (Blue)", "Verde (Green)", "Morado (Purple - lanzado a mitad de ciclo)", "Rojo ((PRODUCT)RED)"]),
        "iPhone 12 Pro": ("Celular", ["Grafito (Graphite)", "Plata (Silver)", "Oro (Gold)", "Azul pacífico (Pacific Blue)"]),
        "iPhone 12 Pro Max": ("Celular", ["Grafito (Graphite)", "Plata (Silver)", "Oro (Gold)", "Azul pacífico (Pacific Blue)"]),
        "iPhone 13": ("Celular", ["Medianoche (Midnight)", "Blanco estelar (Starlight)", "Azul (Blue)", "Rosa (Pink)", "Verde (Green - lanzado a mitad de ciclo)", "Rojo ((PRODUCT)RED)"]),
        "iPhone 13 Pro": ("Celular", ["Grafito (Graphite)", "Plata (Silver)", "Oro (Gold)", "Azul Sierra (Sierra Blue)", "Verde alpino (Alpine Green - lanzado a mitad de ciclo)"]),
        "iPhone 13 Pro Max": ("Celular", ["Grafito (Graphite)", "Plata (Silver)", "Oro (Gold)", "Azul Sierra (Sierra Blue)", "Verde alpino (Alpine Green - lanzado a mitad de ciclo)"]),
        "iPhone 14": ("Celular", ["Medianoche (Midnight)", "Blanco estelar (Starlight)", "Azul (Blue)", "Morado (Purple)", "Amarillo (Yellow)", "Rojo ((PRODUCT)RED)"]),
        "iPhone 14 Pro": ("Celular", ["Negro espacial (Space Black)", "Plata (Silver)", "Oro (Gold)", "Morado oscuro (Deep Purple)"]),
        "iPhone 14 Pro Max": ("Celular", ["Negro espacial (Space Black)", "Plata (Silver)", "Oro (Gold)", "Morado oscuro (Deep Purple)"]),
        "iPhone 15": ("Celular", ["Negro (Black)", "Azul (Blue)", "Verde (Green)", "Amarillo (Yellow)", "Rosa (Pink)"]),
        "iPhone 15 Pro": ("Celular", ["Titanio negro (Black Titanium)", "Titanio blanco (White Titanium)", "Titanio azul (Blue Titanium)", "Titanio natural (Natural Titanium)"]),
        "iPhone 15 Pro Max": ("Celular", ["Titanio negro (Black Titanium)", "Titanio blanco (White Titanium)", "Titanio azul (Blue Titanium)", "Titanio natural (Natural Titanium)"]),
        "iPhone 16": ("Celular", ["Negro (Black)", "Blanco (White)", "Rosa (Pink)", "Verde azulado (Teal)", "Ultramarino (Ultramarine)"]),
        "iPhone 16 Plus": ("Celular", ["Negro (Black)", "Blanco (White)", "Rosa (Pink)", "Verde azulado (Teal)", "Ultramarino (Ultramarine)"]),
        "iPhone 16 Pro": ("Celular", ["Titanio negro (Black Titanium)", "Titanio blanco (White Titanium)", "Titanio natural (Natural Titanium)", "Titanio desierto (Desert Titanium)"]),
        "iPhone 16 Pro Max": ("Celular", ["Titanio negro (Black Titanium)", "Titanio blanco (White Titanium)", "Titanio natural (Natural Titanium)", "Titanio desierto (Desert Titanium)"]),
        "iPhone 17": ("Celular", ["Lavanda (Lavender)", "Verde salvia (Sage)", "Azul neblina (Mist Blue)", "Blanco (White)", "Negro (Black)"]),
        "iPhone 17 Air": ("Celular", ["Azul cielo (Sky Blue)", "Dorado claro (Light Gold)", "Blanco nube (Cloud White)", "Negro espacial (Space Black)"]),
        "iPhone 17 Pro": ("Celular", ["Naranja cósmico (Cosmic Orange)", "Azul oscuro (Dark Blue)", "Plata (Silver)"]),
        "iPhone 17 Pro Max": ("Celular", ["Naranja cósmico (Cosmic Orange)", "Azul oscuro (Dark Blue)", "Plata (Silver)"]),
        "iPhone 18 Pro": ("Celular", ["Negro (Black)", "Plata (Silver)", "Glaciar (Glacier)", "Borgoña (Burgundy)"]),
        "iPhone 18 Pro Max": ("Celular", ["Negro (Black)", "Plata (Silver)", "Glaciar (Glacier)", "Borgoña (Burgundy)"]),
        "iPhone 18 Duo": ("Celular", ["Blanco estelar (Starlight)", "Cielo nocturno (Night Sky - azul oscuro)"]),
        "MacBook Air M5": ("Computador", ["Azul cielo (Sky Blue)", "Medianoche (Midnight)", "Blanco estelar (Starlight)", "Plata (Silver)"]),
        "MacBook Neo": ("Computador", ["Plata (Silver)", "Rosa nube (Cloud Pink)", "Cítrico (Citrus)", "Índigo (Indigo)"]),
        "MacBook Pro M5": ("Computador", ["Negro espacial (Space Black)", "Plata (Silver)"]),
        "AirPods Pro 3": ("Audífonos", ["Blanco (White)"]),
        "AirPods Serie 4": ("Audífonos", ["Blanco (White)"]),
        "AirPods Serie 5": ("Audífonos", ["Blanco (White)"]),
        "Apple Watch Serie 11 42mm": ("Smartwatch", ["Aluminio Negro azabache (Jet Black)", "Aluminio Oro rosa (Rose Gold)", "Aluminio Plata (Silver)", "Aluminio Gris espacial (Space Grey)", "Titanio Natural (Natural)", "Titanio Oro (Gold)", "Titanio Pizarra (Slate)"]),
        "Apple Watch Serie 11 46mm": ("Smartwatch", ["Aluminio Negro azabache (Jet Black)", "Aluminio Oro rosa (Rose Gold)", "Aluminio Plata (Silver)", "Aluminio Gris espacial (Space Grey)", "Titanio Natural (Natural)", "Titanio Oro (Gold)", "Titanio Pizarra (Slate)"]),
        "Apple Watch Ultra 3 49mm": ("Smartwatch", ["Titanio natural (Natural Titanium)", "Titanio negro (Black Titanium)"]),
        "iPad 10ª Gen": ("Tablet", ["Plata (Silver)", "Azul (Blue)", "Rosa (Pink)", "Amarillo (Yellow)"]),
        "iPad Air M2": ("Tablet", ["Gris espacial (Space Gray)", "Blanco estelar (Starlight)", "Morado (Purple)", "Azul (Blue)"]),
        "iPad Air M3": ("Tablet", ["Gris espacial (Space Gray)", "Blanco estelar (Starlight)", "Morado (Purple)", "Azul (Blue)"]),
        "iPad Pro M4": ("Tablet", ["Negro espacial (Space Black)", "Plata (Silver)"]),
    },
    "SAMSUNG": {
        "Galaxy S25 Ultra": ("Celular", ["Titanio Negro (Titanium Black)", "Titanio Gris (Titanium Gray)", "Titanio Plata Azul (Titanium Silverblue)", "Titanio Blanco Plata (Titanium Whitesilver)", "Titanio Negro Intenso (Titanium Jetblack)", "Titanio Verde Jade (Titanium Jadegreen)", "Titanio Oro Rosa (Titanium Pinkgold)"]),
        "Galaxy S26 Ultra": ("Celular", ["Violeta Cobalto (Cobalt Violet)", "Azul Cielo (Sky Blue)", "Negro (Black)", "Blanco (White)", "Gris (Gray)", "Oro Rosa (Pink Gold)"]),
        "Galaxy Tab S9": ("Tablet", ["Grafito (Graphite)", "Beige (Beige)"]),
        "Galaxy Tab S10 Ultra": ("Tablet", ["Gris piedra lunar (Moonstone Gray)", "Plata platino (Platinum Silver)"]),
    },
    "RAYBAN": {
        "Skyler gen 2 shiny black clear": ("Gafas Inteligentes", ["Shiny Black (Clear Lenses)"]),
        "Wayfarer shiny black trs grey gen 3": ("Gafas Inteligentes", ["Shiny Black (Transitions Grey)"]),
        "Wayfarer transp black trs aquamarine gen 3": ("Gafas Inteligentes", ["Transparent Black (Transitions Aquamarine)"]),
        "Wayfarer mette black trs g green gen 3": ("Gafas Inteligentes", ["Matte Black (Transitions G-15 Green)"]),
        "Aviator transp umber trs jade transition gen 3": ("Gafas Inteligentes", ["Transparent Umber (Transitions Jade)"]),
        "HSTN clear transition grey": ("Gafas Inteligentes", ["Clear Frame (Transitions Grey)"]),
        "HSTN brown smoke prizm deep water polarized": ("Gafas Inteligentes", ["Brown Smoke (Prizm Deep Water Polarized)"]),
        "Skyler shiny black green gen 2": ("Gafas Inteligentes", ["Shiny Black (Classic Green G-15)"]),
        "Headliner shiny black green gen 2": ("Gafas Inteligentes", ["Shiny Black (Classic Green G-15)"]),
        "Wayfarer shiny black green gen 2": ("Gafas Inteligentes", ["Shiny Black (Classic Green G-15)"]),
        "Wayfarer mette black grey gen 3": ("Gafas Inteligentes", ["Matte Black (Classic Grey)"]),
        "HSTN warm grey prizm ruby": ("Gafas Inteligentes", ["Warm Grey (Prizm Ruby)"]),
        "HSTN black transition amethyst": ("Gafas Inteligentes", ["Black Frame (Transitions Amethyst)"]),
        "Aviator shiny black trs green transition gen 3": ("Gafas Inteligentes", ["Shiny Black (Transitions Green)"]),
    },
}


@celulares_bp.route('/descargar_plantilla')
@login_required
@admin_or_vendedor_required
def descargar_plantilla():
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.worksheet.datavalidation import DataValidation

    tipo_modulo = request.args.get('tipo', 'celulares').strip()
    if tipo_modulo not in ('celulares', 'tecnologia'):
        tipo_modulo = 'celulares'

    columnas = ['TIPO DISPOSITIVO', 'MARCA', 'REFERENCIA', 'CAPACIDAD', 'BATERIA', 'COLOR', 'IMEI 1', 'IMEI 2', 'PROVEEDOR', 'INVENTARIO', 'COSTO', 'P. MINIMO', 'P. MANEO', 'P. SUGERIDO']
    df = pd.DataFrame(columns=columnas)

    sheet_main = 'Plantilla Tecnologia' if tipo_modulo == 'tecnologia' else 'Plantilla Celulares'
    filename = 'plantilla_tecnologia.xlsx' if tipo_modulo == 'tecnologia' else 'plantilla_celulares.xlsx'

    # Construir listas estrictamente separadas por inventario (sin INDIRECT para compatibilidad total con Excel Web, PC y móvil)
    if tipo_modulo == 'tecnologia':
        tipos_disp = ['Computador', 'Tablet', 'Gafas Inteligentes', 'Smartwatch', 'Audífonos', 'Consola', 'Otro']
    else:
        tipos_disp = ['Celular']

    marcas = []
    referencias = []
    colores_unicos = []
    colores_seen = set()
    for marca_nombre, modelos_dict in _CATALOGO_DISPOSITIVOS_EXCEL.items():
        tiene_del_modulo = False
        for mod_nombre, (mod_tipo, mod_colores) in modelos_dict.items():
            es_cel = (mod_tipo == 'Celular')
            incluir = (not es_cel) if tipo_modulo == 'tecnologia' else es_cel
            if not incluir:
                continue
            tiene_del_modulo = True
            referencias.append(mod_nombre)
            for col in mod_colores:
                if col not in colores_seen:
                    colores_seen.add(col)
                    colores_unicos.append(col)
        if tiene_del_modulo:
            marcas.append(marca_nombre)

    if tipo_modulo == 'tecnologia':
        capacidades = ['64GB', '128GB', '256GB', '512GB', '1TB', '2TB', '8GB RAM / 256GB', '16GB RAM / 512GB', 'N/A']
    else:
        capacidades = ['64GB', '128GB', '256GB', '512GB', '1TB']
    estados_inv = list(obtener_sedes_sistema()) + ['Nuevo', 'Semi Nuevo', 'Usado', 'Exhibición']

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_main)
        wb = writer.book
        ws = writer.sheets[sheet_main]

        # Hoja oculta de catálogo con listas directas compatibles con Excel Online, escritorio y celular
        ws_cat = wb.create_sheet(title='Catalogo')
        ws_cat.sheet_state = 'hidden'
        cat_headers = ['TIPO DISPOSITIVO', 'MARCA', 'REFERENCIA', 'CAPACIDAD', 'COLOR', 'INVENTARIO']
        for c_idx, h in enumerate(cat_headers, start=1):
            ws_cat.cell(row=1, column=c_idx, value=h)

        listas_cat = [tipos_disp, marcas, referencias, capacidades, colores_unicos, estados_inv]
        for c_idx, items in enumerate(listas_cat, start=1):
            for r_idx, val in enumerate(items, start=2):
                ws_cat.cell(row=r_idx, column=c_idx, value=val)

        # Estilo de cabecera en hoja principal
        header_fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
        header_font = Font(color='FFFFFF', bold=True, size=10)
        for col_idx in range(1, len(columnas) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
            col_letter = cell.column_letter
            ws.column_dimensions[col_letter].width = 20 if col_idx in (1, 2, 3, 6, 7, 8, 9) else 15
        ws.freeze_panes = 'A2'

        # Validaciones directas con advertencia suave (permite escribir nuevas marcas/modelos manualmente)
        validaciones = [
            ('A2:A500', f"Catalogo!$A$2:$A${len(tipos_disp) + 1}", 'Tipo de dispositivo', 'Elige un tipo del módulo o escribe otro manualmente.'),
            ('B2:B500', f"Catalogo!$B$2:$B${len(marcas) + 1}", 'Marca estandarizada', 'Elige una marca del módulo o escribe una nueva respetando mayúsculas.'),
            ('C2:C500', f"Catalogo!$C$2:$C${len(referencias) + 1}", 'Referencia / Modelo', 'Solo incluye modelos de este inventario. También puedes escribir otro manualmente.'),
            ('D2:D500', f"Catalogo!$D$2:$D${len(capacidades) + 1}", 'Capacidad / RAM', 'Elige una capacidad estándar o escribe otra (ej: 8GB RAM).'),
            ('F2:F500', f"Catalogo!$E$2:$E${len(colores_unicos) + 1}", 'Color estandarizado', 'Elige un color estándar o escribe otro manualmente.'),
            ('J2:J500', f"Catalogo!$F$2:$F${len(estados_inv) + 1}", 'Inventario / Local', 'Elige un local (o escribe solo su número, ej. 136, 1108) o el estado del equipo.'),
        ]
        for rango, formula, titulo, mensaje in validaciones:
            dv = DataValidation(
                type='list',
                formula1=formula,
                allow_blank=True,
                errorStyle='warning',
                promptTitle=titulo,
                prompt=mensaje,
                errorTitle='Valor personalizado',
                error='Este valor no está en el catálogo sugerido. Puedes continuar si estás seguro de la ortografía.'
            )
            dv.showInputMessage = True
            dv.showErrorMessage = True
            ws.add_data_validation(dv)
            dv.add(rango)

    output.seek(0)
    return send_file(output, download_name=filename, as_attachment=True, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

@celulares_bp.route('/importar_excel', methods=['POST'])
@login_required
@admin_or_vendedor_required
def importar_excel():
    tipo_modulo = request.form.get('tipo_modulo', 'celulares').strip()
    if tipo_modulo not in ('celulares', 'tecnologia'):
        tipo_modulo = 'celulares'
    dest_endpoint = _inventario_redirect_endpoint(tipo_modulo)

    if 'archivo_excel' not in request.files:
        flash('No se subió ningún archivo.', 'danger')
        return redirect(url_for(dest_endpoint))
        
    file = request.files['archivo_excel']
    if file.filename == '':
        flash('El archivo está vacío.', 'danger')
        return redirect(url_for(dest_endpoint))
        
    if not file.filename.endswith(('.xlsx', '.xls')):
        flash('Formato de archivo no válido. Debe ser Excel (.xlsx o .xls).', 'danger')
        return redirect(url_for(dest_endpoint))
        
    try:
        df = pd.read_excel(file)
        # Limpiar nombres de columnas (quitar espacios extra y pasarlas a mayúsculas)
        df.columns = df.columns.str.strip().str.upper()
        
        columnas_esperadas = ['MARCA', 'REFERENCIA', 'CAPACIDAD', 'BATERIA', 'COLOR', 'IMEI 1', 'IMEI 2', 'PROVEEDOR', 'INVENTARIO', 'COSTO', 'P. MINIMO', 'P. MANEO', 'P. SUGERIDO']
        
        for col in columnas_esperadas:
            if col not in df.columns:
                flash(f'El archivo no tiene la columna requerida: {col}', 'danger')
                return redirect(url_for(dest_endpoint))
                
        # Limpiar NaNs
        df = df.fillna('')
        
        exitosos = 0
        omitidos = 0
        imeis_omitidos = []
        conteo_por_sede = {}
        sedes_activas = obtener_sedes_sistema()
        sede_defecto = (request.form.get('sede_defecto') or '').strip() or obtener_sede_operativa(current_user)
        
        # Pre-cargar todos los IMEIs existentes en la base de datos para máxima velocidad y evitar autoflush
        imeis_existentes_db = set(
            row[0] for row in db.session.query(Product.imei).filter(Product.imei.isnot(None)).all()
        )
        imeis_procesados_lote = set()
        
        for index, row in df.iterrows():
            imei1 = str(row['IMEI 1']).strip()
            marca_check = str(row.get('MARCA', '')).strip()
            ref_check = str(row.get('REFERENCIA', '')).strip()
            # Si viene vacío IMEI 1, Marca y Referencia, es una fila en blanco: omitir
            if (not imei1 or imei1.lower() in ['nan', 'none']) and (not marca_check or marca_check.lower() in ['nan', 'none']) and (not ref_check or ref_check.lower() in ['nan', 'none']):
                continue

            if not imei1 or imei1.lower() in ['nan', 'none']:
                imei1 = None
            else:
                # Limpiamos decimales en caso de que pandas haya leido el IMEI como float e.g. 123456.0
                if imei1.endswith('.0'):
                    imei1 = imei1[:-2]

                # Verificar si existe en la base de datos o si viene duplicado en el mismo archivo
                if imei1 in imeis_existentes_db or imei1 in imeis_procesados_lote:
                    omitidos += 1
                    if len(imeis_omitidos) < 5:
                        imeis_omitidos.append(imei1)
                    continue

                imeis_procesados_lote.add(imei1)
                
            tipo_disp_raw = str(row.get('TIPO DISPOSITIVO', '')).strip()
            if not tipo_disp_raw:
                tipo_disp = 'Celular'
            elif tipo_disp_raw.lower() in ['otro', 'ninguno', 'n/a']:
                tipo_disp = ''
            else:
                tipo_disp = tipo_disp_raw

            marca_raw = str(row['MARCA']).strip()
            marca_norm_map = {'APPLE': 'APPLE', 'SAMSUNG': 'SAMSUNG', 'RAYBAN': 'RAYBAN', 'RAY-BAN': 'RAYBAN', 'RAY BAN': 'RAYBAN'}
            marca = marca_norm_map.get(marca_raw.upper(), marca_raw.upper() if marca_raw else '')

            referencia_raw = str(row['REFERENCIA']).strip()
            ref_lookup = {
                m.lower(): m
                for mods in _CATALOGO_DISPOSITIVOS_EXCEL.values()
                for m in mods.keys()
            }
            referencia = ref_lookup.get(referencia_raw.lower(), referencia_raw)
            memoria = str(row['CAPACIDAD']).strip()
            bateria_raw = str(row['BATERIA']).strip()
            bateria = bateria_raw
            if bateria_raw:
                if not bateria_raw.endswith('%'):
                    try:
                        val = float(bateria_raw)
                        if val <= 1.0 and val > 0:
                            bateria = f"{int(val * 100)}%"
                        else:
                            bateria = f"{int(val)}%"
                    except ValueError:
                        pass
            color_raw = str(row['COLOR']).strip()
            color_lookup = {
                c.lower(): c
                for mods in _CATALOGO_DISPOSITIVOS_EXCEL.values()
                for _, cols in mods.values()
                for c in cols
            }
            color = color_lookup.get(color_raw.lower(), color_raw)
            
            imei2 = str(row['IMEI 2']).strip()
            if imei2.endswith('.0'):
                imei2 = imei2[:-2]
            if not imei2 or imei2.lower() in ['nan', 'none']:
                imei2 = None
                
            proveedor = str(row['PROVEEDOR']).strip()
            inventario_raw = str(row.get('INVENTARIO', '')).strip()
            if inventario_raw.lower() in ('nan', 'none'):
                inventario_raw = ''
            sede_raw = ''
            for col_sede in ('SEDE', 'LOCAL', 'SUCURSAL'):
                val_c = str(row.get(col_sede, '')).strip()
                if val_c and val_c.lower() not in ('nan', 'none'):
                    sede_raw = val_c
                    break

            sede_resuelta_col = resolver_sede_desde_valor(sede_raw, sedes_activas)
            sede_resuelta_inv = resolver_sede_desde_valor(inventario_raw, sedes_activas)
            sede_val = sede_resuelta_col or sede_resuelta_inv or (sede_raw if sede_raw else sede_defecto)

            if sede_resuelta_inv:
                inventario = sede_resuelta_inv
            elif inventario_raw:
                inventario = inventario_raw
            else:
                inventario = sede_val
            
            # Limpiar precios (quitar $ y comas/puntos si vienen como texto)
            def clean_price(val):
                val = str(val).strip().replace('$', '').replace(',', '').replace(' ', '')
                try:
                    return float(val) if val else 0.0
                except:
                    return 0.0
                    
            costo = clean_price(row['COSTO'])
            minimo = clean_price(row['P. MINIMO'])
            maneo = resolver_precio_maneo(clean_price(row['P. MANEO']), costo)
            sugerido = clean_price(row['P. SUGERIDO'])
            
            if tipo_disp:
                nombre_completo = f"{tipo_disp} {marca} {referencia} {color} {memoria}".strip()
            else:
                nombre_completo = f"{marca} {referencia} {color} {memoria}".strip()
            prefijo_sku = 'TEC' if tipo_modulo == 'tecnologia' else 'CEL'
            sku_base = f"{prefijo_sku}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}-{index}"
            
            nuevo = Product(
                nombre=nombre_completo,
                sku=sku_base,
                tipo_inventario=tipo_modulo,
                sede=sede_val,
                cantidad_stock=1,
                precio_costo=costo,
                precio_minimo=minimo,
                precio_maneo=maneo,
                precio_sugerido=sugerido,
                marca=marca,
                modelo_celular=referencia,
                color=color,
                bateria=bateria,
                memoria=memoria,
                imei=imei1,
                imei2=imei2,
                proveedor=proveedor,
                inventario=inventario
            )
            
            db.session.add(nuevo)
            exitosos += 1
            conteo_por_sede[sede_val] = conteo_por_sede.get(sede_val, 0) + 1
            
        db.session.commit()
        
        resumen_sedes = ", ".join(f"{k}: {v}" for k, v in conteo_por_sede.items())
        mensaje = f'Carga Masiva completada: {exitosos} equipos subidos exitosamente.'
        if resumen_sedes:
            mensaje += f' ({resumen_sedes})'
        if omitidos > 0:
            ejemplos = ', '.join(imeis_omitidos)
            if omitidos > len(imeis_omitidos):
                ejemplos += ', etc.'
            mensaje += f' Se omitieron {omitidos} equipos porque su IMEI ya existía en el sistema o estaba duplicado en el Excel ({ejemplos}).'
            
        flash(mensaje, 'success' if exitosos > 0 else 'warning')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error procesando el Excel: {str(e)}', 'danger')
        
    return redirect(url_for(dest_endpoint))


@celulares_bp.route('/trazabilidad', methods=['GET'])
@login_required
def trazabilidad():
    imei_query = request.args.get('imei', '').strip()
    clean_imei = imei_query.replace('-EXT', '').strip()
    
    eventos = []
    producto_info = None
    
    if clean_imei:
        # 1. Buscar productos que contengan el IMEI (históricos o activos)
        productos = Product.query.filter(
            or_(
                Product.imei == clean_imei,
                Product.imei2 == clean_imei,
                Product.imei == f"{clean_imei}-EXT",
                Product.imei.like(f"%{clean_imei}%"),
                Product.imei2.like(f"%{clean_imei}%")
            )
        ).all()
        
        # Guardar info principal del equipo si se encuentra
        if productos:
            p_latest = productos[-1] # El registro más reciente
            producto_info = {
                'id': p_latest.id,
                'nombre': p_latest.nombre,
                'marca': p_latest.marca,
                'modelo': p_latest.modelo_celular,
                'color': p_latest.color,
                'bateria': p_latest.bateria,
                'memoria': p_latest.memoria,
                'imei1': p_latest.imei,
                'imei2': p_latest.imei2,
                'proveedor': p_latest.proveedor,
                'inventario': p_latest.inventario,
                'stock_actual': p_latest.cantidad_stock,
                'precio_costo': p_latest.precio_costo,
                'precio_sugerido': p_latest.precio_sugerido
            }

        # Evento 1: Ingreso a inventario (para cada producto encontrado)
        for p in productos:
            eventos.append({
                'tipo': 'COMPRA_INGRESO',
                'titulo': f'Ingreso a Inventario ({p.inventario or "Tienda"})',
                'fecha': p.fecha_creacion,
                'icono': 'fa-solid fa-boxes-stacked text-primary',
                'badge_color': 'bg-primary text-white',
                'detalles': {
                    'Producto': p.nombre,
                    'Proveedor': p.proveedor or 'Cliente/Externo',
                    'Inventario': p.inventario or 'N/A',
                    'Precio Costo': f"${float(p.precio_costo or 0):,.0f}".replace(',', '.'),
                    'Precio Sugerido': f"${float(p.precio_sugerido or 0):,.0f}".replace(',', '.'),
                    'Estado Stock': 'En Stock (Disponible)' if p.cantidad_stock > 0 else 'Agotado (Vendido)'
                }
            })

        # 2. Buscar Ventas (SaleDetail) vinculadas a los productos o al IMEI
        from models import ProviderInvoice
        p_ids = [p.id for p in productos]
        
        # Buscar también productos hermanos (ej. si existió con -EXT o duplicado)
        hermanos = Product.query.filter(
            or_(
                Product.imei == f"{clean_imei}-EXT",
                Product.imei == clean_imei,
                Product.imei2 == clean_imei
            )
        ).all()
        for h in hermanos:
            if h.id not in p_ids:
                p_ids.append(h.id)

        # Buscar ventas directas en SaleDetail
        detalles_venta = []
        if p_ids:
            detalles_venta = SaleDetail.query.filter(SaleDetail.product_id.in_(p_ids)).all()
        
        ventas_procesadas = set()
        for d in detalles_venta:
            v = d.venta
            if not v or v.id in ventas_procesadas:
                continue
            ventas_procesadas.add(v.id)
            
            cliente_nombre = 'Cliente General'
            if hasattr(v, 'cliente') and v.cliente:
                cliente_nombre = f"{v.cliente.nombre} (Doc: {v.cliente.documento})"
                
            eventos.append({
                'tipo': 'VENTA',
                'titulo': f'Venta de Celular (Factura #{v.id})',
                'fecha': v.fecha_venta,
                'icono': 'fa-solid fa-cart-shopping text-success',
                'badge_color': 'bg-success text-white',
                'sale_id': v.id,
                'detalles': {
                    'Factura': f"#{v.id}",
                    'Cliente': cliente_nombre,
                    'Vendedor': v.vendedor.nombre if v.vendedor else 'N/A',
                    'Sucursal': v.sucursal or 'N/A',
                    'Precio Venta Final': f"${float(d.precio_venta_final or 0):,.0f}".replace(',', '.'),
                    'Método de Pago': v.metodo_pago_display,
                    'OK Contabilidad': 'SÍ' if d.ok_contabilidad else 'NO',
                    'OK Inventario': 'SÍ' if d.ok_inventario else 'NO'
                }
            })

        # Si aún no encontró la venta en SaleDetail, buscar a través de ProviderInvoice generada para este IMEI
        if clean_imei:
            invoices_prov = ProviderInvoice.query.filter(
                or_(
                    ProviderInvoice.numero_factura.ilike(f"%{clean_imei}%"),
                    ProviderInvoice.descripcion.ilike(f"%{clean_imei}%")
                )
            ).all()
            for inv in invoices_prov:
                if inv.sale and inv.sale.id not in ventas_procesadas:
                    v = inv.sale
                    ventas_procesadas.add(v.id)
                    cliente_nombre = 'Cliente General'
                    if hasattr(v, 'cliente') and v.cliente:
                        cliente_nombre = f"{v.cliente.nombre} (Doc: {v.cliente.documento})"
                    
                    eventos.append({
                        'tipo': 'VENTA',
                        'titulo': f'Venta de Celular (Factura #{v.id})',
                        'fecha': v.fecha_venta,
                        'icono': 'fa-solid fa-cart-shopping text-success',
                        'badge_color': 'bg-success text-white',
                        'sale_id': v.id,
                        'detalles': {
                            'Factura': f"#{v.id}",
                            'Cliente': cliente_nombre,
                            'Vendedor': v.vendedor.nombre if v.vendedor else 'N/A',
                            'Sucursal': v.sucursal or 'N/A',
                            'Monto Venta': f"${float(v.monto_total or 0):,.0f}".replace(',', '.'),
                            'Método de Pago': v.metodo_pago_display,
                            'Proveedor Liquidado': inv.provider.nombre if inv.provider else 'N/A'
                        }
                    })

        # 3. Buscar Retomas (Retoma) vinculadas al IMEI
        from models import Retoma
        retomas = Retoma.query.filter(
            or_(
                Retoma.imei1 == clean_imei,
                Retoma.imei2 == clean_imei,
                Retoma.imei1.like(f"%{clean_imei}%"),
                Retoma.imei2.like(f"%{clean_imei}%")
            )
        ).all()

        for r in retomas:
            eventos.append({
                'tipo': 'RETOMA',
                'titulo': f'Recibido como Retoma (Retoma #{r.id})',
                'fecha': r.fecha_registro,
                'icono': 'fa-solid fa-recycle text-warning',
                'badge_color': 'bg-warning text-dark',
                'sale_id': r.sale_id,
                'detalles': {
                    'Equipo Entregado': f"{r.marca or ''} {r.modelo}".strip(),
                    'Valor de Retoma': f"${float(r.valor_retoma or 0):,.0f}".replace(',', '.'),
                    'Costo Arreglos': f"${float(r.arreglos or 0):,.0f}".replace(',', '.'),
                    'Vendedor Receptor': r.vendedor.nombre if r.vendedor else 'N/A',
                    'Estado': r.estado.upper(),
                    'OK Contabilidad': 'SÍ' if r.ok_contabilidad else 'NO',
                    'Observaciones': r.observaciones or 'Sin notas'
                }
            })

        # 4. Buscar Préstamos de Maneo vinculados
        for p in productos:
            for m in p.maneos:
                eventos.append({
                    'tipo': 'MANEO',
                    'titulo': f'Préstamo a Local Vecino ({m.local_vecino})',
                    'fecha': m.fecha_prestamo,
                    'icono': 'fa-solid fa-handshake text-info',
                    'badge_color': 'bg-info text-dark',
                    'detalles': {
                        'Local Receptor': m.local_vecino,
                        'Estado': m.estado,
                        'Fecha Préstamo': m.fecha_prestamo.strftime('%d/%m/%Y %H:%M') if m.fecha_prestamo else 'N/A',
                        'Fecha Resolución': m.fecha_resolucion.strftime('%d/%m/%Y %H:%M') if m.fecha_resolucion else 'Pendiente'
                    }
                })

        # Ordenar eventos cronológicamente (de más antiguo a más reciente)
        eventos.sort(key=lambda x: x['fecha'] if x['fecha'] else datetime.min)

    return render_template('celulares/trazabilidad.html',
                           imei=clean_imei,
                           producto_info=producto_info,
                           eventos=eventos)


def _verificar_acceso_cambios():
    return current_user.rol == 'admin' or current_user.tiene_permiso('cambios')


_CAMBIO_ESTADOS_PENDIENTES = ('EN_ESPERA', 'ESPERANDO_ENTREGAR', 'ENTREGADO_ESPERA_RECIBIR')


@celulares_bp.route('/cambios', methods=['GET'])
@login_required
def cambios():
    if not _verificar_acceso_cambios():
        flash('Acceso denegado.', 'danger')
        return redirect(url_for('index'))

    en_espera = CambioCelular.query.filter(
        CambioCelular.estado.in_(_CAMBIO_ESTADOS_PENDIENTES)
    ).order_by(CambioCelular.fecha_registro.desc()).all()
    historial = CambioCelular.query.filter(
        ~CambioCelular.estado.in_(_CAMBIO_ESTADOS_PENDIENTES)
    ).order_by(CambioCelular.fecha_resolucion.desc()).limit(100).all()

    esperando_entregar_count = sum(1 for c in en_espera if c.estado == 'ESPERANDO_ENTREGAR')
    esperando_recibir_count = len(en_espera) - esperando_entregar_count
    abrir_ingresar_id = request.args.get('abrir_ingresar', type=int)

    celulares_activos = Product.query.filter(
        Product.tipo_inventario == 'celulares',
        Product.cantidad_stock > 0,
        ~Product.maneos.any(Maneo.estado == 'PENDIENTE')
    ).order_by(Product.fecha_creacion.desc()).all()

    return render_template(
        'celulares/cambios.html',
        en_espera=en_espera,
        historial=historial,
        celulares_activos=celulares_activos,
        esperando_entregar_count=esperando_entregar_count,
        esperando_recibir_count=esperando_recibir_count,
        abrir_ingresar_id=abrir_ingresar_id
    )


@celulares_bp.route('/cambios/nuevo', methods=['POST'])
@login_required
def nuevo_cambio():
    if not _verificar_acceso_cambios():
        flash('Acceso denegado.', 'danger')
        return redirect(url_for('index'))

    product_id = request.form.get('product_id')
    persona_nombre = request.form.get('persona_nombre', '').strip()
    persona_documento = request.form.get('persona_documento', '').strip() or None
    persona_telefono = request.form.get('persona_telefono', '').strip() or None
    observaciones = request.form.get('observaciones', '').strip() or None
    estado_inicial = request.form.get('estado_inicial', 'ENTREGADO_ESPERA_RECIBIR').strip()
    if estado_inicial not in ('ESPERANDO_ENTREGAR', 'ENTREGADO_ESPERA_RECIBIR'):
        estado_inicial = 'ENTREGADO_ESPERA_RECIBIR'

    if not product_id or not str(product_id).isdigit() or not persona_nombre:
        flash('Debes seleccionar un celular del inventario activo e indicar la persona que lo recibe.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))
    producto = Product.query.with_for_update().get(int(product_id))
    if not producto or producto.tipo_inventario != 'celulares':
        flash('El celular seleccionado no existe en el inventario de celulares.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))
    if producto.cantidad_stock < 1 or producto.maneo_activo:
        flash('El celular seleccionado ya no está disponible en stock.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))
    try:
        stock_anterior = producto.cantidad_stock
        producto.cantidad_stock -= 1

        nuevo_reg = CambioCelular(
            product_id=producto.id,
            persona_nombre=persona_nombre,
            persona_documento=persona_documento,
            persona_telefono=persona_telefono,
            observaciones=observaciones,
            estado=estado_inicial,
            usuario_id=current_user.id
        )
        db.session.add(nuevo_reg)
        db.session.flush()

        etiqueta_mov = 'Por entregar' if estado_inicial == 'ESPERANDO_ENTREGAR' else 'Entregado - Esperando recibir equipo'
        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio #{nuevo_reg.id} ({persona_nombre} · {etiqueta_mov})",
            stock_anterior=stock_anterior,
            stock_nuevo=producto.cantidad_stock
        )
        db.session.add(ajuste)
        db.session.commit()
        if estado_inicial == 'ESPERANDO_ENTREGAR':
            flash(f'Cambio #{nuevo_reg.id} registrado. "{producto.nombre}" quedó a la espera de entregar al cliente.', 'success')
        else:
            flash(f'Cambio #{nuevo_reg.id} marcado como ENTREGADO. Queda pendiente recibir el otro equipo e ingresarlo a inventario.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el cambio: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.cambios'))


@celulares_bp.route('/cambios/entregar/<int:id>', methods=['POST'])
@login_required
def entregar_cambio(id):
    if not _verificar_acceso_cambios():
        flash('Acceso denegado.', 'danger')
        return redirect(url_for('index'))

    cambio = CambioCelular.query.get_or_404(id)
    if cambio.estado != 'ESPERANDO_ENTREGAR':
        flash('Este cambio no está pendiente de entrega.', 'warning')
        return redirect(url_for('celulares_bp.cambios'))

    ingresar_ahora = request.form.get('ingresar_ahora') == '1'
    try:
        cambio.estado = 'ENTREGADO_ESPERA_RECIBIR'
        db.session.commit()
        if ingresar_ahora:
            flash(f'Cambio #{cambio.id} entregado. Ahora ingresa el equipo recibido al inventario.', 'success')
            return redirect(url_for('celulares_bp.cambios', abrir_ingresar=cambio.id))
        flash(f'Cambio #{cambio.id} marcado como ENTREGADO. Queda a la espera de recibir el equipo e ingresarlo a inventario.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al marcar la entrega: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.cambios'))


@celulares_bp.route('/cambios/devolver/<int:id>', methods=['POST'])
@login_required
def devolver_cambio(id):
    if not _verificar_acceso_cambios():
        flash('Acceso denegado.', 'danger')
        return redirect(url_for('index'))

    cambio_dev = CambioCelular.query.get_or_404(id)
    if cambio_dev.estado not in _CAMBIO_ESTADOS_PENDIENTES:
        flash('Este registro de cambio ya fue resuelto anteriormente.', 'warning')
        return redirect(url_for('celulares_bp.cambios'))
    cambio = cambio_dev
    producto = Product.query.with_for_update().get(cambio.product_id)
    if not producto:
        flash('No se encontró el celular asociado en la base de datos.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))
    if producto.maneo_activo:
        flash('El celular tiene un maneo pendiente y no puede devolverse aquí.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))
    if producto.cantidad_stock > 0:
        flash('El celular ya figura con stock activo en el inventario.', 'warning')
        return redirect(url_for('celulares_bp.cambios'))
    try:
        stock_anterior = producto.cantidad_stock
        producto.cantidad_stock = 1

        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Devolución de Cambio #{cambio.id}",
            stock_anterior=stock_anterior,
            stock_nuevo=1
        )
        db.session.add(ajuste)

        cambio.estado = 'DEVUELTO'
        cambio.fecha_resolucion = obtener_hora_bogota()
        cambio.resuelto_por_id = current_user.id
        db.session.commit()
        flash(f'Celular "{producto.nombre}" devuelto al inventario activo exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al devolver el celular al inventario: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.cambios'))

@celulares_bp.route('/cambios/dar-otro/<int:id>', methods=['POST'])
@login_required
def dar_otro_cambio(id):
    if not _verificar_acceso_cambios():
        flash('Acceso denegado.', 'danger')
        return redirect(url_for('index'))

    cambio = CambioCelular.query.get_or_404(id)
    if cambio.estado not in _CAMBIO_ESTADOS_PENDIENTES:
        flash('Este registro de cambio ya fue resuelto anteriormente.', 'warning')
        return redirect(url_for('celulares_bp.cambios'))
    if cambio.estado == 'ESPERANDO_ENTREGAR':
        flash('Primero debes marcar el cambio como Entregado antes de ingresar el equipo recibido al inventario.', 'warning')
        return redirect(url_for('celulares_bp.cambios'))
    marca = request.form.get('marca', '').strip()
    modelo_celular = request.form.get('modelo_celular', '').strip()
    color = request.form.get('color', '').strip()
    bateria = request.form.get('bateria', '').strip()
    memoria = request.form.get('memoria', '').strip()
    imei = request.form.get('imei', '').strip() or None
    imei2 = request.form.get('imei2', '').strip() or None
    proveedor = request.form.get('proveedor', '').strip()
    inventario_txt = request.form.get('inventario', '').strip()
    tipo_dispositivo = request.form.get('tipo_dispositivo', 'Celular').strip()

    if not marca or not modelo_celular or not imei:
        flash('Marca, referencia e IMEI 1 son obligatorios para ingresar el nuevo dispositivo.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))
    try:
        if imei:
            existente = Product.query.filter_by(imei=imei).first()
            if existente:
                if existente.cantidad_stock > 0:
                    flash(f'El IMEI "{imei}" ya se encuentra activo en el inventario ({existente.nombre}).', 'danger')
                    return redirect(url_for('celulares_bp.cambios'))
                existente.imei = f"{imei}-OLD-{existente.id}"
                db.session.flush()

        precio_costo_str = request.form.get('precio_costo', '0').replace(',', '').replace('.', '').strip()
        precio_sugerido_str = request.form.get('precio_sugerido', '0').replace(',', '').replace('.', '').strip()
        precio_minimo_str = request.form.get('precio_minimo', '0').replace(',', '').replace('.', '').strip()
        precio_maneo_str = request.form.get('precio_maneo', '').replace(',', '').replace('.', '').strip()
        costo_val = float(precio_costo_str) if precio_costo_str else 0.0
        maneo_val = resolver_precio_maneo(precio_maneo_str, costo_val)

        if tipo_dispositivo and tipo_dispositivo != 'Otro':
            nombre_completo = f"{tipo_dispositivo} {marca} {modelo_celular} {color} {memoria}".strip()
        else:
            nombre_completo = f"{marca} {modelo_celular} {color} {memoria}".strip()

        sku_base = f"CMB-{cambio.id}-{datetime.now().strftime('%Y%m%d%H%M%S')}"

        imagen_filename = None
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                filename = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{filename}"
                upload_folder = current_app.config['UPLOAD_FOLDER']
                if not os.path.exists(upload_folder):
                    os.makedirs(upload_folder)
                file.save(os.path.join(upload_folder, filename))
                imagen_filename = filename

        nuevo = Product(
            nombre=nombre_completo,
            sku=sku_base,
            tipo_inventario='celulares',
            cantidad_stock=1,
            precio_costo=costo_val,
            precio_minimo=float(precio_minimo_str) if precio_minimo_str else 0.0,
            precio_maneo=maneo_val,
            precio_sugerido=float(precio_sugerido_str) if precio_sugerido_str else 0.0,
            marca=marca,
            modelo_celular=modelo_celular,
            color=color,
            bateria=bateria,
            memoria=memoria,
            imei=imei,
            imei2=imei2,
            proveedor=proveedor,
            inventario=inventario_txt,
            imagen=imagen_filename
        )
        db.session.add(nuevo)
        db.session.flush()

        ajuste = StockAdjustment(
            product_id=nuevo.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Ingreso por Cambio #{cambio.id} ({cambio.persona_nombre})",
            stock_anterior=0,
            stock_nuevo=1
        )
        db.session.add(ajuste)

        cambio.nuevo_product_id = nuevo.id
        cambio.estado = 'COMPLETADO'
        cambio.fecha_resolucion = obtener_hora_bogota()
        cambio.resuelto_por_id = current_user.id

        db.session.commit()
        flash(f'Cambio #{cambio.id} completado. "{nuevo.nombre}" ingresó al inventario activo.', 'success')
    except IntegrityError:
        db.session.rollback()
        flash(f'El IMEI "{imei}" ya existe registrado en la base de datos.', 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el nuevo celular del cambio: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.cambios'))


@celulares_bp.route('/cambios/editar/<int:id>', methods=['POST'])
@login_required
def editar_cambio(id):
    if not _verificar_acceso_cambios():
        flash('Acceso denegado.', 'danger')
        return redirect(url_for('index'))

    cambio = CambioCelular.query.get_or_404(id)
    persona_nombre = request.form.get('persona_nombre', '').strip()
    persona_documento = request.form.get('persona_documento', '').strip() or None
    persona_telefono = request.form.get('persona_telefono', '').strip() or None
    observaciones = request.form.get('observaciones', '').strip() or None

    if not persona_nombre:
        flash('El nombre de la persona es obligatorio.', 'danger')
        return redirect(url_for('celulares_bp.cambios'))

    try:
        cambio.persona_nombre = persona_nombre
        cambio.persona_documento = persona_documento
        cambio.persona_telefono = persona_telefono
        cambio.observaciones = observaciones
        db.session.commit()
        flash(f'Cambio #{cambio.id} actualizado correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar el cambio: {str(e)}', 'danger')

    return redirect(url_for('celulares_bp.cambios'))

