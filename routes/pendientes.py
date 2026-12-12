from datetime import datetime
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from models import (
    db, Product, ProductVariant, ComboRegalo, Maneo, Sale, SaleDetail, SalePayment,
    SaleClient, Cliente, FacturaBodega, FacturaBodegaDetalle, AbonoBodega,
    StockAdjustment, SoporteTecnico, DeviceExchange, PendingDispatch, PendingDispatchItem,
    PendingDispatchAudit, obtener_hora_bogota, obtener_sedes_sistema, obtener_sede_activa,
    obtener_sede_operativa, SEDE_GLOBAL, resolver_precio_maneo, normalizar_distribucion_socio
)

pendientes_bp = Blueprint('pendientes_bp', __name__)

_SOPORTE_ACTIVOS = ['EN_DIAGNOSTICO', 'EN_REPARACION', 'LISTO_ENTREGA', 'En Revisión', 'Esperando Repuesto', 'Reparado']


def _verificar_acceso():
    if not current_user.is_authenticated:
        return False
    return current_user.rol == 'admin' or current_user.tiene_permiso('entregas_pendientes')


def _registrar_auditoria(dispatch_id, accion, branch_id, detalle):
    db.session.add(PendingDispatchAudit(
        dispatch_id=dispatch_id,
        user_id=current_user.id,
        accion=accion,
        branch_id=branch_id,
        detalle=detalle,
        fecha=obtener_hora_bogota()
    ))


def _ids_bloqueados_salida():
    sop = {
        r[0] for r in db.session.query(SoporteTecnico.product_id).filter(
            SoporteTecnico.product_id.isnot(None),
            SoporteTecnico.estado.in_(_SOPORTE_ACTIVOS)
        ).all()
    }
    camb = set()
    for s_id, e_id in db.session.query(
        DeviceExchange.product_salida_id, DeviceExchange.product_entrada_id
    ).filter(DeviceExchange.estado == 'PENDIENTE').all():
        if s_id:
            camb.add(s_id)
        if e_id:
            camb.add(e_id)
    return sop | camb


def _obtener_items_seleccionados(dispatch, raw_ids):
    ids_sel = set()
    for r in raw_ids or []:
        try:
            ids_sel.add(int(r))
        except (TypeError, ValueError):
            pass
    if not ids_sel:
        raise ValueError("Debes seleccionar al menos un ítem pendiente para aplicar esta acción.")
    seleccionados = [it for it in dispatch.items if it.id in ids_sel and it.estado_item == 'PENDIENTE']
    if not seleccionados:
        raise ValueError("Ninguno de los ítems seleccionados se encuentra en estado PENDIENTE.")
    return seleccionados


def _reintegrar_item_stock(it, sede, motivo):
    if it.es_combo and it.combo:
        for comp in it.combo.items:
            prod_base = it.combo._resolver_producto_para_sede(comp.producto, sede)
            if not prod_base:
                continue
            prod_c = Product.query.with_for_update().get(prod_base.id)
            cant_ret = (comp.cantidad or 1) * (it.cantidad or 1)
            var_c = None
            if comp.variant_id and comp.variante:
                if prod_c.id != comp.product_id:
                    var_c = ProductVariant.query.with_for_update().filter_by(
                        product_id=prod_c.id,
                        nombre_variante=comp.variante.nombre_variante
                    ).first()
                else:
                    var_c = ProductVariant.query.with_for_update().get(comp.variant_id)
            if var_c:
                s_ant = var_c.cantidad_stock
                var_c.cantidad_stock += cant_ret
                prod_c.cantidad_stock += cant_ret
                s_new = var_c.cantidad_stock
            else:
                s_ant = prod_c.cantidad_stock
                prod_c.cantidad_stock += cant_ret
                s_new = prod_c.cantidad_stock
            db.session.add(StockAdjustment(
                product_id=prod_c.id,
                admin_id=current_user.id,
                tipo_movimiento=f"{motivo} (Combo {it.combo.nombre})",
                stock_anterior=s_ant,
                stock_nuevo=s_new
            ))
        return

    if not it.product_id:
        return
    prod = Product.query.with_for_update().get(it.product_id)
    if not prod:
        return
    cant_ret = it.cantidad or 1
    if it.variant_id:
        var = ProductVariant.query.with_for_update().get(it.variant_id)
        if var:
            s_ant = var.cantidad_stock
            var.cantidad_stock += cant_ret
            prod.cantidad_stock += cant_ret
            s_new = var.cantidad_stock
        else:
            s_ant = prod.cantidad_stock
            prod.cantidad_stock += cant_ret
            s_new = prod.cantidad_stock
    else:
        s_ant = prod.cantidad_stock
        prod.cantidad_stock += cant_ret
        s_new = prod.cantidad_stock

    db.session.add(StockAdjustment(
        product_id=prod.id,
        admin_id=current_user.id,
        tipo_movimiento=motivo,
        stock_anterior=s_ant,
        stock_nuevo=s_new
    ))


@pendientes_bp.route('/', methods=['GET'])
@login_required
def index():
    if not _verificar_acceso():
        abort(403)

    estado_filtro = (request.args.get('estado') or 'PENDIENTES').strip().upper()
    q = (request.args.get('q') or '').strip()
    sede_activa = obtener_sede_activa(current_user)

    base_q = PendingDispatch.query.options(
        joinedload(PendingDispatch.usuario),
        joinedload(PendingDispatch.items).joinedload(PendingDispatchItem.producto),
        joinedload(PendingDispatch.items).joinedload(PendingDispatchItem.variante),
        joinedload(PendingDispatch.items).joinedload(PendingDispatchItem.combo),
    )
    if sede_activa != SEDE_GLOBAL:
        base_q = base_q.filter(PendingDispatch.branch_id == sede_activa)

    todos = base_q.order_by(PendingDispatch.fecha_salida.desc()).all()

    pendientes_count = sum(1 for d in todos if d.estado in ('PENDIENTE', 'PARCIAL'))
    facturados_count = sum(1 for d in todos if any(it.estado_item == 'FACTURADO' for it in d.items))
    maneados_count = sum(1 for d in todos if any(it.estado_item == 'MANEADO' for it in d.items))
    cruzados_count = sum(1 for d in todos if any(it.estado_item == 'CRUZADO' for it in d.items))
    devueltos_count = sum(1 for d in todos if d.estado == 'DEVUELTO')

    filtrados = todos
    if estado_filtro == 'PENDIENTES':
        filtrados = [d for d in filtrados if d.estado in ('PENDIENTE', 'PARCIAL')]
    elif estado_filtro == 'COMPLETADO':
        filtrados = [d for d in filtrados if d.estado == 'COMPLETADO']
    elif estado_filtro == 'DEVUELTO':
        filtrados = [d for d in filtrados if d.estado == 'DEVUELTO']

    if q:
        ql = q.lower()
        filtrados = [
            d for d in filtrados
            if ql in (d.receptor_nombre or '').lower()
            or ql in (d.receptor_telefono or '').lower()
            or ql in (d.observacion or '').lower()
            or any(
                ql in (it.nombre_snapshot or '').lower()
                or ql in (it.imei_snapshot or '').lower()
                or ql in (it.negocio_cruce or '').lower()
                for it in d.items
            )
        ]

    receptores_frecuentes = []
    vistos = set()
    for d in todos:
        nom = (d.receptor_nombre or '').strip()
        if nom and nom.lower() not in vistos:
            vistos.add(nom.lower())
            receptores_frecuentes.append({'nombre': nom, 'telefono': d.receptor_telefono or ''})
        if len(receptores_frecuentes) >= 10:
            break

    combos_activos = ComboRegalo.query.filter_by(activo=True).order_by(ComboRegalo.nombre).all()

    auditorias_q = PendingDispatchAudit.query.options(joinedload(PendingDispatchAudit.usuario))
    if sede_activa != SEDE_GLOBAL:
        auditorias_q = auditorias_q.filter(PendingDispatchAudit.branch_id == sede_activa)
    auditorias = auditorias_q.order_by(PendingDispatchAudit.fecha.desc()).limit(40).all()

    return render_template(
        'pendientes/index.html',
        dispatches=filtrados,
        estado_filtro=estado_filtro,
        q=q,
        pendientes_count=pendientes_count,
        facturados_count=facturados_count,
        maneados_count=maneados_count,
        cruzados_count=cruzados_count,
        devueltos_count=devueltos_count,
        receptores_frecuentes=receptores_frecuentes,
        combos_activos=combos_activos,
        auditorias=auditorias,
        sedes=obtener_sedes_sistema(),
        sede_operativa=obtener_sede_operativa(current_user),
    )


@pendientes_bp.route('/buscar-productos', methods=['GET'])
@login_required
def buscar_productos():
    if not _verificar_acceso():
        abort(403)
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify([])

    sede_activa = obtener_sede_activa(current_user)
    bloqueados = _ids_bloqueados_salida()
    term = f"%{q}%"

    query = Product.query.options(joinedload(Product.variantes)).filter(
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
    )
    if sede_activa != SEDE_GLOBAL:
        query = query.filter(Product.sede == sede_activa)

    prods = query.order_by(Product.fecha_creacion.desc()).limit(18).all()
    salida = []
    for p in prods:
        if p.id in bloqueados:
            continue
        vars_disp = [
            {
                'id': v.id,
                'nombre': v.nombre_variante,
                'stock': v.cantidad_stock,
                'precio_sugerido': float(v.precio_sugerido if v.precio_sugerido is not None else (p.precio_sugerido or 0)),
                'precio_maneo': float(p.obtener_precio_maneo(v) or 0),
            }
            for v in (p.variantes or []) if v.cantidad_stock > 0
        ]
        if p.variantes and not vars_disp and (p.cantidad_stock or 0) <= 0:
            continue
        salida.append({
            'id': p.id,
            'nombre': p.nombre,
            'sku': p.sku,
            'imei': p.imei or '',
            'imei2': p.imei2 or '',
            'sede': p.sede or '',
            'stock': p.total_stock,
            'tipo_inventario': p.tipo_inventario,
            'precio_sugerido': float(p.precio_sugerido or 0),
            'precio_maneo': float(p.obtener_precio_maneo() or 0),
            'variantes': vars_disp,
        })
    return jsonify(salida)


@pendientes_bp.route('/crear', methods=['POST'])
@login_required
def crear():
    if not _verificar_acceso():
        abort(403)

    data = request.get_json(silent=True) or {}
    receptor_nombre = (data.get('receptor_nombre') or '').strip()
    receptor_telefono = (data.get('receptor_telefono') or '').strip() or None
    receptor_documento = (data.get('receptor_documento') or '').strip() or None
    destino_ganancia = (data.get('destino_ganancia') or 'LOCAL').strip().upper()
    if destino_ganancia not in ('LOCAL', 'SANTIAGO'):
        destino_ganancia = 'LOCAL'
    observacion = (data.get('observacion') or '').strip() or None
    items_payload = data.get('items') or []

    if not receptor_nombre:
        return jsonify({'error': 'Debes indicar el nombre del conocido o receptor.'}), 400
    if not items_payload:
        return jsonify({'error': 'Agrega al menos un producto o combo obsequio al ticket.'}), 400

    sede_activa = obtener_sede_activa(current_user)
    sede_operativa = obtener_sede_operativa(current_user)
    branch_id = (data.get('branch_id') or '').strip() or (sede_activa if sede_activa != SEDE_GLOBAL else sede_operativa)

    bloqueados = _ids_bloqueados_salida()

    try:
        dispatch = PendingDispatch(
            branch_id=branch_id,
            user_id=current_user.id,
            receptor_nombre=receptor_nombre,
            receptor_telefono=receptor_telefono,
            receptor_documento=receptor_documento,
            estado='PENDIENTE',
            destino_ganancia=destino_ganancia,
            observacion=observacion,
            fecha_salida=obtener_hora_bogota(),
            fecha_actualizacion=obtener_hora_bogota(),
        )
        db.session.add(dispatch)
        db.session.flush()

        resumen_items = []
        for it in items_payload:
            cant = int(it.get('cantidad') or 1)
            if cant <= 0:
                raise ValueError("La cantidad de cada ítem debe ser mayor a 0.")

            if it.get('es_combo') and it.get('combo_id'):
                combo = ComboRegalo.query.get(int(it['combo_id']))
                if not combo or not combo.items:
                    raise ValueError("El combo obsequio seleccionado no es válido.")
                for comp in combo.items:
                    prod_base = combo._resolver_producto_para_sede(comp.producto, branch_id)
                    if not prod_base:
                        raise ValueError(f"El accesorio '{comp.producto.nombre if comp.producto else 'N/A'}' del combo no está disponible en {branch_id}.")
                    prod_c = Product.query.with_for_update().get(prod_base.id)
                    cant_comp = (comp.cantidad or 1) * cant
                    var_c = None
                    if comp.variant_id and comp.variante:
                        if prod_c.id != comp.product_id:
                            var_c = ProductVariant.query.with_for_update().filter_by(
                                product_id=prod_c.id,
                                nombre_variante=comp.variante.nombre_variante
                            ).first()
                        else:
                            var_c = ProductVariant.query.with_for_update().get(comp.variant_id)
                    if var_c:
                        if cant_comp > var_c.cantidad_stock:
                            raise ValueError(f"Stock insuficiente de '{prod_c.nombre} - {var_c.nombre_variante}' para el combo '{combo.nombre}'.")
                        s_ant = var_c.cantidad_stock
                        var_c.cantidad_stock -= cant_comp
                        prod_c.cantidad_stock -= cant_comp
                        s_new = var_c.cantidad_stock
                    else:
                        if cant_comp > prod_c.cantidad_stock:
                            raise ValueError(f"Stock insuficiente de '{prod_c.nombre}' para el combo '{combo.nombre}'.")
                        s_ant = prod_c.cantidad_stock
                        prod_c.cantidad_stock -= cant_comp
                        s_new = prod_c.cantidad_stock

                    db.session.add(StockAdjustment(
                        product_id=prod_c.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Salida Por Definir #{dispatch.id} (Combo {combo.nombre}) -> {receptor_nombre}",
                        stock_anterior=s_ant,
                        stock_nuevo=s_new
                    ))

                precio_ref = Decimal(str(it.get('precio_ref') if it.get('precio_ref') is not None else (combo.precio_venta or 0)))
                db.session.add(PendingDispatchItem(
                    dispatch_id=dispatch.id,
                    combo_id=combo.id,
                    es_combo=True,
                    nombre_snapshot=f"🎁 Combo: {combo.nombre}",
                    cantidad=cant,
                    precio_unitario_ref=precio_ref,
                    estado_item='PENDIENTE'
                ))
                resumen_items.append(f"{cant}x Combo {combo.nombre}")
            else:
                prod_id = int(it.get('product_id'))
                var_id = int(it['variant_id']) if it.get('variant_id') else None
                prod = Product.query.with_for_update().get(prod_id)
                if not prod:
                    raise ValueError(f"Producto #{prod_id} no encontrado.")
                if prod.id in bloqueados:
                    raise ValueError(f"'{prod.nombre}' está bloqueado en Soporte Técnico o Cambio Pendiente.")
                if prod.tipo_inventario == 'celulares' or prod.imei:
                    cant = 1

                var = None
                if var_id:
                    var = ProductVariant.query.with_for_update().get(var_id)
                    if not var or var.product_id != prod.id:
                        raise ValueError(f"Subcategoría inválida para '{prod.nombre}'.")
                    if cant > var.cantidad_stock:
                        raise ValueError(f"Stock insuficiente en '{prod.nombre} - {var.nombre_variante}'.")
                    s_ant = var.cantidad_stock
                    var.cantidad_stock -= cant
                    prod.cantidad_stock -= cant
                    s_new = var.cantidad_stock
                    nombre_snap = f"{prod.nombre} [{var.nombre_variante}]"
                    precio_def = prod.precio_sugerido if var.precio_sugerido is None else var.precio_sugerido
                else:
                    if cant > prod.cantidad_stock:
                        raise ValueError(f"Stock insuficiente en '{prod.nombre}' (Disponible: {prod.cantidad_stock}).")
                    s_ant = prod.cantidad_stock
                    prod.cantidad_stock -= cant
                    s_new = prod.cantidad_stock
                    nombre_snap = prod.nombre
                    precio_def = prod.precio_sugerido or 0

                db.session.add(StockAdjustment(
                    product_id=prod.id,
                    admin_id=current_user.id,
                    tipo_movimiento=f"Salida Por Definir #{dispatch.id} -> {receptor_nombre}",
                    stock_anterior=s_ant,
                    stock_nuevo=s_new
                ))
                precio_ref = Decimal(str(it.get('precio_ref') if it.get('precio_ref') is not None else (precio_def or 0)))
                db.session.add(PendingDispatchItem(
                    dispatch_id=dispatch.id,
                    product_id=prod.id,
                    variant_id=var.id if var else None,
                    es_combo=False,
                    nombre_snapshot=nombre_snap,
                    imei_snapshot=prod.imei or None,
                    cantidad=cant,
                    precio_unitario_ref=precio_ref,
                    estado_item='PENDIENTE'
                ))
                resumen_items.append(f"{cant}x {nombre_snap}")

        _registrar_auditoria(
            dispatch.id,
            'SALIDA_CREADA',
            dispatch.branch_id,
            f"Entregado a {receptor_nombre}: {', '.join(resumen_items)}"
        )
        db.session.commit()
        return jsonify({
            'success': True,
            'dispatch_id': dispatch.id,
            'message': f"Entrega #{dispatch.id} registrada para {receptor_nombre} y descontada del inventario."
        }), 201
    except ValueError as val_err:
        db.session.rollback()
        return jsonify({'error': str(val_err)}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f"Error al registrar salida: {str(e)}"}), 500


@pendientes_bp.route('/<int:id>/facturar', methods=['POST'])
@login_required
def facturar(id):
    if not _verificar_acceso():
        abort(403)

    dispatch = PendingDispatch.query.get_or_404(id)
    raw_ids = request.form.getlist('item_ids[]')
    modalidad = (request.form.get('modalidad') or 'contado').strip().lower()
    if modalidad not in ('contado', 'credito'):
        modalidad = 'contado'

    dest = (request.form.get('destino_ganancia') or dispatch.destino_ganancia or 'LOCAL').strip().upper()
    if dest not in ('LOCAL', 'SANTIAGO'):
        dest = 'LOCAL'
    pct_loc = 100 if dest == 'LOCAL' else 0
    obs_cierre = (request.form.get('observacion_cierre') or '').strip() or None

    try:
        seleccionados = _obtener_items_seleccionados(dispatch, raw_ids)

        lineas = []
        total_calc = Decimal('0.00')
        costo_calc = Decimal('0.00')

        for it in seleccionados:
            p_raw = str(request.form.get(f'precio_item_{it.id}') or it.precio_unitario_ref or 0)
            p_clean = p_raw.replace('$', '').replace(',', '').replace('.', '').strip()
            precio_u = Decimal(p_clean) if p_clean.isdigit() else Decimal(str(it.precio_unitario_ref or 0))
            if precio_u < 0:
                precio_u = Decimal('0.00')

            imei_asig = (request.form.get(f'imei_item_{it.id}') or '').strip()
            if imei_asig and it.producto and not it.producto.imei:
                dup = Product.query.filter(
                    Product.id != it.producto.id,
                    or_(Product.imei == imei_asig, Product.imei2 == imei_asig),
                    Product.cantidad_stock > 0
                ).first()
                if dup:
                    raise ValueError(f"El IMEI '{imei_asig}' ya pertenece a otro equipo activo ({dup.nombre}).")
                it.producto.imei = imei_asig
                it.imei_snapshot = imei_asig

            cant = it.cantidad or 1
            total_calc += (precio_u * cant)

            if it.es_combo and it.combo:
                for comp in it.combo.items:
                    if comp.producto:
                        costo_calc += Decimal(str(comp.producto.precio_costo or 0)) * (comp.cantidad or 1) * cant
            elif it.producto:
                c_u = it.variante.precio_costo if (it.variante and it.variante.precio_costo is not None) else it.producto.precio_costo
                costo_calc += Decimal(str(c_u or 0)) * cant

            lineas.append((it, precio_u, cant))

        ahora = obtener_hora_bogota()
        c_nombre = (request.form.get('cliente_nombre') or dispatch.receptor_nombre).strip()
        c_doc = (request.form.get('cliente_documento') or dispatch.receptor_documento or '0').strip()
        c_tel = (request.form.get('cliente_telefono') or dispatch.receptor_telefono or 'Sin teléfono').strip()

        if modalidad == 'contado':
            metodo_pago = (request.form.get('metodo_pago') or 'efectivo').strip()
            venta = Sale(
                vendedor_id=current_user.id,
                monto_total=total_calc,
                metodo_pago=metodo_pago,
                sucursal=dispatch.branch_id,
                tipo_venta='celulares' if any(it.producto and it.producto.tipo_inventario == 'celulares' for it, _, _ in lineas) else 'general',
                fecha_venta=ahora,
            )
            db.session.add(venta)
            db.session.flush()

            for it, precio_u, cant in lineas:
                if it.es_combo and it.combo:
                    for ci, comp in enumerate(it.combo.items):
                        prod_c = it.combo._resolver_producto_para_sede(comp.producto, dispatch.branch_id) or comp.producto
                        c_det = (comp.cantidad or 1) * cant
                        p_det = (precio_u * cant / Decimal(str(c_det))).quantize(Decimal('0.01')) if (ci == 0 and precio_u > 0) else Decimal('0.00')
                        db.session.add(SaleDetail(
                            sale_id=venta.id,
                            product_id=prod_c.id if prod_c else None,
                            variant_id=comp.variant_id,
                            cantidad_vendida=c_det,
                            precio_venta_final=p_det
                        ))
                else:
                    db.session.add(SaleDetail(
                        sale_id=venta.id,
                        product_id=it.product_id,
                        variant_id=it.variant_id,
                        cantidad_vendida=cant,
                        precio_venta_final=precio_u
                    ))
                it.estado_item = 'FACTURADO'
                it.sale_id = venta.id
                it.observacion_cierre = obs_cierre
                it.fecha_cierre = ahora
                it.cerrado_por_id = current_user.id

            db.session.add(SalePayment(sale_id=venta.id, metodo_pago=metodo_pago, monto=total_calc))
            db.session.add(SaleClient(sale_id=venta.id, nombre=c_nombre, documento=c_doc, telefono=c_tel))
            db.session.flush()
            venta.aplicar_distribucion_socio(dest, pct_loc)
            msg = f"Facturados {len(lineas)} ítem(s) en Venta #{venta.id:05d} (${total_calc:,.0f})."
        else:
            cli = Cliente.query.filter_by(documento_o_nit=c_doc).first()
            if not cli:
                cli = Cliente(
                    nombre_o_razon_social=c_nombre,
                    documento_o_nit=c_doc,
                    telefono=c_tel,
                    creado_por_id=current_user.id
                )
                db.session.add(cli)
                db.session.flush()

            ult = FacturaBodega.query.order_by(FacturaBodega.id.desc()).first()
            sig = (ult.id + 1) if ult else 1
            num_fac = f"PD-{dispatch.id}-{sig:04d}"
            dest_norm, pct_loc_n, pct_san_n = normalizar_distribucion_socio(dest, pct_loc)

            abono_raw = str(request.form.get('abono_inicial') or '0').replace('$', '').replace(',', '').replace('.', '').strip()
            abono_ini = Decimal(abono_raw) if abono_raw.isdigit() else Decimal('0.00')
            if abono_ini >= total_calc and total_calc > 0:
                abono_ini = total_calc
                estado_f = 'Pagado'
            elif abono_ini > 0:
                estado_f = 'Parcial'
            else:
                estado_f = 'Pendiente'

            fac = FacturaBodega(
                cliente_id=cli.id,
                usuario_id=current_user.id,
                numero_factura=num_fac,
                monto_total=total_calc,
                modalidad='credito',
                estado=estado_f,
                observacion=obs_cierre or f"Desde Salida Pendiente #{dispatch.id}",
                sucursal=dispatch.branch_id,
                fecha_subida=ahora,
                destino_ganancia=dest_norm,
                porcentaje_local=pct_loc_n,
                porcentaje_santiago=pct_san_n,
                costo_total=costo_calc
            )
            db.session.add(fac)
            db.session.flush()

            for it, precio_u, cant in lineas:
                db.session.add(FacturaBodegaDetalle(
                    factura_id=fac.id,
                    producto_id=it.product_id,
                    variant_id=it.variant_id,
                    nombre_manual=it.nombre_snapshot if not it.product_id else None,
                    cantidad=cant,
                    precio_venta=precio_u
                ))
                it.estado_item = 'FACTURADO'
                it.factura_bodega_id = fac.id
                it.observacion_cierre = obs_cierre
                it.fecha_cierre = ahora
                it.cerrado_por_id = current_user.id

            if abono_ini > 0:
                ab = AbonoBodega(
                    cliente_id=cli.id,
                    factura_id=fac.id,
                    usuario_id=current_user.id,
                    monto=abono_ini,
                    metodo_pago=(request.form.get('metodo_pago') or 'efectivo').strip(),
                    observacion=f"Abono inicial {num_fac}",
                    fecha_abono=ahora
                )
                ab.aplicar_distribucion_socio(dest_norm, pct_loc_n)
                db.session.add(ab)
            msg = f"Facturados {len(lineas)} ítem(s) a crédito ({num_fac})."

        dispatch.recalcular_estado()
        _registrar_auditoria(dispatch.id, 'FACTURADO', dispatch.branch_id, msg)
        db.session.commit()
        flash(msg, 'success')
    except ValueError as val_err:
        db.session.rollback()
        flash(str(val_err), 'warning')
    except Exception as e:
        db.session.rollback()
        flash(f"Error al facturar ítems pendientes: {str(e)}", 'danger')

    return redirect(url_for('pendientes_bp.index'))


@pendientes_bp.route('/<int:id>/a-maneo', methods=['POST'])
@login_required
def pasar_a_maneo(id):
    if not _verificar_acceso():
        abort(403)

    dispatch = PendingDispatch.query.get_or_404(id)
    raw_ids = request.form.getlist('item_ids[]')
    local_vecino = (request.form.get('local_vecino') or dispatch.receptor_nombre).strip()
    dest = (request.form.get('destino_ganancia') or dispatch.destino_ganancia or 'LOCAL').strip().upper()
    if dest not in ('LOCAL', 'SANTIAGO'):
        dest = 'LOCAL'
    pct_loc = Decimal('100.00') if dest == 'LOCAL' else Decimal('0.00')
    pct_san = Decimal('0.00') if dest == 'LOCAL' else Decimal('100.00')
    obs_cierre = (request.form.get('observacion_cierre') or '').strip() or None

    try:
        seleccionados = _obtener_items_seleccionados(dispatch, raw_ids)
        ahora = obtener_hora_bogota()
        creados = 0
        for it in seleccionados:
            if it.es_combo or not it.product_id:
                raise ValueError(f"El ítem '{it.nombre_snapshot}' es un combo obsequio y no puede pasarse como Maneo independiente (deseléccionalo o factúralo/devuélvelo).")

            p_raw = str(request.form.get(f'precio_maneo_{it.id}') or '').replace('$', '').replace(',', '').replace('.', '').strip()
            p_val = float(p_raw) if p_raw.isdigit() else float(it.producto.obtener_precio_maneo(it.variante) or 0)

            maneo = Maneo(
                product_id=it.product_id,
                variant_id=it.variant_id,
                local_vecino=local_vecino,
                cantidad=it.cantidad,
                precio_maneo=p_val,
                estado='PENDIENTE',
                destino_ganancia=dest,
                porcentaje_local=pct_loc,
                porcentaje_santiago=pct_san,
                fecha_prestamo=ahora
            )
            db.session.add(maneo)
            db.session.flush()

            it.estado_item = 'MANEADO'
            it.maneo_id = maneo.id
            it.observacion_cierre = obs_cierre
            it.fecha_cierre = ahora
            it.cerrado_por_id = current_user.id
            creados += 1

        dispatch.recalcular_estado()
        _registrar_auditoria(
            dispatch.id,
            'PASADO_A_MANEO',
            dispatch.branch_id,
            f"{creados} ítem(s) pasados a Maneo con {local_vecino}."
        )
        db.session.commit()
        flash(f"{creados} ítem(s) pasaron a Maneos con '{local_vecino}' sin descontar stock doble.", 'success')
    except ValueError as val_err:
        db.session.rollback()
        flash(str(val_err), 'warning')
    except Exception as e:
        db.session.rollback()
        flash(f"Error al pasar a Maneo: {str(e)}", 'danger')

    return redirect(url_for('pendientes_bp.index'))


@pendientes_bp.route('/<int:id>/cruzar', methods=['POST'])
@login_required
def cruzar(id):
    if not _verificar_acceso():
        abort(403)

    dispatch = PendingDispatch.query.get_or_404(id)
    raw_ids = request.form.getlist('item_ids[]')
    negocio_cruce = (request.form.get('negocio_cruce') or '').strip()
    valor_raw = str(request.form.get('valor_cruce') or '0').replace('$', '').replace(',', '').replace('.', '').strip()
    valor_cruce = Decimal(valor_raw) if valor_raw.isdigit() else Decimal('0.00')
    obs_cierre = (request.form.get('observacion_cierre') or '').strip() or None

    if not negocio_cruce:
        flash('Debes indicar con qué negocio o concepto se cruzó/canjeó.', 'warning')
        return redirect(url_for('pendientes_bp.index'))

    try:
        seleccionados = _obtener_items_seleccionados(dispatch, raw_ids)
        ahora = obtener_hora_bogota()
        nombres = []
        for it in seleccionados:
            it.estado_item = 'CRUZADO'
            it.negocio_cruce = negocio_cruce
            it.valor_cruce = valor_cruce
            it.observacion_cierre = obs_cierre
            it.fecha_cierre = ahora
            it.cerrado_por_id = current_user.id
            nombres.append(f"{it.cantidad}x {it.nombre_snapshot}")

        dispatch.recalcular_estado()
        _registrar_auditoria(
            dispatch.id,
            'CRUZADO',
            dispatch.branch_id,
            f"Cruzado/Canjeado con '{negocio_cruce}' (Ref: ${valor_cruce:,.0f}): {', '.join(nombres)}"
        )
        db.session.commit()
        flash(f"{len(seleccionados)} ítem(s) marcados como CRUZADOS con '{negocio_cruce}'.", 'success')
    except ValueError as val_err:
        db.session.rollback()
        flash(str(val_err), 'warning')
    except Exception as e:
        db.session.rollback()
        flash(f"Error al registrar cruce: {str(e)}", 'danger')

    return redirect(url_for('pendientes_bp.index'))


@pendientes_bp.route('/<int:id>/devolver', methods=['POST'])
@login_required
def devolver(id):
    if not _verificar_acceso():
        abort(403)

    dispatch = PendingDispatch.query.get_or_404(id)
    raw_ids = request.form.getlist('item_ids[]')
    obs_cierre = (request.form.get('observacion_cierre') or '').strip() or 'Mercancía devuelta por receptor'

    try:
        seleccionados = _obtener_items_seleccionados(dispatch, raw_ids)
        ahora = obtener_hora_bogota()
        nombres = []
        for it in seleccionados:
            _reintegrar_item_stock(it, dispatch.branch_id, f"Devolución Salida Pendiente #{dispatch.id}")
            it.estado_item = 'DEVUELTO'
            it.observacion_cierre = obs_cierre
            it.fecha_cierre = ahora
            it.cerrado_por_id = current_user.id
            nombres.append(f"{it.cantidad}x {it.nombre_snapshot}")

        dispatch.recalcular_estado()
        _registrar_auditoria(
            dispatch.id,
            'DEVUELTO',
            dispatch.branch_id,
            f"Devuelto al inventario de {dispatch.branch_id}: {', '.join(nombres)}"
        )
        db.session.commit()
        flash(f"{len(seleccionados)} ítem(s) devueltos al inventario correctamente.", 'info')
    except ValueError as val_err:
        db.session.rollback()
        flash(str(val_err), 'warning')
    except Exception as e:
        db.session.rollback()
        flash(f"Error al devolver mercancía: {str(e)}", 'danger')

    return redirect(url_for('pendientes_bp.index'))
