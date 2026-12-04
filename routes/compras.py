import re
from datetime import datetime, timedelta
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from decorators import admin_required
from models import (
    db, Compra, CompraDetalle, Product, ProductVariant,
    Provider, ProviderInvoice, StockAdjustment,
    SEDE_BODEGA, obtener_sedes_sistema, obtener_sede_operativa, obtener_sede_principal, obtener_hora_bogota, resolver_precio_maneo
)

compras_bp = Blueprint('compras_bp', __name__)


def _slug_sede(sede_nombre):
    return re.sub(r'[^A-Z0-9]+', '', (sede_nombre or '').upper())[:10] or 'SEDE'


@compras_bp.route('/', methods=['GET'])
@login_required
@admin_required
def index():
    sedes = obtener_sedes_sistema()
    sede_filtro = request.args.get('sede', '').strip()
    fecha_inicio_str = request.args.get('fecha_inicio', '').strip()
    fecha_fin_str = request.args.get('fecha_fin', '').strip()

    query = Compra.query.options(
        joinedload(Compra.provider),
        joinedload(Compra.usuario),
        joinedload(Compra.detalles)
    )

    if sede_filtro:
        query = query.filter(Compra.sede_destino == sede_filtro)
    if fecha_inicio_str:
        try:
            f_ini = datetime.strptime(fecha_inicio_str, '%Y-%m-%d')
            query = query.filter(Compra.fecha_compra >= f_ini)
        except ValueError:
            pass
    if fecha_fin_str:
        try:
            f_fin = datetime.strptime(fecha_fin_str, '%Y-%m-%d') + timedelta(days=1)
            query = query.filter(Compra.fecha_compra < f_fin)
        except ValueError:
            pass

    compras = query.order_by(Compra.fecha_compra.desc()).limit(100).all()

    total_invertido = sum(Decimal(str(c.monto_total or 0)) for c in compras)
    total_unidades = sum(sum(d.cantidad or 0 for d in c.detalles) for c in compras)
    compras_credito = sum(1 for c in compras if c.estado_pago == 'CREDITO')

    return render_template(
        'compras/index.html',
        compras=compras,
        sedes=sedes,
        sede_filtro=sede_filtro,
        fecha_inicio=fecha_inicio_str,
        fecha_fin=fecha_fin_str,
        total_invertido=total_invertido,
        total_unidades=total_unidades,
        compras_credito=compras_credito
    )


@compras_bp.route('/nueva', methods=['GET', 'POST'])
@login_required
@admin_required
def nueva():
    if request.method == 'POST':
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'error': 'Formato de solicitud inválido (se esperaba JSON).'}), 400

        sede_destino = (data.get('sede_destino') or obtener_sede_operativa(current_user)).strip()
        provider_id = data.get('provider_id') or None
        if provider_id:
            try:
                provider_id = int(provider_id)
            except (TypeError, ValueError):
                provider_id = None
        proveedor_nombre = (data.get('proveedor_nombre') or '').strip() or None
        numero_factura = (data.get('numero_factura') or '').strip() or None
        metodo_pago = (data.get('metodo_pago') or 'efectivo').strip()
        observaciones = (data.get('observaciones') or '').strip() or None
        registrar_cxp = bool(data.get('registrar_cxp', False))
        items = data.get('items') or []

        if not items:
            return jsonify({'error': 'Debes agregar al menos un producto a la compra.'}), 400

        provider_obj = Provider.query.get(provider_id) if provider_id else None
        if provider_obj and not proveedor_nombre:
            proveedor_nombre = provider_obj.nombre

        estado_pago = 'CREDITO' if metodo_pago == 'credito' else 'PAGADA'

        try:
            nueva_compra = Compra(
                numero_factura=numero_factura,
                provider_id=provider_obj.id if provider_obj else None,
                proveedor_nombre=proveedor_nombre,
                sede_destino=sede_destino,
                monto_total=Decimal('0.00'),
                metodo_pago=metodo_pago,
                estado_pago=estado_pago,
                observaciones=observaciones,
                usuario_id=current_user.id,
                fecha_compra=obtener_hora_bogota()
            )
            db.session.add(nueva_compra)
            db.session.flush()

            monto_total = Decimal('0.00')
            ahora = obtener_hora_bogota()

            for idx, item in enumerate(items):
                modo = (item.get('modo') or 'existente').strip()
                cantidad = int(item.get('cantidad') or 1)
                if cantidad <= 0:
                    raise ValueError('La cantidad debe ser mayor a 0.')

                costo_u = Decimal(str(item.get('costo_unitario') or 0))
                if costo_u < 0:
                    raise ValueError('El costo unitario no puede ser negativo.')

                precio_min = Decimal(str(item.get('precio_minimo') or 0))
                precio_sug = Decimal(str(item.get('precio_sugerido') or 0))
                precio_maneo_val = Decimal(str(resolver_precio_maneo(item.get('precio_maneo'), costo_u)))

                if modo == 'existente':
                    prod_id = int(item.get('product_id'))
                    var_id = item.get('variant_id')
                    var_id = int(var_id) if var_id else None

                    orig = Product.query.with_for_update().get(prod_id)
                    if not orig:
                        raise ValueError(f'El producto ID {prod_id} no existe.')

                    # Si el producto seleccionado es de otra sede, buscar o crear su espejo en sede_destino
                    if (orig.sede or SEDE_BODEGA) == sede_destino:
                        destino_prod = orig
                    else:
                        destino_prod = Product.query.filter_by(
                            tipo_inventario=orig.tipo_inventario,
                            sede=sede_destino,
                            nombre=orig.nombre
                        ).first()
                        if not destino_prod:
                            sede_slug = _slug_sede(sede_destino)
                            base_sku = f"{orig.sku}-{sede_slug}"
                            sku_final = base_sku[:50]
                            c = 1
                            while Product.query.filter_by(sku=sku_final).first():
                                suf = f"-{c}"
                                sku_final = f"{base_sku[:50 - len(suf)]}{suf}"
                                c += 1
                            destino_prod = Product(
                                nombre=orig.nombre,
                                sku=sku_final,
                                tipo_inventario='tienda',
                                sede=sede_destino,
                                cantidad_stock=0,
                                precio_costo=costo_u if costo_u > 0 else orig.precio_costo,
                                precio_minimo=precio_min if precio_min > 0 else orig.precio_minimo,
                                precio_maneo=precio_maneo_val if precio_maneo_val > 0 else orig.obtener_precio_maneo(),
                                precio_sugerido=precio_sug if precio_sug > 0 else orig.precio_sugerido,
                                imagen=orig.imagen,
                                observacion=orig.observacion
                            )
                            db.session.add(destino_prod)
                            db.session.flush()

                    if var_id:
                        var_orig = ProductVariant.query.get(var_id)
                        nombre_var = var_orig.nombre_variante if var_orig else 'Estándar'
                        var_dest = ProductVariant.query.filter_by(
                            product_id=destino_prod.id,
                            nombre_variante=nombre_var
                        ).first()
                        if not var_dest:
                            var_dest = ProductVariant(
                                product_id=destino_prod.id,
                                nombre_variante=nombre_var,
                                cantidad_stock=0,
                                precio_costo=costo_u if costo_u > 0 else (var_orig.precio_costo if var_orig else destino_prod.precio_costo),
                                precio_minimo=precio_min if precio_min > 0 else (var_orig.precio_minimo if var_orig else destino_prod.precio_minimo),
                                precio_maneo=precio_maneo_val if precio_maneo_val > 0 else (orig.obtener_precio_maneo(var_orig) if var_orig else destino_prod.obtener_precio_maneo()),
                                precio_sugerido=precio_sug if precio_sug > 0 else (var_orig.precio_sugerido if var_orig else destino_prod.precio_sugerido),
                            )
                            db.session.add(var_dest)
                            db.session.flush()

                        stock_ant = var_dest.cantidad_stock
                        var_dest.cantidad_stock += cantidad
                        if costo_u > 0:
                            var_dest.precio_costo = costo_u
                        variant_used_id = var_dest.id
                        stock_new = var_dest.cantidad_stock
                    else:
                        stock_ant = destino_prod.cantidad_stock
                        destino_prod.cantidad_stock += cantidad
                        if costo_u > 0:
                            destino_prod.precio_costo = costo_u
                        variant_used_id = None
                        stock_new = destino_prod.cantidad_stock

                    db.session.add(StockAdjustment(
                        product_id=destino_prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Compra #{nueva_compra.id} ({sede_destino})",
                        stock_anterior=stock_ant,
                        stock_nuevo=stock_new
                    ))
                    nombre_detalle = destino_prod.nombre
                    sku_imei_detalle = destino_prod.sku
                    tipo_inv_detalle = destino_prod.tipo_inventario
                    prod_used_id = destino_prod.id

                elif modo == 'nuevo_accesorio':
                    nombre_nuevo = (item.get('nombre') or '').strip()
                    sku_nuevo = (item.get('sku') or '').strip() or f"ACC-{ahora.strftime('%Y%m%d%H%M%S')}-{idx}"
                    if not nombre_nuevo:
                        raise ValueError('El nombre del nuevo accesorio es obligatorio.')
                    if Product.query.filter_by(sku=sku_nuevo).first():
                        sku_nuevo = f"{sku_nuevo[:40]}-{ahora.strftime('%H%M%S')}{idx}"

                    nuevo_prod = Product(
                        nombre=nombre_nuevo,
                        sku=sku_nuevo,
                        tipo_inventario='tienda',
                        sede=sede_destino,
                        cantidad_stock=cantidad,
                        precio_costo=costo_u,
                        precio_minimo=precio_min if precio_min > 0 else costo_u,
                        precio_maneo=precio_maneo_val if precio_maneo_val > 0 else costo_u,
                        precio_sugerido=precio_sug if precio_sug > 0 else costo_u,
                        proveedor=proveedor_nombre
                    )
                    db.session.add(nuevo_prod)
                    db.session.flush()

                    db.session.add(StockAdjustment(
                        product_id=nuevo_prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Compra #{nueva_compra.id} - Alta ({sede_destino})",
                        stock_anterior=0,
                        stock_nuevo=cantidad
                    ))
                    prod_used_id = nuevo_prod.id
                    variant_used_id = None
                    tipo_inv_detalle = 'tienda'
                    nombre_detalle = nombre_nuevo
                    sku_imei_detalle = sku_nuevo

                elif modo in ('nuevo_celular', 'nuevo_tecnologia'):
                    tipo_inv_detalle = 'celulares' if modo == 'nuevo_celular' else 'tecnologia'
                    cantidad = 1  # Equipos con serial/IMEI son unitarios
                    marca = (item.get('marca') or '').strip()
                    modelo = (item.get('modelo') or '').strip()
                    color = (item.get('color') or '').strip()
                    memoria = (item.get('memoria') or '').strip()
                    bateria = (item.get('bateria') or '').strip()
                    imei = (item.get('imei') or '').strip() or None
                    imei2 = (item.get('imei2') or '').strip() or None
                    tipo_disp = (item.get('tipo_dispositivo') or ('Celular' if tipo_inv_detalle == 'celulares' else 'Computador')).strip()

                    if not marca or not modelo:
                        raise ValueError('Marca y referencia son obligatorias para equipos.')
                    if imei and Product.query.filter_by(imei=imei).first():
                        raise ValueError(f'El IMEI/Serial "{imei}" ya existe en el inventario.')

                    nombre_equipo = f"{tipo_disp} {marca} {modelo} {color} {memoria}".strip()
                    pref = 'TEC' if tipo_inv_detalle == 'tecnologia' else 'CEL'
                    sku_eq = f"{pref}-{ahora.strftime('%Y%m%d%H%M%S')}-{idx}"

                    nuevo_eq = Product(
                        nombre=nombre_equipo,
                        sku=sku_eq,
                        tipo_inventario=tipo_inv_detalle,
                        sede=sede_destino,
                        cantidad_stock=1,
                        precio_costo=costo_u,
                        precio_minimo=precio_min if precio_min > 0 else costo_u,
                        precio_maneo=precio_maneo_val if precio_maneo_val > 0 else costo_u,
                        precio_sugerido=precio_sug if precio_sug > 0 else costo_u,
                        marca=marca,
                        modelo_celular=modelo,
                        color=color,
                        memoria=memoria,
                        bateria=bateria,
                        imei=imei,
                        imei2=imei2,
                        proveedor=proveedor_nombre,
                        inventario=(item.get('estado_equipo') or 'Nuevo').strip()
                    )
                    db.session.add(nuevo_eq)
                    db.session.flush()

                    db.session.add(StockAdjustment(
                        product_id=nuevo_eq.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Compra #{nueva_compra.id} - Alta ({sede_destino})",
                        stock_anterior=0,
                        stock_nuevo=1
                    ))
                    prod_used_id = nuevo_eq.id
                    variant_used_id = None
                    nombre_detalle = nombre_equipo
                    sku_imei_detalle = imei or sku_eq
                else:
                    raise ValueError(f'Modo de ítem no válido: {modo}')

                subtotal = costo_u * cantidad
                monto_total += subtotal

                db.session.add(CompraDetalle(
                    compra_id=nueva_compra.id,
                    product_id=prod_used_id,
                    variant_id=variant_used_id,
                    tipo_inventario=tipo_inv_detalle,
                    nombre_producto=nombre_detalle,
                    sku_o_imei=sku_imei_detalle,
                    cantidad=cantidad,
                    costo_unitario=costo_u,
                    subtotal=subtotal
                ))

            nueva_compra.monto_total = monto_total

            # Si se eligió proveedor y registrar cuenta por pagar
            if provider_obj and (registrar_cxp or estado_pago == 'CREDITO') and monto_total > 0:
                db.session.add(ProviderInvoice(
                    provider_id=provider_obj.id,
                    monto_total=monto_total,
                    numero_factura=numero_factura or f"COMPRA-{nueva_compra.id}",
                    descripcion=f"Compra #{nueva_compra.id} ({sede_destino})"
                ))

            db.session.commit()
            return jsonify({
                'success': True,
                'compra_id': nueva_compra.id,
                'message': f'Compra #{nueva_compra.id} registrada e ingresada a {sede_destino}.'
            }), 201

        except ValueError as ve:
            db.session.rollback()
            return jsonify({'error': str(ve)}), 400
        except Exception as e:
            db.session.rollback()
            return jsonify({'error': f'Error al registrar compra: {str(e)}'}), 500

    # GET
    sedes = obtener_sedes_sistema()
    proveedores = Provider.query.order_by(Provider.nombre.asc()).all()
    accesorios = Product.query.options(joinedload(Product.variantes)).filter(
        Product.tipo_inventario == 'tienda'
    ).order_by(Product.nombre.asc()).all()

    accesorios_json = []
    for p in accesorios:
        accesorios_json.append({
            'id': p.id,
            'nombre': p.nombre,
            'sku': p.sku,
            'sede': p.sede or SEDE_BODEGA,
            'stock': p.total_stock,
            'precio_costo': float(p.precio_costo or 0),
            'precio_minimo': float(p.precio_minimo or 0),
            'precio_sugerido': float(p.precio_sugerido or 0),
            'variantes': [
                {'id': v.id, 'nombre': v.nombre_variante, 'stock': v.cantidad_stock}
                for v in p.variantes
            ]
        })

    return render_template(
        'compras/nueva.html',
        sedes=sedes,
        proveedores=proveedores,
        accesorios_json=accesorios_json
    )


@compras_bp.route('/<int:id>', methods=['GET'])
@login_required
@admin_required
def detalle(id):
    compra = Compra.query.options(
        joinedload(Compra.provider),
        joinedload(Compra.usuario),
        joinedload(Compra.detalles).joinedload(CompraDetalle.producto),
        joinedload(Compra.detalles).joinedload(CompraDetalle.variante)
    ).get_or_404(id)
    return render_template('compras/detalle.html', compra=compra)
