from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from models import db, Product, ProductVariant, Maneo, StockAdjustment, Sale, SaleDetail, SalePayment, SaleClient, obtener_hora_bogota, normalizar_distribucion_socio
from decorators import admin_required

maneos_bp = Blueprint('maneos_bp', __name__)

@maneos_bp.route('/')
@login_required
@admin_required
def index():
    # Listar todos los maneos activos (PENDIENTES) y un historial reciente de cerrados
    activos = Maneo.query.filter_by(estado='PENDIENTE').order_by(Maneo.fecha_prestamo.desc()).all()
    historial = Maneo.query.filter(Maneo.estado != 'PENDIENTE').order_by(Maneo.fecha_resolucion.desc()).limit(50).all()
    return render_template('maneos/index.html', activos=activos, historial=historial)

@maneos_bp.route('/prestar', methods=['POST'])
@login_required
@admin_required
def prestar():
    sku_busqueda = request.form.get('sku_busqueda', '').strip()
    local_vecino = request.form.get('local_vecino', '').strip()
    cantidad = int(request.form.get('cantidad', 1))

    if not sku_busqueda or not local_vecino or cantidad < 1:
        flash("Todos los campos son obligatorios y la cantidad debe ser mayor a 0.", "danger")
        return redirect(url_for('maneos_bp.index'))

    # Buscar el producto o variante por SKU
    producto = Product.query.filter_by(sku=sku_busqueda).first()
    variant_id = request.form.get('variant_id')
    variante = None

    if not producto:
        flash(f"No se encontró ningún producto con el SKU: {sku_busqueda}", "warning")
        return redirect(url_for('maneos_bp.index'))

    if producto.variantes:
        if not variant_id:
            flash(f"El producto '{producto.nombre}' tiene subcategorías. Debes especificar cuál vas a prestar.", "warning")
            return redirect(url_for('maneos_bp.index'))
            
        variante = ProductVariant.query.get(variant_id)
        if not variante or variante.product_id != producto.id:
            flash("Variante inválida.", "danger")
            return redirect(url_for('maneos_bp.index'))
            
        if variante.cantidad_stock < cantidad:
            flash(f"Stock insuficiente. Solo hay {variante.cantidad_stock} unidades disponibles de esta subcategoría.", "danger")
            return redirect(url_for('maneos_bp.index'))
            
        # Descontar Inventario Variante
        stock_anterior = variante.cantidad_stock
        variante.cantidad_stock -= cantidad
        producto.cantidad_stock -= cantidad # Reflejar en base
        
        # Registrar Ajuste
        from models import StockAdjustment
        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Préstamo (Maneo) a {local_vecino} (Subcat: {variante.nombre_variante})",
            stock_anterior=stock_anterior,
            stock_nuevo=variante.cantidad_stock
        )
        db.session.add(ajuste)
    else:
        if producto.cantidad_stock < cantidad:
            flash(f"Stock insuficiente. Solo hay {producto.cantidad_stock} unidades disponibles.", "danger")
            return redirect(url_for('maneos_bp.index'))
            
        # Descontar Inventario Base
        stock_anterior = producto.cantidad_stock
        producto.cantidad_stock -= cantidad
        
        # Registrar Ajuste
        from models import StockAdjustment
        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Préstamo (Maneo) a {local_vecino}",
            stock_anterior=stock_anterior,
            stock_nuevo=producto.cantidad_stock
        )
        db.session.add(ajuste)

    # 1. Crear el Maneo tomando obligatoriamente el precio_maneo del producto/variante (o costo como respaldo)
    dest_m, pct_loc_m, pct_san_m = normalizar_distribucion_socio(
        request.form.get('destino_ganancia', 'LOCAL'),
        request.form.get('porcentaje_local', 100)
    )
    nuevo_maneo = Maneo(
        product_id=producto.id,
        variant_id=variante.id if variante else None,
        local_vecino=local_vecino,
        cantidad=cantidad,
        precio_maneo=float(producto.obtener_precio_maneo(variante)),
        estado='PENDIENTE',
        destino_ganancia=dest_m,
        porcentaje_local=pct_loc_m,
        porcentaje_santiago=pct_san_m
    )
    db.session.add(nuevo_maneo)

    try:
        db.session.commit()
        flash(f"Préstamo registrado exitosamente para {local_vecino}.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al registrar el préstamo: {e}", "danger")

    return redirect(url_for('maneos_bp.index'))

@maneos_bp.route('/facturar/<int:id>', methods=['POST'])
@login_required
@admin_required
def facturar(id):
    maneo = Maneo.query.get_or_404(id)
    if maneo.estado != 'PENDIENTE':
        flash("Este maneo ya fue resuelto.", "warning")
        return redirect(url_for('maneos_bp.index'))

    # Precio fijo establecido del maneo (o precio_maneo/costo del producto como respaldo)
    if maneo.precio_maneo is not None and float(maneo.precio_maneo) > 0:
        precio_unidad = float(maneo.precio_maneo)
    else:
        precio_unidad = float(maneo.producto.obtener_precio_maneo(maneo.variante))
        maneo.precio_maneo = precio_unidad
    metodo_pago = request.form.get('metodo_pago', 'efectivo')
    
    # Datos del cliente
    cliente_nombre = request.form.get('cliente_nombre', '').strip()
    cliente_documento = request.form.get('cliente_documento', '').strip()
    cliente_telefono = request.form.get('cliente_telefono', '').strip()

    es_celular = (maneo.producto.tipo_inventario == 'celulares' or bool(maneo.producto.imei))
    if es_celular and (not cliente_nombre or not cliente_documento):
        flash("Para facturar un celular prestado en maneo, es obligatorio indicar el nombre y documento del cliente.", "warning")
        return redirect(url_for('maneos_bp.index'))

    total_venta = precio_unidad * maneo.cantidad

    # Crear la Venta
    nueva_venta = Sale(
        vendedor_id=current_user.id,
        monto_total=total_venta,
        metodo_pago=metodo_pago,
        tipo_venta='celulares' if es_celular else 'general'
    )
    db.session.add(nueva_venta)
    db.session.flush()

    # Añadir detalle
    detalle = SaleDetail(
        sale_id=nueva_venta.id,
        product_id=maneo.product_id,
        variant_id=maneo.variant_id,
        cantidad_vendida=maneo.cantidad,
        precio_venta_final=precio_unidad
    )
    db.session.add(detalle)
    db.session.flush()

    dest_fact, pct_loc_fact, pct_san_fact = normalizar_distribucion_socio(
        request.form.get('destino_ganancia') or getattr(maneo, 'destino_ganancia', 'LOCAL') or 'LOCAL',
        request.form.get('porcentaje_local') if request.form.get('porcentaje_local') not in (None, '') else getattr(maneo, 'porcentaje_local', 100)
    )
    maneo.destino_ganancia = dest_fact
    maneo.porcentaje_local = pct_loc_fact
    maneo.porcentaje_santiago = pct_san_fact
    nueva_venta.aplicar_distribucion_socio(dest_fact, pct_loc_fact)

    # Añadir pago (SalePayment)
    pago = SalePayment(
        sale_id=nueva_venta.id,
        metodo_pago=metodo_pago,
        monto=total_venta
    )
    db.session.add(pago)

    # Añadir cliente si fue proporcionado
    if cliente_nombre:
        cliente = SaleClient(
            sale_id=nueva_venta.id,
            nombre=cliente_nombre,
            documento=cliente_documento or '0',
            telefono=cliente_telefono or ''
        )
        db.session.add(cliente)

    # Actualizar estado del Maneo
    maneo.estado = 'FACTURADO'
    maneo.fecha_resolucion = obtener_hora_bogota()

    try:
        db.session.commit()
        flash(f"Maneo facturado correctamente. Venta #{nueva_venta.id} registrada por ${total_venta:,.0f}.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al facturar el maneo: {e}", "danger")

    return redirect(url_for('maneos_bp.index'))

@maneos_bp.route('/devolver/<int:id>', methods=['POST'])
@login_required
@admin_required
def devolver(id):
    maneo = Maneo.query.get_or_404(id)
    if maneo.estado != 'PENDIENTE':
        flash("Este maneo ya fue resuelto.", "warning")
        return redirect(url_for('maneos_bp.index'))

    # 1. Actualizar estado
    maneo.estado = 'DEVUELTO'
    maneo.fecha_resolucion = obtener_hora_bogota()

    # 2. Devolver stock
    producto = maneo.producto
    from models import StockAdjustment
    
    if maneo.variant_id:
        variante = ProductVariant.query.with_for_update().get(maneo.variant_id)
        if variante:
            stock_anterior = variante.cantidad_stock
            variante.cantidad_stock += maneo.cantidad
            producto.cantidad_stock += maneo.cantidad # Reflejar en base
            
            ajuste = StockAdjustment(
                product_id=producto.id,
                admin_id=current_user.id,
                tipo_movimiento=f"Devolución de Maneo de {maneo.local_vecino} (Subcat: {variante.nombre_variante})",
                stock_anterior=stock_anterior,
                stock_nuevo=variante.cantidad_stock
            )
            db.session.add(ajuste)
    else:
        stock_anterior = producto.cantidad_stock
        producto.cantidad_stock += maneo.cantidad
    
        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Devolución de Maneo de {maneo.local_vecino}",
            stock_anterior=stock_anterior,
            stock_nuevo=producto.cantidad_stock
        )
        db.session.add(ajuste)

    try:
        db.session.commit()
        flash(f"Maneo devuelto. {maneo.cantidad} unidades regresaron al stock.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al devolver el maneo: {e}", "danger")

    return redirect(url_for('maneos_bp.index'))
