import os
import re
from werkzeug.utils import secure_filename
from flask import current_app, Blueprint, render_template, request, redirect, url_for, flash, abort, send_file, jsonify
from flask_login import login_required, current_user
from models import db, Product, StockAdjustment, ProductVariant, SEDE_BODEGA, SEDE_GLOBAL, obtener_sedes_sistema, obtener_sede_activa, obtener_sede_operativa, resolver_sede_desde_valor, resolver_precio_maneo
from decorators import admin_required, admin_or_bodega_required, inventory_read_required, admin_or_vendedor_required, permiso_required
import pandas as pd
from io import BytesIO

inventory_bp = Blueprint('inventory_bp', __name__)

@inventory_bp.route('/', methods=['GET'])
@login_required
@inventory_read_required
def index():
    tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
    sede_arg = request.args.get('sede')
    if sede_arg == 'TODAS':
        sede_filtro = ''
    elif sede_arg and sede_arg.strip():
        sede_filtro = sede_arg.strip()
    else:
        sede_act = obtener_sede_activa(current_user)
        sede_filtro = '' if sede_act == SEDE_GLOBAL else sede_act
    q_filtro = request.args.get('q', '').strip()
    page = request.args.get('page', 1, type=int)
    per_page = 20

    base_q = Product.query.filter_by(tipo_inventario=tipo)
    if sede_filtro:
        base_q = base_q.filter_by(sede=sede_filtro)
    if q_filtro:
        from sqlalchemy import or_
        base_q = base_q.filter(or_(Product.sku.ilike(f'%{q_filtro}%'), Product.nombre.ilike(f'%{q_filtro}%')))

    # Paginación del listado principal
    paginacion = base_q.order_by(Product.nombre).paginate(
        page=page, per_page=per_page, error_out=False
    )
    productos = paginacion.items

    # --- KPIs de Inventario ---
    todos = base_q.all()
    total_productos = len(todos)

    valor_costo = 0.0
    valor_sugerido = 0.0
    total_unidades_fisicas = 0
    for p in todos:
        if p.variantes:
            for v in p.variantes:
                costo = float(v.precio_costo or p.precio_costo or 0)
                sugerido = float(v.precio_sugerido or p.precio_sugerido or 0)
                stock = v.cantidad_stock or 0
                valor_costo += costo * stock
                valor_sugerido += sugerido * stock
                total_unidades_fisicas += stock
        else:
            costo = float(p.precio_costo or 0)
            sugerido = float(p.precio_sugerido or 0)
            stock = p.cantidad_stock or 0
            valor_costo += costo * stock
            valor_sugerido += sugerido * stock
            total_unidades_fisicas += stock

    return render_template(
        'inventory/index.html',
        productos=productos,
        paginacion=paginacion,
        total_productos=total_productos,
        valor_costo=valor_costo,
        valor_sugerido=valor_sugerido,
        total_unidades_fisicas=total_unidades_fisicas,
        sede_filtro=sede_filtro,
        q_filtro=q_filtro
    )

@inventory_bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
@permiso_required('inv_ingresar', 'inv_editar')
def nuevo():
    if request.method == 'POST':
        # --- Manejo de Imagen ---
        imagen_filename = None
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                try:
                    file.save(os.path.join(current_app.config['UPLOAD_FOLDER'], filename))
                    imagen_filename = filename
                except OSError as e:
                    flash(f'Error al guardar la imagen (Revisa permisos o la ruta en el VPS): {str(e)}', 'danger')
                    return redirect(url_for('inventory_bp.nuevo'))

        # La instanciación agrupa todos los parámetros del nuevo producto
        tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
        
        # Recibir variantes
        v_nombres = request.form.getlist('v_nombre[]')
        v_stocks = request.form.getlist('v_stock[]')
        v_costos = request.form.getlist('v_costo[]')
        v_mins = request.form.getlist('v_min[]')
        v_maneos = request.form.getlist('v_maneo[]')
        v_sugs = request.form.getlist('v_sug[]')

        # Si hay variantes, el stock base del producto maestro se ignora o se pone en 0
        stock_base = 0 if v_nombres else int(request.form.get('cantidad_stock') or 0)

        sede_val = (request.form.get('sede') or obtener_sede_operativa(current_user)).strip()
        costo_base = float(request.form.get('precio_costo') or 0.0)
        maneo_base = resolver_precio_maneo(request.form.get('precio_maneo'), costo_base)

        nuevo_prod = Product(
            sku=request.form.get('sku').strip(),
            nombre=request.form.get('nombre').strip(),
            tipo_inventario=tipo,
            sede=sede_val,
            cantidad_stock=stock_base,
            precio_costo=costo_base,
            precio_minimo=float(request.form.get('precio_minimo') or 0.0),
            precio_maneo=maneo_base,
            precio_sugerido=float(request.form.get('precio_sugerido') or 0.0),
            imagen=imagen_filename,
            observacion=request.form.get('observacion')
        )
        
        try:
            db.session.add(nuevo_prod)
            db.session.flush() # Para obtener el ID del producto
            
            # Crear variantes si existen
            for i in range(len(v_nombres)):
                if not v_nombres[i]: continue
                costo_v = float(v_costos[i]) if v_costos[i] else nuevo_prod.precio_costo
                maneo_raw_v = v_maneos[i] if i < len(v_maneos) else None
                maneo_v = float(maneo_raw_v) if maneo_raw_v and float(maneo_raw_v) > 0 else resolver_precio_maneo(nuevo_prod.precio_maneo, costo_v)
                nueva_v = ProductVariant(
                    product_id=nuevo_prod.id,
                    nombre_variante=v_nombres[i],
                    cantidad_stock=int(v_stocks[i] or 0),
                    precio_costo=costo_v,
                    precio_minimo=float(v_mins[i]) if v_mins[i] else nuevo_prod.precio_minimo,
                    precio_maneo=maneo_v,
                    precio_sugerido=float(v_sugs[i]) if v_sugs[i] else nuevo_prod.precio_sugerido
                )
                db.session.add(nueva_v)

            db.session.commit()
            
            # Crear ajuste inicial automáticamente en el Kardex
            ajuste_inicial = StockAdjustment(
                product_id=nuevo_prod.id,
                admin_id=current_user.id,
                tipo_movimiento='Creación Inicial' + (' (con Variantes)' if v_nombres else ''),
                stock_anterior=0,
                stock_nuevo=nuevo_prod.total_stock
            )
            db.session.add(ajuste_inicial)
            db.session.commit()

            flash('Producto Maestro y sus subcategorías creados exitosamente.', 'success')
            return redirect(url_for('inventory_bp.index'))
        except Exception as e:
            db.session.rollback()
            flash(f'Error al intentar guardar el producto: {str(e)}', 'danger')
            
    return render_template('inventory/form.html')

@inventory_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_required
@permiso_required('inv_editar')
def editar_producto(id):
    # get_or_404 protege la ruta en caso de que se envíe un ID inexistente en la URL
    producto = Product.query.get_or_404(id)
    tipo = 'bodega' if current_user.rol in ['bodega', 'vendedor_bodega'] else 'tienda'
    if current_user.rol != 'admin' and producto.tipo_inventario != tipo:
        abort(403)
    
    if request.method == 'POST':
        stock_total_anterior = producto.total_stock
        
        # Actualizar Imagen si se sube una nueva
        print("DEBUG: Processing POST request for /editar/" + str(id))
        if 'imagen' in request.files:
            file = request.files['imagen']
            print("DEBUG: 'imagen' found in request.files. filename:", file.filename)
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                print("DEBUG: secure_filename is:", filename)
                try:
                    file.save(os.path.join(current_app.config['UPLOAD_FOLDER'], filename))
                    print("DEBUG: file saved successfully to:", os.path.join(current_app.config['UPLOAD_FOLDER'], filename))
                    producto.imagen = filename
                except OSError as e:
                    print("DEBUG: OSError saving file:", e)
                    flash(f'Error al guardar la imagen (Revisa permisos o la ruta en el VPS): {str(e)}', 'danger')
                    return redirect(url_for('inventory_bp.editar_producto', id=id))
        else:
            print("DEBUG: 'imagen' NOT found in request.files")
                
                
        # Datos básicos
        producto.sku = request.form.get('sku').strip()
        producto.nombre = request.form.get('nombre').strip()
        if request.form.get('sede'):
            producto.sede = request.form.get('sede').strip()
        costo_base = float(request.form.get('precio_costo') or 0.0)
        producto.precio_costo = costo_base
        producto.precio_minimo = float(request.form.get('precio_minimo') or 0.0)
        producto.precio_maneo = resolver_precio_maneo(request.form.get('precio_maneo'), costo_base)
        producto.precio_sugerido = float(request.form.get('precio_sugerido') or 0.0)
        producto.observacion = request.form.get('observacion')
        
        # Sincronización de Variantes
        v_ids = request.form.getlist('variant_id[]')
        v_nombres = request.form.getlist('v_nombre[]')
        v_stocks = request.form.getlist('v_stock[]')
        v_costos = request.form.getlist('v_costo[]')
        v_mins = request.form.getlist('v_min[]')
        v_maneos = request.form.getlist('v_maneo[]')
        v_sugs = request.form.getlist('v_sug[]')

        ids_en_formulario = [int(vid) for vid in v_ids if vid]
        
        # 1. Eliminar las que ya no están en el formulario
        for v_existente in producto.variantes[:]:
            if v_existente.id not in ids_en_formulario:
                db.session.delete(v_existente)
        
        # 2. Actualizar o crear
        if not v_nombres:
            # Si no hay variantes, el stock es el base
            producto.cantidad_stock = int(request.form.get('cantidad_stock') or 0)
        else:
            # Si hay variantes, el stock base es 0
            producto.cantidad_stock = 0
            for i in range(len(v_nombres)):
                nombre_v = v_nombres[i]
                if not nombre_v: continue
                
                vid = v_ids[i] if i < len(v_ids) else None
                stock_v = int(v_stocks[i] or 0)
                costo_v = float(v_costos[i]) if v_costos[i] else producto.precio_costo
                min_v = float(v_mins[i]) if v_mins[i] else producto.precio_minimo
                maneo_raw_v = v_maneos[i] if i < len(v_maneos) else None
                maneo_v = float(maneo_raw_v) if maneo_raw_v and float(maneo_raw_v) > 0 else resolver_precio_maneo(producto.precio_maneo, costo_v)
                sug_v = float(v_sugs[i]) if v_sugs[i] else producto.precio_sugerido

                if vid:
                    # Actualizar existente
                    v_obj = ProductVariant.query.get(int(vid))
                    if v_obj:
                        v_obj.nombre_variante = nombre_v
                        v_obj.cantidad_stock = stock_v
                        v_obj.precio_costo = costo_v
                        v_obj.precio_minimo = min_v
                        v_obj.precio_maneo = maneo_v
                        v_obj.precio_sugerido = sug_v
                else:
                    # Crear nueva
                    nueva_v = ProductVariant(
                        product_id=producto.id,
                        nombre_variante=nombre_v,
                        cantidad_stock=stock_v,
                        precio_costo=costo_v,
                        precio_minimo=min_v,
                        precio_maneo=maneo_v,
                        precio_sugerido=sug_v
                    )
                    db.session.add(nueva_v)

        try:
            print("DEBUG: Attempting db.session.commit()")
            db.session.commit()
            print("DEBUG: db.session.commit() successful")
            
            # Registrar ajuste de stock si el TOTAL cambió
            stock_total_nuevo = producto.total_stock
            if stock_total_anterior != stock_total_nuevo:
                ajuste = StockAdjustment(
                    product_id=producto.id,
                    admin_id=current_user.id,
                    tipo_movimiento='Ajuste en Edición Maestro',
                    stock_anterior=stock_total_anterior,
                    stock_nuevo=stock_total_nuevo
                )
                db.session.add(ajuste)
                db.session.commit()
                
            flash('Producto Maestro actualizado correctamente.', 'success')
            return redirect(url_for('inventory_bp.index'))
        except Exception as e:
            print("DEBUG: Exception during commit! Exception:", str(e))
            db.session.rollback()
            flash(f'Error en la base de datos: {str(e)}', 'danger')

    # El objeto producto se pasa a Jinja para auto-poblar (pre-llenar) el formulario en modo edición
    return render_template('inventory/form.html', producto=producto)

@inventory_bp.route('/historial-ajustes')
@login_required
@admin_or_bodega_required
def historial_ajustes():
    tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
    ajustes = StockAdjustment.query.join(Product).filter(Product.tipo_inventario == tipo).order_by(StockAdjustment.fecha_ajuste.desc()).all()
    return render_template('inventory/historial_ajustes.html', ajustes=ajustes)

@inventory_bp.route('/ver/<int:id>', methods=['GET'])
@login_required
@inventory_read_required
def ver_producto(id):
    producto = Product.query.get_or_404(id)
    tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
    if current_user.rol != 'admin' and producto.tipo_inventario != tipo:
        abort(403)
    ajustes = StockAdjustment.query.filter_by(product_id=id).order_by(StockAdjustment.fecha_ajuste.desc()).all()
    return render_template('inventory/ver.html', producto=producto, ajustes=ajustes)

@inventory_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
@permiso_required('inv_editar')
def eliminar_producto(id):
    producto = Product.query.get_or_404(id)
    tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
    
    if producto.tipo_inventario != tipo:
        abort(403)
        
    from models import SaleDetail, Maneo, FacturaBodegaDetalle
    
    # 1. Validación de seguridad en cascada (No eliminar lo que tiene historia financiera/logística)
    if SaleDetail.query.filter_by(product_id=producto.id).first():
        flash('Acción denegada: El producto ya está vinculado a Historial de Ventas. Sugerencia: Ajustar stock a 0.', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    if Maneo.query.filter_by(product_id=producto.id).first():
        flash('Acción denegada: El producto tiene registros históticos en Maneos (Préstamos).', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    if FacturaBodegaDetalle.query.filter_by(producto_id=producto.id).first():
        flash('Acción denegada: El producto forma parte del detalle de una Factura Asignada.', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        # 2. Purgar dependencias suaves (Ajustes de Kardex)
        for ajuste in producto.ajustes_stock:
            db.session.delete(ajuste)
            
        # 3. Eliminar el producto madre (las Variantes se van automáticamente por regla delete-orphan de SQLAlchemy)
        nombre = producto.nombre
        db.session.delete(producto)
        db.session.commit()
        flash(f'Producto "{nombre}" fue borrado permanentemente del inventario.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error bloqueante en la base de datos: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/producto/<int:id>/agregar_variante', methods=['POST'])
@login_required
@admin_or_bodega_required
def agregar_variante(id):
    producto = Product.query.get_or_404(id)
    nombre_variante = request.form.get('nombre_variante')
    cantidad_stock = int(request.form.get('cantidad_stock', 0))
    
    precio_costo_req = request.form.get('precio_costo')
    precio_minimo_req = request.form.get('precio_minimo')
    precio_maneo_req = request.form.get('precio_maneo')
    precio_sugerido_req = request.form.get('precio_sugerido')

    if not nombre_variante:
        flash('El nombre de la variante es obligatorio.', 'danger')
        return redirect(url_for('inventory_bp.index'))

    costo_v = float(precio_costo_req) if precio_costo_req else producto.precio_costo
    maneo_v = float(precio_maneo_req) if precio_maneo_req and float(precio_maneo_req) > 0 else resolver_precio_maneo(producto.precio_maneo, costo_v)

    nueva_variante = ProductVariant(
        product_id=producto.id,
        nombre_variante=nombre_variante,
        cantidad_stock=cantidad_stock,
        precio_costo=costo_v,
        precio_minimo=float(precio_minimo_req) if precio_minimo_req else producto.precio_minimo,
        precio_maneo=maneo_v,
        precio_sugerido=float(precio_sugerido_req) if precio_sugerido_req else producto.precio_sugerido
    )
    try:
        db.session.add(nueva_variante)
        
        # Forzar el stock base a 0 para que el sistema calcule el valor usando solo las variantes
        producto.cantidad_stock = 0
        
        if cantidad_stock > 0:
            ajuste = StockAdjustment(
                product_id=producto.id,
                admin_id=current_user.id,
                tipo_movimiento=f'Creación de Subcategoría: {nombre_variante}',
                stock_anterior=0,
                stock_nuevo=cantidad_stock
            )
            db.session.add(ajuste)
            
        db.session.commit()
        flash(f'Variante "{nombre_variante}" agregada con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al agregar la variante.', 'danger')

    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variante/<int:id>/editar', methods=['POST'])
@login_required
@admin_or_bodega_required
def editar_variante(id):
    variante = ProductVariant.query.get_or_404(id)
    
    variante.nombre_variante = request.form.get('nombre_variante')
    stock_anterior = variante.cantidad_stock
    
    cantidad_stock_req = request.form.get('cantidad_stock')
    cantidad_sumar = request.form.get('cantidad_sumar')
    
    if cantidad_sumar and int(cantidad_sumar) != 0:
        variante.cantidad_stock += int(cantidad_sumar)
    elif cantidad_stock_req is not None:
        variante.cantidad_stock = int(cantidad_stock_req)
    
    precio_costo_req = request.form.get('precio_costo')
    precio_minimo_req = request.form.get('precio_minimo')
    precio_maneo_req = request.form.get('precio_maneo')
    precio_sugerido_req = request.form.get('precio_sugerido')
    
    if precio_costo_req: variante.precio_costo = float(precio_costo_req)
    if precio_minimo_req: variante.precio_minimo = float(precio_minimo_req)
    if precio_maneo_req is not None and str(precio_maneo_req).strip() != '':
        variante.precio_maneo = resolver_precio_maneo(precio_maneo_req, variante.precio_costo or 0)
    if precio_sugerido_req: variante.precio_sugerido = float(precio_sugerido_req)
    
    try:
        if stock_anterior != variante.cantidad_stock:
            ajuste = StockAdjustment(
                product_id=variante.product_id,
                admin_id=current_user.id,
                tipo_movimiento=f'Edición de stock Subcategoría: {variante.nombre_variante}',
                stock_anterior=stock_anterior,
                stock_nuevo=variante.cantidad_stock
            )
            db.session.add(ajuste)

        db.session.commit()
        flash('Variante editada con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al editar la variante.', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variantes_masivo/<int:producto_id>', methods=['POST'])
@login_required
@admin_or_bodega_required
def editar_variantes_masivo(producto_id):
    v_ids = request.form.getlist('v_id[]')
    nombres = request.form.getlist('nombre_variante[]')
    sumas = request.form.getlist('cantidad_sumar[]')
    costos = request.form.getlist('precio_costo[]')
    minimos = request.form.getlist('precio_minimo[]')
    maneos = request.form.getlist('precio_maneo[]')
    sugs = request.form.getlist('precio_sugerido[]')
    
    cambios_realizados = 0

    for i, vid_str in enumerate(v_ids):
        try:
            vid = int(vid_str)
            variante = ProductVariant.query.get(vid)
            if not variante or variante.product_id != producto_id:
                continue
                
            # Actualizar nombres si cambiaron
            if nombres[i].strip() and variante.nombre_variante != nombres[i].strip():
                variante.nombre_variante = nombres[i].strip()
                cambios_realizados += 1
            
            # Sumar stock
            stock_anterior = variante.cantidad_stock
            if sumas[i] and int(sumas[i]) != 0:
                variante.cantidad_stock += int(sumas[i])
                ajuste = StockAdjustment(
                    product_id=variante.product_id,
                    admin_id=current_user.id,
                    tipo_movimiento=f'Edición masiva de stock Subcategoría: {variante.nombre_variante}',
                    stock_anterior=stock_anterior,
                    stock_nuevo=variante.cantidad_stock
                )
                db.session.add(ajuste)
                cambios_realizados += 1
                
            # Precios
            if costos[i] and float(costos[i]) != variante.precio_costo:
                variante.precio_costo = float(costos[i])
                cambios_realizados += 1
            if minimos[i] and float(minimos[i]) != variante.precio_minimo:
                variante.precio_minimo = float(minimos[i])
                cambios_realizados += 1
            if i < len(maneos) and maneos[i] != '' and float(maneos[i]) != float(variante.precio_maneo or 0):
                variante.precio_maneo = resolver_precio_maneo(maneos[i], variante.precio_costo or 0)
                cambios_realizados += 1
            if sugs[i] and float(sugs[i]) != variante.precio_sugerido:
                variante.precio_sugerido = float(sugs[i])
                cambios_realizados += 1

        except Exception as e:
            continue
            
    if cambios_realizados > 0:
        try:
            db.session.commit()
            flash('Subcategorías actualizadas masivamente con éxito.', 'success')
        except Exception as e:
            db.session.rollback()
            flash('Error al guardar los cambios masivos.', 'danger')
    else:
        flash('No se detectaron cambios en las subcategorías.', 'info')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variante/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_or_bodega_required
def eliminar_variante(id):
    variante = ProductVariant.query.get_or_404(id)
    
    from models import SaleDetail
    # Validar si ya hay ventas facturadas con esta variante para evitar conflictos en el Balance Financiero
    if SaleDetail.query.filter_by(variant_id=variante.id).first():
        flash('Acción denegada: No se puede eliminar una variante que tiene ventas facturadas (por integridad financiera). Sugerencia: Actualiza su stock a 0.', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        nombre = variante.nombre_variante
        product_id = variante.product_id
        stock_anterior = variante.cantidad_stock
        
        db.session.delete(variante)
        
        if stock_anterior > 0:
            ajuste = StockAdjustment(
                product_id=product_id,
                admin_id=current_user.id,
                tipo_movimiento=f'Eliminación de Subcategoría: {nombre}',
                stock_anterior=stock_anterior,
                stock_nuevo=0
            )
            db.session.add(ajuste)
            
        db.session.commit()
        flash(f'La subcategoría "{nombre}" fue borrada exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error grave en servidor al eliminar la variante: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/plantilla-importacion')
@login_required
@permiso_required('inv_ingresar', 'inv_editar')
def descargar_plantilla():
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.worksheet.datavalidation import DataValidation

    # Crear un DataFrame de estructura requerida
    sedes_activas = obtener_sedes_sistema()
    sede_ej = sedes_activas[0] if sedes_activas else 'LOCAL 136'
    df = pd.DataFrame(columns=['sku', 'nombre', 'subcategoria', 'inventario', 'cantidad_stock', 'precio_costo', 'precio_minimo', 'precio_maneo', 'precio_sugerido', 'observacion'])

    # Filas de ejemplo para guiar al usuario
    df.loc[0] = ['SKU-EJEMPLO-01', 'Audífonos Bluetooth Inalambricos', '', sede_ej, 50, 10000, 14000, 12000, 20000, 'Producto sencillo sin variantes']
    df.loc[1] = ['SKU-EJEMPLO-02', 'Cargador Original Carga Rápida', 'Color Negro', sede_ej, 100, 5000, 7500, 6000, 12000, 'Ejemplo de Variante/Subcategoría']
    df.loc[2] = ['SKU-EJEMPLO-02', 'Cargador Original Carga Rápida', 'Color Blanco', sede_ej, 30, 5000, 7500, 6000, 12000, 'Se agrupará al mismo SKU']

    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Plantilla Accesorios')
        wb = writer.book
        ws = writer.sheets['Plantilla Accesorios']

        ws_cat = wb.create_sheet(title='Catalogo')
        ws_cat.sheet_state = 'hidden'
        subcats = ['Única', 'Original', 'Genérico', 'Color Negro', 'Color Blanco', 'Color Azul', 'Tipo C', 'Lightning', 'Micro USB', 'Silicone Case']
        ws_cat.cell(row=1, column=1, value='SUBCATEGORIA')
        for r_idx, val in enumerate(subcats, start=2):
            ws_cat.cell(row=r_idx, column=1, value=val)
        ws_cat.cell(row=1, column=2, value='INVENTARIO')
        for r_idx, val in enumerate(sedes_activas, start=2):
            ws_cat.cell(row=r_idx, column=2, value=val)

        header_fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
        header_font = Font(color='FFFFFF', bold=True, size=10)
        for col_idx in range(1, 11):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
            ws.column_dimensions[cell.column_letter].width = 24 if col_idx in (2, 3, 10) else 16
        ws.freeze_panes = 'A2'

        dv_sub = DataValidation(
            type='list',
            formula1=f"Catalogo!$A$2:$A${len(subcats) + 1}",
            allow_blank=True,
            errorStyle='warning',
            promptTitle='Subcategoría / Variante',
            prompt='Opcional: elige una variante común o escribe otra manualmente.'
        )
        dv_sub.showInputMessage = True
        dv_sub.showErrorMessage = True
        ws.add_data_validation(dv_sub)
        dv_sub.add('C2:C500')

        if sedes_activas:
            dv_inv = DataValidation(
                type='list',
                formula1=f"Catalogo!$B$2:$B${len(sedes_activas) + 1}",
                allow_blank=True,
                errorStyle='warning',
                promptTitle='Inventario / Local',
                prompt='Elige el local o escribe solo el número (ej: 136, 1108).'
            )
            dv_inv.showInputMessage = True
            dv_inv.showErrorMessage = True
            ws.add_data_validation(dv_inv)
            dv_inv.add('D2:D500')

    output.seek(0)
    return send_file(output, download_name="plantilla_importacion.xlsx", as_attachment=True, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

@inventory_bp.route('/importar', methods=['POST'])
@login_required
@permiso_required('inv_ingresar', 'inv_editar')
def importar_inventario():
    if 'archivo' not in request.files:
        flash('No se seleccionó ningún archivo.', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    archivo = request.files['archivo']
    if archivo.filename == '':
        flash('Ningún archivo seleccionado.', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    if not (archivo.filename.endswith('.xlsx') or archivo.filename.endswith('.csv')):
        flash('Formato no válido. Solo debes subir archivos .xlsx o .csv', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        # Lectura con pandas según la extensión
        if archivo.filename.endswith('.csv'):
            df = pd.read_csv(archivo)
        else:
            df = pd.read_excel(archivo)
            
        required_cols = ['sku', 'nombre', 'cantidad_stock', 'precio_costo', 'precio_minimo', 'precio_maneo', 'precio_sugerido', 'observacion']
        
        # Limpieza de encabezados para evitar problemas por mayúsculas o espacios accidentales
        df.columns = [str(c).strip().lower() for c in df.columns]
        
        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            flash(f"El archivo rechazado. Faltan las siguientes columnas: {', '.join(missing)}", 'danger')
            return redirect(url_for('inventory_bp.index'))
            
        if 'subcategoria' not in df.columns:
            df['subcategoria'] = ''
            
        tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
        creados = 0
        actualizados = 0
        omitidos_vendedor = 0
        conteo_por_sede = {}
        sedes_activas = obtener_sedes_sistema()
        sede_defecto = (request.form.get('sede_defecto') or '').strip() or obtener_sede_operativa(current_user)
        
        for idx, row in df.iterrows():
            sku_raw = str(row['sku']).strip()
            if not sku_raw or sku_raw.lower() == 'nan':
                continue
                
            # Limpiar cantidades para evitar errores NaN o Nulls
            cant = int(row['cantidad_stock']) if pd.notna(row['cantidad_stock']) else 0
            costo = float(row['precio_costo']) if pd.notna(row['precio_costo']) else 0.0
            minimo = float(row['precio_minimo']) if pd.notna(row['precio_minimo']) else 0.0
            maneo = resolver_precio_maneo(row['precio_maneo'] if pd.notna(row['precio_maneo']) else None, costo)
            sugerido = float(row['precio_sugerido']) if pd.notna(row['precio_sugerido']) else 0.0
            nombre_val = str(row['nombre']).strip()
            
            subcat_val = str(row['subcategoria']).strip() if 'subcategoria' in row and pd.notna(row['subcategoria']) else ''
            if subcat_val.lower() == 'nan': subcat_val = ''
            
            obs_val = str(row['observacion']).strip() if pd.notna(row['observacion']) else ''
            if obs_val.lower() == 'nan':
                obs_val = ''

            sede_val = None
            for col_cand in ('sede', 'inventario', 'local', 'sucursal'):
                if col_cand in df.columns and pd.notna(row.get(col_cand)):
                    cand_str = str(row.get(col_cand)).strip()
                    if cand_str and cand_str.lower() != 'nan':
                        sede_res = resolver_sede_desde_valor(cand_str, sedes_activas)
                        sede_val = sede_res or cand_str.upper()
                        break
            if not sede_val:
                sede_val = sede_defecto

            slug_sede = re.sub(r'[^A-Z0-9]+', '', sede_val.upper())[:10] or 'SEDE'
            sku_sede = f"{sku_raw[:38]}-{slug_sede}"

            prod = Product.query.filter_by(sku=sku_raw, tipo_inventario=tipo, sede=sede_val).first()
            if not prod:
                prod = Product.query.filter_by(sku=sku_sede, tipo_inventario=tipo, sede=sede_val).first()
            
            if prod:
                if not current_user.tiene_permiso('inv_editar') and current_user.rol != 'admin':
                    omitidos_vendedor += 1
                    continue
                # Si EXISTE el producto padre
                if subcat_val:
                    variante = ProductVariant.query.filter_by(product_id=prod.id, nombre_variante=subcat_val).first()
                    if variante:
                        # Actualizar variante existente
                        stock_anterior = variante.cantidad_stock
                        variante.cantidad_stock += cant
                        variante.precio_costo = costo
                        variante.precio_minimo = minimo
                        variante.precio_maneo = maneo
                        variante.precio_sugerido = sugerido
                        
                        if cant > 0:
                            ajuste = StockAdjustment(
                                product_id=prod.id,
                                admin_id=current_user.id,
                                tipo_movimiento=f'Ingreso Masivo Subcategoría {subcat_val}',
                                stock_anterior=stock_anterior,
                                stock_nuevo=variante.cantidad_stock
                            )
                            db.session.add(ajuste)
                        actualizados += 1
                    else:
                        # Crear nueva variante dentro del producto existente
                        nueva_variante = ProductVariant(
                            product_id=prod.id,
                            nombre_variante=subcat_val,
                            cantidad_stock=cant,
                            precio_costo=costo,
                            precio_minimo=minimo,
                            precio_maneo=maneo,
                            precio_sugerido=sugerido
                        )
                        db.session.add(nueva_variante)
                        # También sumar al historial para el Kardex
                        ajuste = StockAdjustment(
                            product_id=prod.id,
                            admin_id=current_user.id,
                            tipo_movimiento=f'Creación Excel Subcategoría {subcat_val}',
                            stock_anterior=0,
                            stock_nuevo=cant
                        )
                        db.session.add(ajuste)
                        creados += 1
                else:
                    # Sin variante, actualizar producto base
                    stock_anterior = prod.cantidad_stock
                    prod.cantidad_stock += cant
                    prod.precio_costo = costo
                    prod.precio_minimo = minimo
                    prod.precio_maneo = maneo
                    prod.precio_sugerido = sugerido
                    prod.nombre = nombre_val 
                    prod.observacion = obs_val
                    
                    if cant > 0:
                        ajuste = StockAdjustment(
                            product_id=prod.id,
                            admin_id=current_user.id,
                            tipo_movimiento='Suma por Ingreso Masivo (Excel)',
                            stock_anterior=stock_anterior,
                            stock_nuevo=prod.cantidad_stock
                        )
                        db.session.add(ajuste)
                    actualizados += 1
            else:
                # CREAR NUEVO PRODUCTO MAESTRO
                sku_final = sku_raw
                if Product.query.filter_by(sku=sku_final).first():
                    sku_final = sku_sede
                    cnt_sku = 1
                    while Product.query.filter_by(sku=sku_final).first():
                        suf = f"-{cnt_sku}"
                        sku_final = f"{sku_sede[:50 - len(suf)]}{suf}"
                        cnt_sku += 1

                nuevo_prod = Product(
                    sku=sku_final,
                    nombre=nombre_val,
                    tipo_inventario=tipo,
                    sede=sede_val,
                    inventario=sede_val,
                    cantidad_stock=cant if not subcat_val else 0, # Si provee subcat, todo el stock se va a la subcat
                    precio_costo=costo,
                    precio_minimo=minimo,
                    precio_maneo=maneo,
                    precio_sugerido=sugerido,
                    observacion=obs_val
                )
                db.session.add(nuevo_prod)
                db.session.flush() # Generar ID autoincremental
                
                if subcat_val:
                    # Insertar variante atada al nuevo producto
                    nueva_variante = ProductVariant(
                        product_id=nuevo_prod.id,
                        nombre_variante=subcat_val,
                        cantidad_stock=cant,
                        precio_costo=costo,
                        precio_minimo=minimo,
                        precio_maneo=maneo,
                        precio_sugerido=sugerido
                    )
                    db.session.add(nueva_variante)
                    
                    ajuste = StockAdjustment(
                        product_id=nuevo_prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f'Cr. Inicial Excel + Subcat {subcat_val}',
                        stock_anterior=0,
                        stock_nuevo=cant
                    )
                    db.session.add(ajuste)
                else:
                    ajuste = StockAdjustment(
                        product_id=nuevo_prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento='Creación Inicial (Excel)',
                        stock_anterior=0,
                        stock_nuevo=nuevo_prod.cantidad_stock
                    )
                    db.session.add(ajuste)
                creados += 1
            conteo_por_sede[sede_val] = conteo_por_sede.get(sede_val, 0) + 1
                
        db.session.commit()
        resumen_sedes = ", ".join(f"{k}: {v}" for k, v in conteo_por_sede.items())
        if not current_user.tiene_permiso('inv_editar') and current_user.rol != 'admin':
            msg = f'Carga masiva completada. Productos creados: {creados}.'
            if resumen_sedes:
                msg += f' ({resumen_sedes})'
            if omitidos_vendedor > 0:
                msg += f' ({omitidos_vendedor} SKUs ya existentes omitidos porque este perfil no tiene permiso de editar existentes).'
            flash(msg, 'success')
        else:
            msg = f'Carga masiva completada exitosamente. Productos creados: {creados} | Agregados a stock existente: {actualizados}.'
            if resumen_sedes:
                msg += f' ({resumen_sedes})'
            flash(msg, 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error leyendo las filas de tu archivo: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/api/search')
@login_required
@inventory_read_required
def api_search():
    query = request.args.get('q', '').strip()
    tipo = 'bodega' if current_user.rol == 'bodega' else 'tienda'
    
    if len(query) < 2:
        return jsonify([])
    
    from sqlalchemy import or_
    productos = Product.query.filter_by(tipo_inventario=tipo).filter(
        or_(
            Product.sku.ilike(f'%{query}%'),
            Product.nombre.ilike(f'%{query}%')
        )
    ).limit(10).all()
    
    results = []
    for p in productos:
        results.append({
            'id': p.id,
            'sku': p.sku,
            'nombre': p.nombre,
            'stock': p.total_stock,
            'url': url_for('inventory_bp.ver_producto', id=p.id)
        })
    
    return jsonify(results)
