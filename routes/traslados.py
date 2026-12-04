import re
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from sqlalchemy.orm import joinedload
from models import (
    db, Product, ProductVariant, Traslado, StockAdjustment,
    SEDE_BODEGA, obtener_sedes_sistema, obtener_hora_bogota
)

traslados_bp = Blueprint('traslados_bp', __name__)


def _check_traslados_access():
    if current_user.rol != 'admin' and not current_user.tiene_permiso('traslados'):
        abort(403)


def _sede_usuario_actual():
    if current_user.rol == 'admin':
        return SEDE_BODEGA
    return current_user.sucursal or 'LOCAL 136'


def _slug_sede(sede_nombre):
    return re.sub(r'[^A-Z0-9]+', '', (sede_nombre or '').upper())[:10] or 'SEDE'


@traslados_bp.route('/', methods=['GET'])
@login_required
def index():
    _check_traslados_access()
    sedes = obtener_sedes_sistema()
    mi_sede = _sede_usuario_actual()
    sede_filtro = request.args.get('sede', '').strip()
    estado_filtro = request.args.get('estado', '').strip().upper()

    # Pendientes por recibir en mi sede (para admin: BODEGA PRINCIPAL o filtro, para vendedor: su sucursal)
    if current_user.rol == 'admin':
        pendientes_recibir = Traslado.query.options(
            joinedload(Traslado.producto),
            joinedload(Traslado.variante),
            joinedload(Traslado.usuario_envia)
        ).filter(Traslado.estado == 'PENDIENTE').order_by(Traslado.fecha_envio.desc()).all()
    else:
        pendientes_recibir = Traslado.query.options(
            joinedload(Traslado.producto),
            joinedload(Traslado.variante),
            joinedload(Traslado.usuario_envia)
        ).filter(
            Traslado.estado == 'PENDIENTE',
            Traslado.sede_destino == mi_sede
        ).order_by(Traslado.fecha_envio.desc()).all()

    # Historial completo (admin ve todo; vendedor ve los que envía o recibe su sede)
    hist_query = Traslado.query.options(
        joinedload(Traslado.producto),
        joinedload(Traslado.variante),
        joinedload(Traslado.usuario_envia),
        joinedload(Traslado.usuario_recibe)
    )
    if current_user.rol != 'admin':
        hist_query = hist_query.filter(
            or_(Traslado.sede_origen == mi_sede, Traslado.sede_destino == mi_sede)
        )
    elif sede_filtro:
        hist_query = hist_query.filter(
            or_(Traslado.sede_origen == sede_filtro, Traslado.sede_destino == sede_filtro)
        )

    if estado_filtro in ('PENDIENTE', 'ACEPTADO', 'RECHAZADO'):
        hist_query = hist_query.filter(Traslado.estado == estado_filtro)

    historial = hist_query.order_by(Traslado.fecha_envio.desc()).limit(120).all()

    # Productos disponibles para trasladar (tienda, celulares, tecnologia con stock > 0)
    prod_query = Product.query.options(joinedload(Product.variantes)).filter(
        Product.tipo_inventario.in_(['tienda', 'celulares', 'tecnologia'])
    )
    if current_user.rol != 'admin':
        prod_query = prod_query.filter(Product.sede == mi_sede)

    productos_raw = prod_query.order_by(Product.nombre.asc()).all()
    productos_disponibles = []
    for p in productos_raw:
        if p.total_stock <= 0:
            continue
        variantes_list = [
            {'id': v.id, 'nombre': v.nombre_variante, 'stock': v.cantidad_stock}
            for v in p.variantes if v.cantidad_stock > 0
        ]
        productos_disponibles.append({
            'id': p.id,
            'nombre': p.nombre,
            'sku': p.sku,
            'imei': p.imei or '',
            'tipo_inventario': p.tipo_inventario,
            'sede': p.sede or SEDE_BODEGA,
            'stock': p.total_stock,
            'variantes': variantes_list
        })

    return render_template(
        'traslados/index.html',
        sedes=sedes,
        mi_sede=mi_sede,
        pendientes_recibir=pendientes_recibir,
        historial=historial,
        productos_disponibles=productos_disponibles,
        sede_filtro=sede_filtro,
        estado_filtro=estado_filtro
    )


@traslados_bp.route('/enviar', methods=['POST'])
@login_required
def enviar():
    _check_traslados_access()
    mi_sede = _sede_usuario_actual()

    product_id = request.form.get('product_id', type=int)
    variant_id = request.form.get('variant_id', type=int)
    cantidad = request.form.get('cantidad', type=int) or 1
    sede_destino = (request.form.get('sede_destino') or '').strip()
    observaciones = (request.form.get('observaciones') or '').strip() or None

    if not product_id or not sede_destino or cantidad < 1:
        flash('Debes seleccionar producto, sede destino y una cantidad válida.', 'danger')
        return redirect(url_for('traslados_bp.index'))

    producto = Product.query.with_for_update().get_or_404(product_id)
    if producto.tipo_inventario not in ('tienda', 'celulares', 'tecnologia'):
        flash('Este tipo de producto no está habilitado para traslados entre sedes.', 'danger')
        return redirect(url_for('traslados_bp.index'))

    sede_origen = producto.sede or SEDE_BODEGA
    if current_user.rol != 'admin' and sede_origen != mi_sede:
        flash('Solo puedes trasladar productos que se encuentren actualmente en tu sede.', 'danger')
        return redirect(url_for('traslados_bp.index'))

    if sede_destino == sede_origen:
        flash('La sede destino debe ser diferente a la sede de origen.', 'warning')
        return redirect(url_for('traslados_bp.index'))

    variante = None
    try:
        if producto.variantes:
            if not variant_id:
                flash('Este producto tiene subcategorías; selecciona la subcategoría a trasladar.', 'warning')
                return redirect(url_for('traslados_bp.index'))
            variante = ProductVariant.query.with_for_update().get(variant_id)
            if not variante or variante.product_id != producto.id:
                flash('Subcategoría inválida.', 'danger')
                return redirect(url_for('traslados_bp.index'))
            if variante.cantidad_stock < cantidad:
                flash(f'Stock insuficiente en "{variante.nombre_variante}". Disponible: {variante.cantidad_stock}.', 'danger')
                return redirect(url_for('traslados_bp.index'))

            stock_anterior = variante.cantidad_stock
            variante.cantidad_stock -= cantidad
            if producto.cantidad_stock and producto.cantidad_stock >= cantidad:
                producto.cantidad_stock -= cantidad
            stock_nuevo = variante.cantidad_stock
        else:
            if producto.cantidad_stock < cantidad:
                flash(f'Stock insuficiente en "{producto.nombre}". Disponible: {producto.cantidad_stock}.', 'danger')
                return redirect(url_for('traslados_bp.index'))

            stock_anterior = producto.cantidad_stock
            producto.cantidad_stock -= cantidad
            stock_nuevo = producto.cantidad_stock

        nuevo_traslado = Traslado(
            product_id=producto.id,
            variant_id=variante.id if variante else None,
            cantidad=cantidad,
            sede_origen=sede_origen,
            sede_destino=sede_destino,
            estado='PENDIENTE',
            observaciones=observaciones,
            usuario_envia_id=current_user.id,
            fecha_envio=obtener_hora_bogota()
        )
        db.session.add(nuevo_traslado)
        db.session.flush()

        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Traslado #{nuevo_traslado.id} enviado ({sede_origen} -> {sede_destino})",
            stock_anterior=stock_anterior,
            stock_nuevo=stock_nuevo
        )
        db.session.add(ajuste)
        db.session.commit()
        flash(f'Traslado #{nuevo_traslado.id} enviado a {sede_destino}. Queda pendiente de aceptación en destino.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el traslado: {str(e)}', 'danger')

    return redirect(url_for('traslados_bp.index'))


@traslados_bp.route('/<int:id>/aceptar', methods=['POST'])
@login_required
def aceptar(id):
    _check_traslados_access()
    mi_sede = _sede_usuario_actual()
    traslado = Traslado.query.get_or_404(id)

    if traslado.estado != 'PENDIENTE':
        flash('Este traslado ya fue procesado anteriormente.', 'warning')
        return redirect(url_for('traslados_bp.index'))

    if current_user.rol != 'admin' and traslado.sede_destino != mi_sede:
        flash('Solo la sede destino o un administrador puede aceptar este traslado.', 'danger')
        return redirect(url_for('traslados_bp.index'))

    try:
        producto = Product.query.with_for_update().get(traslado.product_id)
        if not producto:
            raise ValueError('El producto original ya no existe.')

        # 1) Equipos únicos (celulares / tecnologia) o traslado completo del producto sin stock remanente en origen
        if producto.tipo_inventario in ('celulares', 'tecnologia') or (producto.total_stock == 0 and not producto.variantes):
            stock_ant = producto.cantidad_stock
            producto.sede = traslado.sede_destino
            producto.cantidad_stock = (producto.cantidad_stock or 0) + traslado.cantidad
            db.session.add(StockAdjustment(
                product_id=producto.id,
                admin_id=current_user.id,
                tipo_movimiento=f"Traslado #{traslado.id} aceptado en {traslado.sede_destino}",
                stock_anterior=stock_ant,
                stock_nuevo=producto.cantidad_stock
            ))
        else:
            # 2) Accesorios ('tienda'): buscar o crear copia en sede destino
            destino_prod = Product.query.filter_by(
                tipo_inventario='tienda',
                sede=traslado.sede_destino,
                nombre=producto.nombre
            ).first()

            if not destino_prod:
                sede_slug = _slug_sede(traslado.sede_destino)
                base_sku = f"{producto.sku}-{sede_slug}"
                sku_final = base_sku[:50]
                contador = 1
                while Product.query.filter_by(sku=sku_final).first():
                    suf = f"-{contador}"
                    sku_final = f"{base_sku[:50 - len(suf)]}{suf}"
                    contador += 1

                destino_prod = Product(
                    nombre=producto.nombre,
                    sku=sku_final,
                    tipo_inventario='tienda',
                    sede=traslado.sede_destino,
                    cantidad_stock=0 if traslado.variant_id else traslado.cantidad,
                    precio_costo=producto.precio_costo,
                    precio_minimo=producto.precio_minimo,
                    precio_maneo=producto.obtener_precio_maneo(),
                    precio_sugerido=producto.precio_sugerido,
                    imagen=producto.imagen,
                    observacion=producto.observacion
                )
                db.session.add(destino_prod)
                db.session.flush()
                stock_ant_dest = 0
            else:
                stock_ant_dest = destino_prod.total_stock
                if not traslado.variant_id:
                    destino_prod.cantidad_stock = (destino_prod.cantidad_stock or 0) + traslado.cantidad

            if traslado.variant_id:
                var_orig = ProductVariant.query.get(traslado.variant_id)
                nombre_var = var_orig.nombre_variante if var_orig else 'Estándar'
                var_dest = ProductVariant.query.filter_by(
                    product_id=destino_prod.id,
                    nombre_variante=nombre_var
                ).first()
                if var_dest:
                    var_dest.cantidad_stock = (var_dest.cantidad_stock or 0) + traslado.cantidad
                else:
                    var_dest = ProductVariant(
                        product_id=destino_prod.id,
                        nombre_variante=nombre_var,
                        cantidad_stock=traslado.cantidad,
                        precio_costo=var_orig.precio_costo if var_orig else destino_prod.precio_costo,
                        precio_minimo=var_orig.precio_minimo if var_orig else destino_prod.precio_minimo,
                        precio_maneo=producto.obtener_precio_maneo(var_orig) if var_orig else destino_prod.obtener_precio_maneo(),
                        precio_sugerido=var_orig.precio_sugerido if var_orig else destino_prod.precio_sugerido
                    )
                    db.session.add(var_dest)

            db.session.add(StockAdjustment(
                product_id=destino_prod.id,
                admin_id=current_user.id,
                tipo_movimiento=f"Traslado #{traslado.id} recibido desde {traslado.sede_origen}",
                stock_anterior=stock_ant_dest,
                stock_nuevo=stock_ant_dest + traslado.cantidad
            ))

        traslado.estado = 'ACEPTADO'
        traslado.usuario_recibe_id = current_user.id
        traslado.fecha_respuesta = obtener_hora_bogota()
        db.session.commit()
        flash(f'Traslado #{traslado.id} aceptado e ingresado al inventario de {traslado.sede_destino}.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al aceptar el traslado: {str(e)}', 'danger')

    return redirect(url_for('traslados_bp.index'))


@traslados_bp.route('/<int:id>/rechazar', methods=['POST'])
@login_required
def rechazar(id):
    _check_traslados_access()
    mi_sede = _sede_usuario_actual()
    traslado = Traslado.query.get_or_404(id)

    if traslado.estado != 'PENDIENTE':
        flash('Este traslado ya fue procesado.', 'warning')
        return redirect(url_for('traslados_bp.index'))

    if current_user.rol != 'admin' and traslado.sede_destino != mi_sede and traslado.sede_origen != mi_sede:
        flash('No tienes permiso para rechazar este traslado.', 'danger')
        return redirect(url_for('traslados_bp.index'))

    try:
        producto = Product.query.with_for_update().get(traslado.product_id)
        if producto:
            if traslado.variant_id:
                variante = ProductVariant.query.with_for_update().get(traslado.variant_id)
                if variante:
                    stock_ant = variante.cantidad_stock
                    variante.cantidad_stock += traslado.cantidad
                    db.session.add(StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Traslado #{traslado.id} rechazado (devuelto a {traslado.sede_origen})",
                        stock_anterior=stock_ant,
                        stock_nuevo=variante.cantidad_stock
                    ))
            else:
                stock_ant = producto.cantidad_stock
                producto.cantidad_stock += traslado.cantidad
                db.session.add(StockAdjustment(
                    product_id=producto.id,
                    admin_id=current_user.id,
                    tipo_movimiento=f"Traslado #{traslado.id} rechazado (devuelto a {traslado.sede_origen})",
                    stock_anterior=stock_ant,
                    stock_nuevo=producto.cantidad_stock
                ))

        traslado.estado = 'RECHAZADO'
        traslado.usuario_recibe_id = current_user.id
        traslado.fecha_respuesta = obtener_hora_bogota()
        db.session.commit()
        flash(f'Traslado #{traslado.id} rechazado. El stock fue devuelto a {traslado.sede_origen}.', 'info')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al rechazar el traslado: {str(e)}', 'danger')

    return redirect(url_for('traslados_bp.index'))
