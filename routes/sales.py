from flask import Blueprint, request, jsonify, flash, redirect, render_template, abort, url_for, send_file, current_app
from flask_login import login_required, current_user
from models import db, Product, ProductVariant, Sale, SaleDetail, SalePayment, SaleClient, Expense, Retoma, obtener_hora_bogota, PriceApproval, Asesor, Provider, Vale, Cliente, FacturaBodega, FacturaBodegaDetalle, AbonoBodega, StockAdjustment, registrar_perdida_si_aplica, ComboRegalo, ComboRegaloItem, ServicioSoporte, SoporteTecnico, DeviceExchange, SEDE_GLOBAL, obtener_sede_activa, obtener_sede_operativa, normalizar_distribucion_socio, resumir_ingresos_por_socio
from decorators import admin_required, permiso_required
from decimal import Decimal
from datetime import datetime, timedelta
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

sales_bp = Blueprint('sales_bp', __name__)


def _asignar_imei_si_falta(producto, item):
    imei_asig = (item.get('imei_asignado') or '').strip()
    imei2_asig = (item.get('imei2_asignado') or '').strip()
    if imei_asig and not producto.imei:
        dup = Product.query.filter(
            Product.id != producto.id,
            or_(Product.imei == imei_asig, Product.imei2 == imei_asig),
            Product.cantidad_stock > 0
        ).first()
        if dup:
            raise ValueError(f"El IMEI '{imei_asig}' ya está asignado a otro equipo activo ({dup.nombre}).")
        producto.imei = imei_asig
    if imei2_asig and not producto.imei2:
        producto.imei2 = imei2_asig


def _cambio_pendiente_producto(product_id):
    return DeviceExchange.query.filter(
        DeviceExchange.estado == 'PENDIENTE',
        or_(
            DeviceExchange.product_salida_id == product_id,
            DeviceExchange.product_entrada_id == product_id
        )
    ).first()

@sales_bp.route('/nueva', methods=['GET', 'POST'])
@login_required # Importante: Te bloqueará el acceso si no hay current_user logeado (Flask-Login)
@permiso_required('caja')
def procesar_venta():
    if request.method == 'GET':
        asesores = Asesor.query.filter_by(activo=True).order_by(Asesor.nombre).all()
        providers = Provider.query.order_by(Provider.nombre).all()
        clientes = Cliente.query.order_by(Cliente.nombre_o_razon_social.asc()).all()
        return render_template('sales/nueva.html', asesores=asesores, providers=providers, clientes=clientes)

    """
    Se espera que los datos vengan en el cuerpo de la petición (JSON)
    Ej: {'items': [{ 'product_id': 1, 'cantidad': 2, 'precio_final': 15.50}, ...], 'metodo_pago': 'transferencia'}
    """
    data = request.get_json() or {}
    items = data.get('items', [])
    pagos_data = data.get('pagos', [])  # Nuevo: array de pagos mixtos
    metodo_pago_legacy = data.get('metodo_pago', 'efectivo')  # Retrocompatibilidad
    asesor_id = data.get('asesor_id')
    provider_id = data.get('provider_id')

    cliente_data = data.get('cliente')
    c_nombre = (cliente_data.get('nombre') or '').strip() if isinstance(cliente_data, dict) else ''
    c_doc = (cliente_data.get('documento') or '').strip() if isinstance(cliente_data, dict) else ''
    c_tel = (cliente_data.get('telefono') or '').strip() if isinstance(cliente_data, dict) else ''
    if not (c_nombre and c_doc and c_tel):
        return jsonify({'error': 'Debes ingresar Nombre, Cédula/Documento y Teléfono del cliente para facturar.'}), 400
    
    if not items:
        return jsonify({'error': 'No se enviaron productos para la venta'}), 400

    # Si no se envían pagos en el nuevo formato, crear uno único con el método legacy
    if not pagos_data:
        pagos_data = [{'metodo_pago': metodo_pago_legacy, 'monto': None}]  # monto=None se llenará con el total

    try:
        # Determinar el método de pago principal (para la columna legacy de retrocompatibilidad)
        if len(pagos_data) == 1:
            metodo_pago_principal = pagos_data[0].get('metodo_pago', 'efectivo')
        else:
            metodo_pago_principal = 'mixto'

        # Manejar Fecha de Venta para registros de fechas anteriores
        fecha_venta_str = data.get('fecha_venta')
        fecha_venta_obj = obtener_hora_bogota()
        if fecha_venta_str:
            try:
                fecha_seleccionada = datetime.strptime(fecha_venta_str, '%Y-%m-%d').date()
                if fecha_seleccionada != fecha_venta_obj.date():
                    # Si no es hoy, combinamos la fecha seleccionada con la hora actual para conservar secuencialidad de hora de registro
                    fecha_venta_obj = datetime.combine(fecha_seleccionada, fecha_venta_obj.time())
            except ValueError:
                pass # Fallback silencioso a la hora actual si el formato falla

        sede_activa = obtener_sede_activa(current_user)
        sede_operativa = obtener_sede_operativa(current_user)

        # Validar tipo de venta (Celulares vs General) y sede si opera en un local específico
        tipo_venta_detectado = None
        sedes_items = set()
        for item in items:
            es_manual = item.get('es_manual', False)
            es_combo = bool(item.get('es_combo', False))
            es_servicio = bool(item.get('es_servicio', False))
            precio_venta_final = Decimal(str(item.get('precio_final', '0.00')))
            variant_id = item.get('variant_id')

            if es_manual or es_servicio:
                tipo_item = 'general'
            elif es_combo:
                combo_check = ComboRegalo.query.get(item.get('combo_id'))
                if not combo_check or not combo_check.activo:
                    return jsonify({'error': 'El combo seleccionado no existe o no está activo.'}), 400
                if current_user.rol != 'admin' and precio_venta_final < Decimal(str(combo_check.precio_venta or 0)):
                    return jsonify({'error': f"El precio del combo '{combo_check.nombre}' no puede ser menor a ${combo_check.precio_venta}."}), 400
                tipo_item = 'general'
            else:
                prod_id = item.get('product_id')
                producto_check = Product.query.get(prod_id)
                if not producto_check:
                    return jsonify({'error': f"El producto con ID {prod_id} no existe."}), 400
                if sede_activa != SEDE_GLOBAL and producto_check.sede != sede_activa:
                    return jsonify({'error': f"El producto '{producto_check.nombre}' pertenece a {producto_check.sede}. Solo puedes facturar productos de {sede_activa} (o cambia a modo GLOBAL)."}), 400
                cambio_pend = _cambio_pendiente_producto(producto_check.id)
                if cambio_pend:
                    return jsonify({'error': f"El equipo '{producto_check.nombre}' tiene un Cambio con Aliado pendiente (#{cambio_pend.id}) y no puede venderse hasta resolverse o cancelarse."}), 400
                if producto_check.sede:
                    sedes_items.add(producto_check.sede)
                
                # Validar precio mínimo y consultar aprobaciones remotas si es menor (vendedores no pueden vender bajo costo)
                es_obsequio_check = bool(item.get('es_obsequio', False))
                if current_user.rol != 'admin' and not es_obsequio_check:
                    costo_check = Decimal(str(producto_check.precio_costo or 0))
                    if costo_check > 0 and precio_venta_final < costo_check:
                        return jsonify({'error': f"Solo un administrador puede vender '{producto_check.nombre}' por debajo de su precio de costo."}), 400
                    if precio_venta_final < producto_check.precio_minimo:
                        aprobacion = PriceApproval.query.filter_by(
                            vendedor_id=current_user.id,
                            product_id=prod_id,
                            variant_id=variant_id,
                            estado='aprobado'
                        ).filter(PriceApproval.precio_aprobado <= precio_venta_final).first()
                        
                        if not aprobacion:
                            return jsonify({'error': f'El precio de {producto_check.nombre} (${precio_venta_final}) es inferior al mínimo permitido y no tiene aprobación remota válida.'}), 400
                        else:
                            # Marcar la aprobación como 'completada'
                            aprobacion.estado = 'completada'
                
                tipo_item = 'celulares' if producto_check.tipo_inventario == 'celulares' else 'general'
            
            if tipo_venta_detectado is None:
                tipo_venta_detectado = tipo_item
            elif tipo_item == 'celulares':
                tipo_venta_detectado = 'celulares'
        
        tipo_venta_detectado = tipo_venta_detectado or 'general'
        if sede_activa != SEDE_GLOBAL:
            sucursal_venta = sede_activa
        elif len(sedes_items) == 1:
            sucursal_venta = next(iter(sedes_items))
        else:
            sucursal_venta = sede_operativa

        nueva_venta = Sale(
            vendedor_id=current_user.id,
            asesor_id=asesor_id,
            provider_id=provider_id,
            monto_total=Decimal('0.00'),
            metodo_pago=metodo_pago_principal,
            fecha_venta=fecha_venta_obj,
            tipo_venta=tipo_venta_detectado,
            sucursal=sucursal_venta
        )
        db.session.add(nueva_venta)
        db.session.flush()

        monto_total = Decimal('0.00')

        for item in items:
            product_id = item.get('product_id')
            variant_id = item.get('variant_id') # Posible variante
            cantidad_vendida = int(item.get('cantidad', 0))
            precio_venta_final = Decimal(str(item.get('precio_final', '0.00')))
            es_manual = item.get('es_manual', False)
            es_combo = bool(item.get('es_combo', False))
            es_servicio = bool(item.get('es_servicio', False))
            es_obsequio = item.get('es_obsequio', False)

            if cantidad_vendida <= 0:
                raise ValueError("La cantidad vendida debe ser mayor a 0.")

            if es_combo:
                combo_obj = ComboRegalo.query.get(item.get('combo_id'))
                if not combo_obj or not combo_obj.items:
                    raise ValueError('El combo seleccionado no es válido o no tiene accesorios.')
                if current_user.rol != 'admin' and precio_venta_final < Decimal(str(combo_obj.precio_venta or 0)):
                    raise ValueError(f"El precio del combo '{combo_obj.nombre}' no puede ser menor al configurado.")

                suc_vend = None if sede_activa == SEDE_GLOBAL else sede_activa
                for ci, comp in enumerate(combo_obj.items):
                    prod_base = combo_obj._resolver_producto_para_sede(comp.producto, suc_vend)
                    if not prod_base:
                        raise ValueError(f"El accesorio '{comp.producto.nombre if comp.producto else 'N/A'}' del combo no está disponible en esta sede.")
                    producto = Product.query.with_for_update().get(prod_base.id)
                    cant_comp = comp.cantidad * cantidad_vendida
                    variante_comp = None
                    if comp.variant_id and comp.variante:
                        if producto.id != comp.product_id:
                            variante_comp = ProductVariant.query.with_for_update().filter_by(
                                product_id=producto.id,
                                nombre_variante=comp.variante.nombre_variante
                            ).first()
                        else:
                            variante_comp = ProductVariant.query.with_for_update().get(comp.variant_id)

                    if variante_comp:
                        if cant_comp > variante_comp.cantidad_stock:
                            raise ValueError(f"Stock insuficiente en '{producto.nombre} - {variante_comp.nombre_variante}' para el combo '{combo_obj.nombre}'.")
                        s_ant = variante_comp.cantidad_stock
                        variante_comp.cantidad_stock -= cant_comp
                        producto.cantidad_stock -= cant_comp
                        s_new = variante_comp.cantidad_stock
                    else:
                        if cant_comp > producto.cantidad_stock:
                            raise ValueError(f"Stock insuficiente en '{producto.nombre}' para el combo '{combo_obj.nombre}'.")
                        s_ant = producto.cantidad_stock
                        producto.cantidad_stock -= cant_comp
                        s_new = producto.cantidad_stock

                    db.session.add(StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Combo Regalo '{combo_obj.nombre}' #{nueva_venta.id}",
                        stock_anterior=s_ant,
                        stock_nuevo=s_new
                    ))
                    precio_det_u = (precio_venta_final * cantidad_vendida / Decimal(str(cant_comp))).quantize(Decimal('0.01')) if (ci == 0 and precio_venta_final > 0) else Decimal('0.00')
                    db.session.add(SaleDetail(
                        sale_id=nueva_venta.id,
                        product_id=producto.id,
                        variant_id=variante_comp.id if variante_comp else None,
                        cantidad_vendida=cant_comp,
                        precio_venta_final=precio_det_u
                    ))
                monto_total += (precio_venta_final * cantidad_vendida)

            elif es_servicio:
                serv_obj = ServicioSoporte.query.get(item.get('servicio_id')) if item.get('servicio_id') else None
                nombre_serv = (item.get('nombre_manual') or (serv_obj.nombre if serv_obj else 'Servicio Técnico')).strip()
                costo_serv = Decimal(str(item.get('precio_costo') if item.get('precio_costo') is not None else (serv_obj.costo if serv_obj else '0.00')))
                detalle = SaleDetail(
                    sale_id=nueva_venta.id,
                    product_id=None,
                    variant_id=None,
                    cantidad_vendida=cantidad_vendida,
                    precio_venta_final=precio_venta_final,
                    nombre_manual=nombre_serv,
                    precio_costo_manual=costo_serv
                )
                db.session.add(detalle)
                monto_total += (precio_venta_final * cantidad_vendida)

            elif es_manual:
                # Producto manual (prestado de otro local) — no descuenta stock
                nombre_manual = item.get('nombre_manual', 'Producto Externo')
                precio_costo_manual = Decimal(str(item.get('precio_costo', '0.00')))

                detalle = SaleDetail(
                    sale_id=nueva_venta.id,
                    product_id=None,
                    variant_id=None,
                    cantidad_vendida=cantidad_vendida,
                    precio_venta_final=precio_venta_final,
                    nombre_manual=nombre_manual,
                    precio_costo_manual=precio_costo_manual
                )
                db.session.add(detalle)
                monto_total += (precio_venta_final * cantidad_vendida)

                # Crear el gasto automático para descontar el ingreso prestado del balance final
                if precio_costo_manual > 0:
                    gasto_externo = Expense(
                        usuario_id=current_user.id,
                        tipo_gasto='Gasto Diario',
                        categoria='Pago Prod. Externo',
                        descripcion=f"Pago por producto manual prestado: {nombre_manual}",
                        monto=(precio_costo_manual * cantidad_vendida),
                        fecha_gasto=fecha_venta_obj,
                        sucursal=sucursal_venta
                    )
                    db.session.add(gasto_externo)
            else:
                # Producto del inventario propio
                producto = Product.query.with_for_update().get(product_id)
                
                if not producto:
                    raise ValueError(f"El producto con ID {product_id} no existe.")

                _asignar_imei_si_falta(producto, item)

                variante = None
                if variant_id:
                    variante = ProductVariant.query.with_for_update().get(variant_id)
                    if not variante:
                        raise ValueError(f"La variante con ID {variant_id} no existe.")
                    if cantidad_vendida > variante.cantidad_stock:
                        raise ValueError(f"Stock insuficiente para la variante '{variante.nombre_variante}' de '{producto.nombre}'. Solicitado: {cantidad_vendida}, Disponible: {variante.cantidad_stock}.")
                    
                    stock_anterior = variante.cantidad_stock
                    variante.cantidad_stock -= cantidad_vendida
                    producto.cantidad_stock -= cantidad_vendida # Sincronizar producto base
                    precio_limite_autorizado = Decimal('0.00') if current_user.rol == 'admin' else variante.precio_minimo
                    costo_ref = Decimal(str((variante.precio_costo if variante.precio_costo is not None else producto.precio_costo) or 0))
                    
                    ajuste = StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Venta Tienda (Subcat: {variante.nombre_variante})",
                        stock_anterior=stock_anterior,
                        stock_nuevo=variante.cantidad_stock
                    )
                    db.session.add(ajuste)
                else:
                    if cantidad_vendida > producto.cantidad_stock:
                        raise ValueError(f"Stock insuficiente para el producto '{producto.nombre}'. Solicitado: {cantidad_vendida}, Disponible: {producto.cantidad_stock}.")
                    
                    stock_anterior = producto.cantidad_stock
                    producto.cantidad_stock -= cantidad_vendida
                    precio_limite_autorizado = Decimal('0.00') if current_user.rol == 'admin' else producto.precio_minimo
                    costo_ref = Decimal(str(producto.precio_costo or 0))
                    
                    ajuste = StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento="Venta Tienda",
                        stock_anterior=stock_anterior,
                        stock_nuevo=producto.cantidad_stock
                    )
                    db.session.add(ajuste)

                if current_user.rol != 'admin' and not es_obsequio:
                    if costo_ref > 0 and precio_venta_final < costo_ref:
                        raise ValueError(f"Solo un administrador puede vender '{producto.nombre}' por debajo del precio de costo (${costo_ref}).")
                    if precio_venta_final < precio_limite_autorizado:
                        raise ValueError(f"No autorizado: El precio ({precio_venta_final}) del producto '{producto.nombre}' está por debajo del límite permitido ({precio_limite_autorizado}).")

                # Si es administrador y vende por debajo del costo, registrar en Módulo de Pérdidas
                if current_user.rol == 'admin':
                    registrar_perdida_si_aplica(
                        producto=producto,
                        variante=variante,
                        cantidad=cantidad_vendida,
                        precio_venta_final=precio_venta_final,
                        usuario=current_user,
                        sale_id=nueva_venta.id,
                        fecha_registro=fecha_venta_obj,
                        motivo=item.get('motivo_perdida') or data.get('motivo_perdida'),
                        es_obsequio=es_obsequio
                    )

                detalle = SaleDetail(
                    sale_id=nueva_venta.id,
                    product_id=producto.id,
                    variant_id=variant_id,
                    cantidad_vendida=cantidad_vendida,
                    precio_venta_final=precio_venta_final
                )
                db.session.add(detalle)
                db.session.flush() # Importante para tener el id de la venta si se quisiera, pero ya lo tenemos en nueva_venta.id
                
                # Facturación automática al proveedor para productos asociados a un proveedor
                if producto.proveedor and producto.tipo_inventario in ['celulares', 'tecnologia', 'externos']:
                    provider_obj = Provider.query.filter(Provider.nombre.ilike(producto.proveedor.strip())).first()
                    if provider_obj and producto.precio_costo and producto.precio_costo > 0:
                        from models import ProviderInvoice
                        ref_factura = producto.modelo_celular if producto.modelo_celular else producto.nombre
                        if producto.imei:
                            ref_factura = f"{ref_factura} (IMEI: {producto.imei})"
                        # Crear la factura de deuda al proveedor
                        factura_prov = ProviderInvoice(
                            provider_id=provider_obj.id,
                            sale_id=nueva_venta.id,
                            monto_total=(producto.precio_costo * cantidad_vendida),
                            numero_factura=ref_factura,
                            descripcion=f"Venta #{nueva_venta.id}"
                        )
                        db.session.add(factura_prov)
                
                # Para añadir el ID de la venta al tipo de movimiento ahora que la venta tiene ID asignado:
                ajuste.tipo_movimiento = f"{ajuste.tipo_movimiento} #{nueva_venta.id}"
                
                monto_total += (precio_venta_final * cantidad_vendida)

        # Manejar información de Retoma (soporta 1 o múltiples retomas)
        retoma_data_input = data.get('retoma_data')
        retomas_list = []
        if retoma_data_input:
            if isinstance(retoma_data_input, list):
                retomas_list = retoma_data_input
            elif isinstance(retoma_data_input, dict):
                retomas_list = [retoma_data_input]

        monto_retomas_total = Decimal('0.00')
        for r_item in retomas_list:
            v_retoma = Decimal(str(r_item.get('valor_retoma', 0)))
            if v_retoma <= 0:
                raise ValueError("El monto acreditado por cada retoma debe ser mayor a 0.")
            monto_retomas_total += v_retoma

        monto_total = max(Decimal('0.00'), monto_total - monto_retomas_total)

        # Recargo interno por pago con Cash24/7 (+$80,000 COP en caja, oculto en factura)
        recargo_cash24_7 = Decimal('0.00')
        usa_cash24_7 = any(p.get('metodo_pago') == 'cash24_7' for p in pagos_data)
        if usa_cash24_7 and monto_total > 0:
            recargo_cash24_7 = Decimal('80000.00')
            monto_total += recargo_cash24_7

        nueva_venta.monto_total = monto_total
        nueva_venta.recargo_cash24_7 = recargo_cash24_7
        db.session.flush()
        nueva_venta.aplicar_distribucion_socio(
            data.get('destino_ganancia', 'LOCAL'),
            data.get('porcentaje_local', 100)
        )

        # Registrar los pagos mixtos en la tabla sale_payments
        total_pagos = Decimal('0.00')
        for pago_info in pagos_data:
            metodo = pago_info.get('metodo_pago', 'efectivo')
            monto_pago = pago_info.get('monto')
            
            if monto_pago is None:
                # Si solo hay un pago sin monto explícito, asignar el total completo
                monto_pago = monto_total
            else:
                monto_pago = Decimal(str(monto_pago))
            
            if monto_pago <= 0:
                if monto_total == 0:
                    continue # Salto el pago si el total a pagar es 0 (ej. cubierto 100% por retoma)
                raise ValueError(f"El monto del pago por '{metodo}' debe ser mayor a 0.")
            
            pago = SalePayment(
                sale_id=nueva_venta.id,
                metodo_pago=metodo,
                monto=monto_pago
            )
            db.session.add(pago)
            total_pagos += monto_pago

        # Si el total a pagar es 0 (cubierto 100% por retoma o combo obsequio) y no hay pagos guardados:
        if monto_total == 0 and not nueva_venta.pagos:
            pago_cero = SalePayment(
                sale_id=nueva_venta.id,
                metodo_pago='retoma' if monto_retomas_total > 0 else 'obsequio',
                monto=Decimal('0.00')
            )
            db.session.add(pago_cero)

        # Validar que la suma de pagos cubra el total de la venta
        if total_pagos != monto_total:
            raise ValueError(f"La suma de los pagos (${total_pagos}) no coincide con el total de la venta (${monto_total}). Diferencia: ${monto_total - total_pagos}.")

        # Crear los registros de Retoma si aplican (con validaciones de IMEI único)
        imeis_procesados = set()
        for r_item in retomas_list:
            modelo_val = r_item.get('modelo', '').strip()
            imei1_val = r_item.get('imei1', '').strip()
            v_retoma = Decimal(str(r_item.get('valor_retoma', 0)))

            if not modelo_val or not imei1_val:
                raise ValueError("El modelo y el IMEI 1 son obligatorios para cada retoma.")

            if imei1_val in imeis_procesados:
                raise ValueError(f"El IMEI '{imei1_val}' está repetido en la lista de retomas de esta factura.")
            imeis_procesados.add(imei1_val)

            # 1. Verificar si hay una retoma PENDIENTE por evaluar con el mismo IMEI
            retoma_pendiente = Retoma.query.filter_by(imei1=imei1_val, estado='en_evaluacion').first()
            if retoma_pendiente:
                raise ValueError(f"El IMEI 1 '{imei1_val}' ya se encuentra registrado en la retoma #{retoma_pendiente.id} (pendiente en cuarentena).")

            # 2. Verificar si el IMEI pertenece a un celular actualmente disponible en stock
            producto_activo = Product.query.filter(
                ((Product.imei == imei1_val) | (Product.imei2 == imei1_val)),
                Product.cantidad_stock > 0
            ).first()
            if producto_activo:
                raise ValueError(f"El IMEI '{imei1_val}' pertenece a un equipo disponible en el inventario activo ({producto_activo.nombre}).")

            retoma_registro = Retoma(
                sale_id=nueva_venta.id,
                modelo=modelo_val,
                marca=r_item.get('marca', '').strip(),
                proveedor='Cliente',
                valor_retoma=v_retoma,
                imei1=imei1_val,
                imei2=r_item.get('imei2', '').strip(),
                color=r_item.get('color', '').strip(),
                bateria=r_item.get('bateria', '').strip(),
                memoria=r_item.get('memoria', '').strip(),
                observaciones=r_item.get('observaciones', '').strip(),
                vendedor_id=current_user.id
            )
            db.session.add(retoma_registro)

        c_email = (cliente_data.get('email') or '').strip() or None
        c_dir = (cliente_data.get('direccion') or '').strip() or None
        cliente = SaleClient(
            sale_id=nueva_venta.id,
            nombre=c_nombre,
            documento=c_doc,
            telefono=c_tel,
            email=c_email,
            direccion=c_dir
        )
        db.session.add(cliente)

        # Guardar / actualizar automáticamente en el Directorio de Clientes
        cliente_dir = Cliente.query.filter_by(documento_o_nit=c_doc).first()
        if not cliente_dir:
            cliente_dir = Cliente(
                nombre_o_razon_social=c_nombre,
                documento_o_nit=c_doc,
                telefono=c_tel,
                email=c_email,
                direccion=c_dir,
                creado_por_id=current_user.id
            )
            db.session.add(cliente_dir)
            db.session.flush()
        else:
            if c_nombre and not cliente_dir.nombre_o_razon_social:
                cliente_dir.nombre_o_razon_social = c_nombre
            if c_tel and (not cliente_dir.telefono or cliente_dir.telefono == 'Sin teléfono'):
                cliente_dir.telefono = c_tel
            if c_email and not cliente_dir.email:
                cliente_dir.email = c_email
            if c_dir and not cliente_dir.direccion:
                cliente_dir.direccion = c_dir

        db.session.commit()
        
        return jsonify({
            'success': True, 
            'message': 'Venta registrada e inventario descontado con éxito.',
            'sale_id': nueva_venta.id,
            'total': str(monto_total),
            'cliente_guardado': {
                'id': cliente_dir.id,
                'nombre': cliente_dir.nombre_o_razon_social,
                'documento': cliente_dir.documento_o_nit,
                'telefono': cliente_dir.telefono,
                'email': cliente_dir.email or '',
                'direccion': cliente_dir.direccion or ''
            }
        }), 201

    except ValueError as val_err:
        db.session.rollback()
        return jsonify({'error': str(val_err)}), 400
        
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error procesando venta: {str(e)}", exc_info=True)
        return jsonify({'error': f'Error en el servidor al procesar la venta: {str(e)}'}), 500

# Endpoint API asíncrono para el escáner del Punto de Venta
@sales_bp.route('/api/producto/<path:sku>', methods=['GET'])
@login_required
def api_buscar_producto(sku):
    producto = Product.query.filter(
        Product.tipo_inventario.in_(['tienda', 'celulares', 'tecnologia', 'externos']),
        or_(
            Product.sku == sku,
            Product.imei == sku,
            Product.imei2 == sku
        )
    ).first()
    auto_select_variant = None
    
    if not producto:
        # Búsqueda por IMEI en variantes de celulares
        variante = ProductVariant.query.join(Product).filter(
            Product.tipo_inventario == 'celulares',
            ProductVariant.nombre_variante.like(f"%{sku}%")
        ).first()
        
        if variante:
            producto = variante.producto
            auto_select_variant = variante.id
        else:
            return jsonify({'error': 'Código SKU o IMEI no encontrado en el sistema'}), 404

    sede_activa = obtener_sede_activa(current_user)
    if sede_activa != SEDE_GLOBAL and producto.sede != sede_activa:
        return jsonify({'error': f'El producto "{producto.nombre}" pertenece a {producto.sede}. Estás operando en {sede_activa} (cambia a modo GLOBAL o realiza un traslado).'}), 400
    cambio_pend = _cambio_pendiente_producto(producto.id)
    if cambio_pend:
        return jsonify({'error': f'El equipo "{producto.nombre}" tiene un Cambio con Aliado pendiente (#{cambio_pend.id}) y no puede venderse hasta resolverse o cancelarse.'}), 400
        
    return jsonify({
        'id': producto.id,
        'nombre': producto.nombre,
        'sku': producto.sku,
        'tipo_inventario': producto.tipo_inventario,
        'cantidad_stock': producto.total_stock,
        'precio_minimo': float(producto.precio_minimo),
        'precio_maneo': float(producto.obtener_precio_maneo()),
        'precio_limite': 0.0 if current_user.rol == 'admin' else float(producto.precio_minimo),
        'precio_sugerido': float(producto.precio_sugerido),
        'imei': producto.imei,
        'imei2': producto.imei2,
        'variantes': [{"id": v.id, "nombre": v.nombre_variante, "stock": v.cantidad_stock, "precio_minimo": float(v.precio_minimo or producto.precio_minimo), "precio_maneo": float(producto.obtener_precio_maneo(v)), "precio_limite": 0.0 if current_user.rol == 'admin' else float(v.precio_minimo or producto.precio_minimo), "precio_sugerido": float(v.precio_sugerido or producto.precio_sugerido)} for v in producto.variantes],
        'auto_select_variant': auto_select_variant
    })

# Ruta para la Impresión del formato Térmico (Ticket)
def _generar_token_recibo(sale_id):
    from itsdangerous import URLSafeSerializer
    s = URLSafeSerializer(current_app.config['SECRET_KEY'], salt='recibo-publico-ssc')
    return s.dumps({'sale_id': int(sale_id)})


@sales_bp.route('/recibo/<int:sale_id>', methods=['GET'])
@login_required # Proteger confidencialidad del cajero
def imprimir_ticket(sale_id):
    # Regla: Retorna 404 si alguien ingresa un ID falso
    venta = Sale.query.get_or_404(sale_id)
    token = _generar_token_recibo(venta.id)
    public_url = url_for('sales_bp.recibo_publico', token=token, _external=True)
    return render_template('sales/ticket.html', venta=venta, public_url=public_url, es_vista_publica=False)


@sales_bp.route('/recibo/publico/<token>', methods=['GET'])
def recibo_publico(token):
    from itsdangerous import URLSafeSerializer, BadSignature
    s = URLSafeSerializer(current_app.config['SECRET_KEY'], salt='recibo-publico-ssc')
    try:
        data = s.loads(token)
        sale_id = int(data['sale_id'])
    except (BadSignature, KeyError, TypeError, ValueError):
        abort(404)
    venta = Sale.query.get_or_404(sale_id)
    return render_template('sales/ticket.html', venta=venta, public_url=request.url, es_vista_publica=True)

# Endpoint Historial de Ventas (Administradores)
@sales_bp.route('/historial', methods=['GET'])
@login_required
@permiso_required('reportes_ventas')
def historial():
    # Calcular el valor exacto de 'HOY' en Bogotá
    page = request.args.get('page', 1, type=int)
    hoy_bogota = obtener_hora_bogota().strftime('%Y-%m-%d')
    
    # Si existen los args, los usa, de lo contrario colapsa a HOY por defecto
    fecha_inicio = request.args.get('fecha_inicio', hoy_bogota)
    fecha_fin = request.args.get('fecha_fin', hoy_bogota)
    socio_filtro = (request.args.get('socio') or 'TODOS').strip().upper()
    if socio_filtro not in ('TODOS', 'LOCAL', 'SANTIAGO'):
        socio_filtro = 'TODOS'
    
    # Optimización: eager loading (evita N+1 con joinedload)
    query = Sale.query.options(
        joinedload(Sale.vendedor),
        joinedload(Sale.asesor),
        joinedload(Sale.pagos),
        joinedload(Sale.detalles).joinedload(SaleDetail.producto),
        joinedload(Sale.detalles).joinedload(SaleDetail.variante),
    )
    sede_activa = obtener_sede_activa(current_user)
    if sede_activa != SEDE_GLOBAL:
        query = query.filter(Sale.sucursal == sede_activa)
    
    # Motor de búsqueda por Rango Restricto
    if fecha_inicio:
        inicio_dt = datetime.strptime(fecha_inicio, '%Y-%m-%d')
        query = query.filter(Sale.fecha_venta >= inicio_dt)
        
    if fecha_fin:
        fin_dt = datetime.strptime(fecha_fin, '%Y-%m-%d')
        # Sumar 1 día matemáticamente para incluir los registros hasta las 23:59:59 del último día
        query = query.filter(Sale.fecha_venta < fin_dt + timedelta(days=1))
        
    # Todas las ventas para cálculo de totales
    todas_las_ventas = query.order_by(Sale.fecha_venta.desc()).all()

    # Filtro opcional de tabla por socio
    query_tabla = query
    if socio_filtro == 'LOCAL':
        query_tabla = query_tabla.filter(Sale.destino_ganancia.in_(['LOCAL', 'DIVIDIDA']))
    elif socio_filtro == 'SANTIAGO':
        query_tabla = query_tabla.filter(Sale.destino_ganancia.in_(['SANTIAGO', 'DIVIDIDA']))

    # Paginación a 30 registros por página
    paginacion = query_tabla.order_by(Sale.fecha_venta.desc()).paginate(page=page, per_page=30, error_out=False)
    ventas = paginacion.items
    
    # Auditar y cruzar sumatorios de métricas de pago
    # Sistema híbrido: usa SalePayment si existe, caso contrario cae al metodo_pago legacy
    total_efectivo = Decimal('0')
    total_qr = Decimal('0')
    total_datafono = Decimal('0')
    total_cash24_7 = Decimal('0')
    total_otros = Decimal('0')  # Para retomas o métodos históricos anteriores
    total_otros_ingresos = Decimal('0')  # Métodos reales adicionales distintos de retoma/obsequio/credito
    total_retomas = Decimal('0')
    total_mixto = 0  # Contador de ventas con pago mixto

    for v in todas_las_ventas:
        if v.pagos:  # Pagos nuevos con tabla sale_payments
            for pago in v.pagos:
                mp = (pago.metodo_pago or '').lower()
                if mp == 'efectivo':
                    total_efectivo += pago.monto
                elif mp == 'qr':
                    total_qr += pago.monto
                elif mp == 'datafono':
                    total_datafono += pago.monto
                elif mp == 'cash24_7':
                    total_cash24_7 += pago.monto
                else:
                    total_otros += pago.monto
                    if mp not in ('retoma', 'obsequio', 'credito'):
                        total_otros_ingresos += pago.monto
            if len(v.pagos) > 1:
                total_mixto += 1
        else:  # Retrocompatibilidad con ventas antiguas sin SalePayment
            mp = (v.metodo_pago or '').lower()
            if mp == 'efectivo':
                total_efectivo += v.monto_total
            elif mp == 'qr':
                total_qr += v.monto_total
            elif mp == 'datafono':
                total_datafono += v.monto_total
            elif mp == 'cash24_7':
                total_cash24_7 += v.monto_total
            else:
                total_otros += v.monto_total
                if mp not in ('retoma', 'obsequio', 'credito'):
                    total_otros_ingresos += v.monto_total

    # Facturas a crédito asignadas a clientes en el rango de fechas
    q_cred = FacturaBodega.query.options(
        joinedload(FacturaBodega.cliente),
        joinedload(FacturaBodega.usuario),
        joinedload(FacturaBodega.abonos),
        joinedload(FacturaBodega.detalles)
    ).filter(FacturaBodega.modalidad == 'credito')
    if fecha_inicio:
        q_cred = q_cred.filter(FacturaBodega.fecha_subida >= inicio_dt)
    if fecha_fin:
        q_cred = q_cred.filter(FacturaBodega.fecha_subida < fin_dt + timedelta(days=1))
    facturas_credito = q_cred.order_by(FacturaBodega.fecha_subida.desc()).all()
    total_credito = sum((Decimal(str(f.monto_total or 0)) for f in facturas_credito), Decimal('0'))
    saldo_pendiente_credito = sum((Decimal(str(f.saldo_pendiente or 0)) for f in facturas_credito if f.estado != 'Pagado'), Decimal('0'))

    # Abonos reales recibidos en el rango de fechas (suben el Total Ingresado; los créditos sin pagar no suman)
    q_abonos = AbonoBodega.query.options(
        joinedload(AbonoBodega.cliente),
        joinedload(AbonoBodega.factura),
        joinedload(AbonoBodega.usuario)
    )
    if fecha_inicio:
        q_abonos = q_abonos.filter(AbonoBodega.fecha_abono >= inicio_dt)
    if fecha_fin:
        q_abonos = q_abonos.filter(AbonoBodega.fecha_abono < fin_dt + timedelta(days=1))
    abonos_periodo = q_abonos.order_by(AbonoBodega.fecha_abono.desc()).all()
    total_abonos = sum((Decimal(str(a.monto or 0)) for a in abonos_periodo), Decimal('0'))

    total_ventas_ingresadas = total_efectivo + total_qr + total_datafono + total_cash24_7 + total_otros_ingresos
    total_ingresado = total_ventas_ingresadas + total_abonos

    q_gastos = Expense.query
    if sede_activa != SEDE_GLOBAL:
        q_gastos = q_gastos.filter(Expense.sucursal == sede_activa)
    if fecha_inicio:
        q_gastos = q_gastos.filter(Expense.fecha_gasto >= inicio_dt)
    if fecha_fin:
        q_gastos = q_gastos.filter(Expense.fecha_gasto < fin_dt + timedelta(days=1))
    gastos_periodo = q_gastos.all()

    resumen_socio = resumir_ingresos_por_socio(
        todas_las_ventas,
        abonos=abonos_periodo,
        gastos=gastos_periodo,
        facturas_credito=facturas_credito
    )

    # Envío al Engine de HTML
    return render_template('sales/historial.html', 
                           ventas=ventas, 
                           paginacion=paginacion,
                           total_efectivo=total_efectivo,
                           total_qr=total_qr,
                           total_datafono=total_datafono,
                           total_cash24_7=total_cash24_7,
                           total_credito=total_credito,
                           saldo_pendiente_credito=saldo_pendiente_credito,
                           facturas_credito=facturas_credito,
                           abonos_periodo=abonos_periodo,
                           total_abonos=total_abonos,
                           total_ventas_ingresadas=total_ventas_ingresadas,
                           total_ingresado=total_ingresado,
                           total_otros=total_otros,
                           total_mixto=total_mixto,
                           fecha_inicio=fecha_inicio,
                           fecha_fin=fecha_fin,
                           socio_filtro=socio_filtro,
                           resumen_socio=resumen_socio)


@sales_bp.route('/exportar-excel', methods=['GET'])
@login_required
@admin_required
def exportar_excel():
    import io
    import pandas as pd
    from decimal import Decimal
    from datetime import datetime, timedelta

    hoy_bogota = obtener_hora_bogota().strftime('%Y-%m-%d')
    fecha_inicio = request.args.get('fecha_inicio', hoy_bogota)
    fecha_fin = request.args.get('fecha_fin', hoy_bogota)

    query = Sale.query.options(
        joinedload(Sale.vendedor),
        joinedload(Sale.asesor),
        joinedload(Sale.detalles).joinedload(SaleDetail.producto),
        joinedload(Sale.detalles).joinedload(SaleDetail.variante),
        joinedload(Sale.pagos),
        joinedload(Sale.retomas_asociadas)
    )

    if fecha_inicio:
        inicio_dt = datetime.strptime(fecha_inicio, '%Y-%m-%d')
        query = query.filter(Sale.fecha_venta >= inicio_dt)

    if fecha_fin:
        fin_dt = datetime.strptime(fecha_fin, '%Y-%m-%d')
        query = query.filter(Sale.fecha_venta < fin_dt + timedelta(days=1))

    ventas = query.order_by(Sale.fecha_venta.asc()).all()

    filas = []
    for v in ventas:
        ticket_str = f"#{v.id:05d}"
        fecha_str = v.fecha_venta.strftime('%Y-%m-%d %H:%M') if v.fecha_venta else ''
        vendedor_str = v.vendedor.nombre if v.vendedor else 'N/A'
        asesor_str = v.asesor.nombre if v.asesor else 'N/A'
        sucursal_str = v.sucursal or 'LOCAL 136'
        metodo_pago_str = v.metodo_pago_display
        retomas_valor_total = sum(Decimal(str(r.valor_retoma or 0)) for r in v.retomas_asociadas)
        retomas_info_str = ", ".join(f"{r.modelo} (IMEI: {r.imei1})" for r in v.retomas_asociadas) if v.retomas_asociadas else ""
        
        # Detalle de vía de pago clarificado si incluye retoma
        if retomas_valor_total > 0 and 'retoma' not in metodo_pago_str.lower():
            if float(v.monto_total or 0) > 0:
                metodo_pago_str = f"{metodo_pago_str} + Retoma"
            else:
                metodo_pago_str = "Retoma (100%)"

        if not v.detalles:
            filas.append({
                'Ticket': ticket_str,
                'Fecha': fecha_str,
                'Vendedor': vendedor_str,
                'Asesor': asesor_str,
                'Sucursal': sucursal_str,
                'Producto / Artículo': 'Venta sin detalle específico',
                'Cant.': 1,
                'Costo Unitario ($)': 0.0,
                'Costo Total ($)': 0.0,
                'Precio Venta Unitario ($)': float(v.monto_total or 0),
                'Precio Venta Total ($)': float(v.monto_total or 0),
                'Utilidad Bruta ($)': float(v.monto_total or 0),
                'Margen (%)': 100.0,
                'Vía de Pago': metodo_pago_str,
                'Valor Retoma ($)': float(retomas_valor_total),
                'Equipo(s) Recibido en Retoma': retomas_info_str
            })
            continue

        for idx, d in enumerate(v.detalles):
            cant = d.cantidad_vendida or 1
            precio_venta_u = Decimal(str(d.precio_venta_final or 0))
            precio_venta_tot = precio_venta_u * cant

            # Determinar nombre del producto y costo
            if d.nombre_manual:
                prod_nombre = f"{d.nombre_manual} (Externo/Manual)"
                costo_u = Decimal(str(d.precio_costo_manual or 0))
            elif d.variant_id:
                vari = d.variante
                prod = d.producto or (vari.producto if vari else None)
                p_nombre = prod.nombre if prod else 'Producto'
                v_nombre = vari.nombre_variante if vari else ''
                prod_nombre = f"{p_nombre} [{v_nombre}]"
                costo_u = Decimal(str((vari.precio_costo if (vari and vari.precio_costo is not None) else (prod.precio_costo if prod else 0)) or 0))
            elif d.product_id:
                prod = d.producto
                if prod:
                    if prod.imei:
                        prod_nombre = f"{prod.nombre} (IMEI: {prod.imei})"
                    else:
                        prod_nombre = prod.nombre
                    costo_u = Decimal(str(prod.precio_costo or 0))
                else:
                    prod_nombre = f"Producto ID {d.product_id}"
                    costo_u = Decimal('0.00')
            else:
                prod_nombre = 'Artículo sin identificar'
                costo_u = Decimal('0.00')

            costo_tot = costo_u * cant
            utilidad_bruta = precio_venta_tot - costo_tot
            margen_pct = round(float((utilidad_bruta / precio_venta_tot * 100)), 1) if precio_venta_tot > 0 else 0.0

            # Si el ticket tiene varios productos, asignar el valor de la retoma solo a la primera fila
            # para evitar que una suma general de la columna en Excel duplique el valor de las retomas
            val_retoma_fila = float(retomas_valor_total) if idx == 0 else 0.0
            detalle_retoma_fila = retomas_info_str if idx == 0 else (f"(Retoma incluida en {ticket_str})" if retomas_info_str else "")

            filas.append({
                'Ticket': ticket_str,
                'Fecha': fecha_str,
                'Vendedor': vendedor_str,
                'Asesor': asesor_str,
                'Sucursal': sucursal_str,
                'Producto / Artículo': prod_nombre,
                'Cant.': cant,
                'Costo Unitario ($)': float(costo_u),
                'Costo Total ($)': float(costo_tot),
                'Precio Venta Unitario ($)': float(precio_venta_u),
                'Precio Venta Total ($)': float(precio_venta_tot),
                'Utilidad Bruta ($)': float(utilidad_bruta),
                'Margen (%)': margen_pct,
                'Vía de Pago': metodo_pago_str,
                'Valor Retoma ($)': val_retoma_fila,
                'Equipo(s) Recibido en Retoma': detalle_retoma_fila
            })

    df = pd.DataFrame(filas)
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Reporte_Ventas_Costos')
        ws = writer.sheets['Reporte_Ventas_Costos']
        # Ajustar ancho de columnas
        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col)
            col_letter = col[0].column_letter
            ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

    output.seek(0)
    filename = f"Reporte_Ventas_Costos_{fecha_inicio}_al_{fecha_fin}.xlsx"
    return send_file(
        output,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=filename
    )


# Endpoint Visor de Ventas del Día para Cajeros (Solo lectura, se resetea cada día)
@sales_bp.route('/ventas_hoy', methods=['GET'])
@login_required
@permiso_required('caja')
def ventas_hoy():
    # Obtener la fecha de hoy
    hoy_bogota = obtener_hora_bogota().date()
    # Para la consulta requerimos abarcar desde las 00:00:00 hasta las 23:59:59
    inicio_dt = datetime.combine(hoy_bogota, datetime.min.time())
    fin_dt = datetime.combine(hoy_bogota, datetime.max.time())
    
    # Consultar todas las ventas de este día (sin importar si es admin o vendedor)
    query = Sale.query.options(joinedload(Sale.vendedor)).filter(
        Sale.fecha_venta >= inicio_dt,
        Sale.fecha_venta <= fin_dt
    )
    
    # Si no es admin, solo ve sus propias ventas; si es admin en un local específico, filtra por ese local
    if current_user.rol != 'admin':
        query = query.filter(Sale.vendedor_id == current_user.id)
    else:
        sede_activa = obtener_sede_activa(current_user)
        if sede_activa != SEDE_GLOBAL:
            query = query.filter(Sale.sucursal == sede_activa)
        
    ventas = query.order_by(Sale.fecha_venta.desc()).all()
    
    # Acumuladores de las ventas de hoy
    total_efectivo = Decimal('0')
    total_transferencias = Decimal('0')
    total_mixto = 0
    
    for v in ventas:
        if v.pagos:
            for pago in v.pagos:
                if pago.metodo_pago == 'efectivo':
                    total_efectivo += pago.monto
                else: 
                    total_transferencias += pago.monto
            if len(v.pagos) > 1:
                total_mixto += 1
        else:
            if v.metodo_pago == 'efectivo':
                total_efectivo += v.monto_total
            else:
                total_transferencias += v.monto_total
                
    return render_template('sales/ventas_hoy.html',
                           ventas=ventas,
                           total_efectivo=total_efectivo,
                           total_transferencias=total_transferencias,
                           total_mixto=total_mixto,
                           hoy=hoy_bogota.strftime('%Y-%m-%d'))


# Endpoint para Anular/Eliminar Venta Histórica
@sales_bp.route('/eliminar/<int:sale_id>', methods=['POST'])
@login_required
@admin_required
def eliminar_venta(sale_id):
    venta = Sale.query.get_or_404(sale_id)
    
    try:
        # Revertir Stock
        from models import StockAdjustment
        for detalle in venta.detalles:
            if detalle.variant_id:
                variante = ProductVariant.query.with_for_update().get(detalle.variant_id)
                if variante:
                    stock_anterior = variante.cantidad_stock
                    variante.cantidad_stock += detalle.cantidad_vendida
                    
                    ajuste = StockAdjustment(
                        product_id=detalle.product_id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Anulación Venta #{venta.id} (Subcat: {variante.nombre_variante})",
                        stock_anterior=stock_anterior,
                        stock_nuevo=variante.cantidad_stock
                    )
                    db.session.add(ajuste)
                    
                producto = Product.query.with_for_update().get(detalle.product_id)
                if producto:
                    producto.cantidad_stock += detalle.cantidad_vendida
            elif detalle.product_id:
                producto = Product.query.with_for_update().get(detalle.product_id)
                if producto:
                    stock_anterior = producto.cantidad_stock
                    producto.cantidad_stock += detalle.cantidad_vendida
                    
                    ajuste = StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Anulación Venta #{venta.id}",
                        stock_anterior=stock_anterior,
                        stock_nuevo=producto.cantidad_stock
                    )
                    db.session.add(ajuste)
                    
        # Verificar y eliminar Retomas asociadas
        if hasattr(venta, 'retomas_asociadas') and venta.retomas_asociadas:
            for retoma in venta.retomas_asociadas:
                if retoma.estado == 'aprobado':
                    raise ValueError("No se puede anular la venta porque tiene una retoma asociada que ya fue aprobada e ingresada al inventario.")
                db.session.delete(retoma)

        # Eliminar Venta y Detalles (Cascada)
        db.session.delete(venta)
        db.session.commit()
        flash('Venta anulada y stock devuelto exitosamente.', 'success')
        
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'warning')
    except Exception as e:
        db.session.rollback()
        flash('Ocurrió un error al anular la venta.', 'danger')
        
    return redirect(url_for('sales_bp.historial'))



@sales_bp.route('/cambiar_socio/<int:sale_id>', methods=['POST'])
@login_required
@permiso_required('reportes_ventas')
def cambiar_socio_venta(sale_id):
    venta = Sale.query.get_or_404(sale_id)
    data = request.get_json(silent=True) if request.is_json else request.form
    dest = (data.get('destino_ganancia') or 'LOCAL').strip().upper()
    if dest not in ('LOCAL', 'SANTIAGO'):
        dest = 'LOCAL'
    try:
        venta.aplicar_distribucion_socio(dest, 100 if dest == 'LOCAL' else 0)
        db.session.commit()
        if request.is_json:
            return jsonify({'success': True, 'sale_id': venta.id, 'destino_ganancia': venta.destino_ganancia})
        flash(f'Ticket #{venta.id:05d} asignado a {"Santiago" if dest == "SANTIAGO" else "Local"}.', 'success')
    except Exception as e:
        db.session.rollback()
        if request.is_json:
            return jsonify({'error': str(e)}), 500
        flash(f'Error al cambiar socio: {str(e)}', 'danger')
    return redirect(request.referrer or url_for('sales_bp.historial'))

# Endpoint Catálogo Estricto de solo vista para Operarios
@sales_bp.route('/catalogo', methods=['GET'])
@login_required
@permiso_required('caja')
def catalogo():
    query_str = request.args.get('q', '').strip()
    page = request.args.get('page', 1, type=int)
    
    base_query = Product.query.filter(
        Product.tipo_inventario.in_(['tienda', 'celulares', 'tecnologia']),
        Product.cantidad_stock > 0
    )
    sede_activa = obtener_sede_activa(current_user)
    if sede_activa != SEDE_GLOBAL:
        base_query = base_query.filter(Product.sede == sede_activa)
    
    if query_str:
        # Motor de similitud Case-Insensitive (Like)
        search_term = f"%{query_str}%"
        base_query = base_query.filter(
            or_(
                Product.sku.ilike(search_term), 
                Product.nombre.ilike(search_term)
            )
        )
        
    paginacion = base_query.order_by(Product.nombre).paginate(page=page, per_page=20, error_out=False)
        
    return render_template('sales/catalogo.html', productos=paginacion.items, paginacion=paginacion, q=query_str)

@sales_bp.route('/caja_visual', methods=['GET'])
@login_required
@permiso_required('caja')
def caja_visual():
    from models import obtener_hora_bogota
    hoy_bogota = obtener_hora_bogota()
    sede_activa = obtener_sede_activa(current_user)
    q_prod = Product.query.filter(Product.tipo_inventario.in_(['tienda', 'celulares', 'tecnologia']))
    if sede_activa != SEDE_GLOBAL:
        q_prod = q_prod.filter(Product.sede == sede_activa)
    productos_query = q_prod.order_by(Product.nombre.asc()).all()
    
    # Filtrar para mostrar solo los que tienen stock y no están bloqueados en un Cambio pendiente
    pendientes_ex = DeviceExchange.query.filter_by(estado='PENDIENTE').all()
    ids_bloqueados_ex = set()
    for ex in pendientes_ex:
        if ex.product_salida_id:
            ids_bloqueados_ex.add(ex.product_salida_id)
        if ex.product_entrada_id:
            ids_bloqueados_ex.add(ex.product_entrada_id)
    productos = [p for p in productos_query if p.total_stock > 0 and p.id not in ids_bloqueados_ex]
    
    asesores = Asesor.query.filter_by(activo=True).order_by(Asesor.nombre).all()
    providers = Provider.query.order_by(Provider.nombre).all()
    clientes = Cliente.query.order_by(Cliente.nombre_o_razon_social.asc()).all()

    suc_vend = None if sede_activa == SEDE_GLOBAL else sede_activa
    combos_raw = ComboRegalo.query.options(
        joinedload(ComboRegalo.items).joinedload(ComboRegaloItem.producto),
        joinedload(ComboRegalo.items).joinedload(ComboRegaloItem.variante)
    ).filter_by(activo=True).order_by(ComboRegalo.nombre.asc()).all()
    combos = []
    for c in combos_raw:
        if suc_vend and c.sede not in (None, '', 'TODAS', suc_vend):
            continue
        disp = c.stock_disponible(suc_vend)
        if disp > 0:
            resumen = ", ".join(
                f"{it.cantidad}x {it.producto.nombre if it.producto else 'Accesorio'}" + (f" ({it.variante.nombre_variante})" if it.variante else "")
                for it in c.items
            )
            combos.append({
                'id': c.id,
                'nombre': c.nombre,
                'codigo': c.codigo or f"CMB-{c.id:04d}",
                'descripcion': c.descripcion or '',
                'precio_venta': float(c.precio_venta or 0),
                'stock_disponible': disp,
                'sede': c.sede or 'TODAS',
                'resumen': resumen
            })

    servicios_raw = ServicioSoporte.query.filter_by(activo=True).order_by(ServicioSoporte.nombre.asc()).all()
    servicios = [
        {
            'id': sv.id,
            'nombre': sv.nombre,
            'categoria': sv.categoria or 'Servicio Técnico',
            'precio': float(sv.precio or 0),
            'costo': float(sv.costo or 0),
            'descripcion': sv.descripcion or ''
        }
        for sv in servicios_raw
    ]

    soporte_precarga = None
    soporte_id = request.args.get('soporte_id', type=int)
    if soporte_id:
        orden_sop = SoporteTecnico.query.get(soporte_id)
        if orden_sop:
            nombre_precarga = f"Servicio Soporte #{orden_sop.id}: {orden_sop.tipo_arreglo or 'Reparación'} ({orden_sop.equipo_nombre})"
            costo_precarga = float(orden_sop.servicio.costo or 0) if orden_sop.servicio else 0.0
            soporte_precarga = {
                'servicio_id': orden_sop.servicio_id,
                'nombre': nombre_precarga,
                'precio': float(orden_sop.costo_reparacion or (orden_sop.servicio.precio if orden_sop.servicio else 0) or 0),
                'costo': costo_precarga
            }

    return render_template('sales/caja_visual.html', productos=productos, combos=combos, servicios=servicios, soporte_precarga=soporte_precarga, asesores=asesores, providers=providers, clientes=clientes, hoy=hoy_bogota.strftime('%Y-%m-%d'))


@sales_bp.route('/cargar_cliente', methods=['POST'])
@login_required
def cargar_cliente():
    data = request.get_json(silent=True) or {}
    items = data.get('items') or []
    if not items:
        return jsonify({'error': 'El carrito está vacío. Agrega productos antes de cargar a cliente.'}), 400

    cliente_modo = (data.get('cliente_modo') or 'existente').strip()
    modalidad = (data.get('modalidad') or 'credito').strip()
    if modalidad not in ('credito', 'contado'):
        modalidad = 'credito'

    num_factura = (data.get('numero_factura') or '').strip().upper()
    observaciones = (data.get('observaciones') or '').strip() or None
    metodo_abono = (data.get('metodo_pago_abono') or 'efectivo').strip()
    fecha_venc_str = (data.get('fecha_vencimiento') or '').strip()
    fecha_venc_obj = None
    if fecha_venc_str:
        try:
            fecha_venc_obj = datetime.strptime(fecha_venc_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_venc_obj = None
    try:
        abono_inicial = Decimal(str(data.get('abono_inicial') or '0'))
    except Exception:
        abono_inicial = Decimal('0.00')
    if abono_inicial < 0:
        abono_inicial = Decimal('0.00')

    ahora = obtener_hora_bogota()
    fecha_obj = ahora
    fecha_venta_str = data.get('fecha_venta')
    if fecha_venta_str:
        try:
            f_sel = datetime.strptime(fecha_venta_str, '%Y-%m-%d').date()
            if f_sel != ahora.date():
                fecha_obj = datetime.combine(f_sel, ahora.time())
        except ValueError:
            pass

    try:
        # 1. Resolver o crear cliente
        if cliente_modo == 'nuevo':
            c_data = data.get('cliente_nuevo') or {}
            c_nombre = (c_data.get('nombre') or '').strip()
            c_doc = (c_data.get('documento') or '').strip()
            c_tel = (c_data.get('telefono') or '').strip()
            c_email = (c_data.get('email') or '').strip() or None
            c_dir = (c_data.get('direccion') or '').strip() or None
            if not c_nombre or not c_doc or not c_tel:
                return jsonify({'error': 'Nombre, Documento/NIT y Teléfono son obligatorios para crear el cliente.'}), 400
            dup = Cliente.query.filter_by(documento_o_nit=c_doc).first()
            if dup:
                return jsonify({'error': f'Ya existe un cliente con el documento {c_doc} ({dup.nombre_o_razon_social}). Selecciónalo en la lista.'}), 400
            cliente_obj = Cliente(
                nombre_o_razon_social=c_nombre,
                documento_o_nit=c_doc,
                telefono=c_tel,
                email=c_email,
                direccion=c_dir,
                creado_por_id=current_user.id
            )
            db.session.add(cliente_obj)
            db.session.flush()
        else:
            c_id = data.get('cliente_id')
            if not c_id:
                return jsonify({'error': 'Debes seleccionar un cliente de la lista.'}), 400
            cliente_obj = Cliente.query.get(int(c_id))
            if not cliente_obj:
                return jsonify({'error': 'El cliente seleccionado no existe.'}), 404

        if not num_factura:
            ult = FacturaBodega.query.order_by(FacturaBodega.id.desc()).first()
            sig = (ult.id + 1) if ult else 1
            num_factura = f"POS-CTA-{sig:05d}"

        sede_activa = obtener_sede_activa(current_user)
        sede_operativa = obtener_sede_operativa(current_user)
        sedes_items_cta = set()

        # 2. Procesar ítems y descontar inventario
        subtotal = Decimal('0.00')
        costo_total_cta = Decimal('0.00')
        detalles_para_crear = []
        perdidas_pendientes = []
        ajustes_creados = []

        for item in items:
            product_id = item.get('product_id')
            variant_id = item.get('variant_id')
            cantidad_vendida = int(item.get('cantidad', 0))
            precio_venta_final = Decimal(str(item.get('precio_final', '0.00')))
            es_manual = bool(item.get('es_manual', False))
            es_combo = bool(item.get('es_combo', False))
            es_servicio = bool(item.get('es_servicio', False))
            es_obsequio = bool(item.get('es_obsequio', False))

            if cantidad_vendida <= 0:
                raise ValueError('La cantidad vendida debe ser mayor a 0.')

            if es_combo:
                combo_obj = ComboRegalo.query.get(item.get('combo_id'))
                if not combo_obj or not combo_obj.items:
                    raise ValueError('El combo seleccionado no es válido.')
                if current_user.rol != 'admin' and precio_venta_final < Decimal(str(combo_obj.precio_venta or 0)):
                    raise ValueError(f"El precio del combo '{combo_obj.nombre}' no puede ser menor al autorizado.")
                suc_vend = None if sede_activa == SEDE_GLOBAL else sede_activa
                for ci, comp in enumerate(combo_obj.items):
                    prod_base = combo_obj._resolver_producto_para_sede(comp.producto, suc_vend)
                    if not prod_base:
                        raise ValueError(f"El accesorio '{comp.producto.nombre if comp.producto else 'N/A'}' del combo no está disponible en esta sede.")
                    producto = Product.query.with_for_update().get(prod_base.id)
                    cant_comp = comp.cantidad * cantidad_vendida
                    variante_comp = None
                    if comp.variant_id and comp.variante:
                        if producto.id != comp.product_id:
                            variante_comp = ProductVariant.query.with_for_update().filter_by(
                                product_id=producto.id,
                                nombre_variante=comp.variante.nombre_variante
                            ).first()
                        else:
                            variante_comp = ProductVariant.query.with_for_update().get(comp.variant_id)
                    if variante_comp:
                        if cant_comp > variante_comp.cantidad_stock:
                            raise ValueError(f"Stock insuficiente en '{producto.nombre} - {variante_comp.nombre_variante}' para el combo '{combo_obj.nombre}'.")
                        s_ant = variante_comp.cantidad_stock
                        variante_comp.cantidad_stock -= cant_comp
                        producto.cantidad_stock -= cant_comp
                        s_new = variante_comp.cantidad_stock
                    else:
                        if cant_comp > producto.cantidad_stock:
                            raise ValueError(f"Stock insuficiente en '{producto.nombre}' para el combo '{combo_obj.nombre}'.")
                        s_ant = producto.cantidad_stock
                        producto.cantidad_stock -= cant_comp
                        s_new = producto.cantidad_stock
                    db.session.add(StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Combo Cuenta Cliente #{num_factura} '{combo_obj.nombre}'",
                        stock_anterior=s_ant,
                        stock_nuevo=s_new
                    ))
                    precio_det_u = (precio_venta_final * cantidad_vendida / Decimal(str(cant_comp))).quantize(Decimal('0.01')) if (ci == 0 and precio_venta_final > 0) else Decimal('0.00')
                    detalles_para_crear.append({
                        'producto_id': producto.id,
                        'variant_id': variante_comp.id if variante_comp else None,
                        'nombre_manual': None,
                        'cantidad': cant_comp,
                        'precio_venta': precio_det_u
                    })
                    c_u_comp = Decimal(str((variante_comp.precio_costo if (variante_comp and variante_comp.precio_costo is not None) else producto.precio_costo) or 0))
                    costo_total_cta += (c_u_comp * cant_comp)
                subtotal += (precio_venta_final * cantidad_vendida)

            elif es_servicio:
                serv_obj = ServicioSoporte.query.get(item.get('servicio_id')) if item.get('servicio_id') else None
                nombre_serv = (item.get('nombre_manual') or item.get('nombre') or (serv_obj.nombre if serv_obj else 'Servicio Técnico')).strip()
                c_serv = Decimal(str(item.get('precio_costo') if item.get('precio_costo') is not None else (serv_obj.costo if serv_obj else '0.00')))
                costo_total_cta += (c_serv * cantidad_vendida)
                subtotal += (precio_venta_final * cantidad_vendida)
                detalles_para_crear.append({
                    'producto_id': None,
                    'variant_id': None,
                    'nombre_manual': nombre_serv,
                    'cantidad': cantidad_vendida,
                    'precio_venta': precio_venta_final
                })

            elif es_manual:
                nombre_manual = (item.get('nombre_manual') or item.get('nombre') or 'Producto Externo').strip()
                precio_costo_manual = Decimal(str(item.get('precio_costo', '0.00')))
                costo_total_cta += (precio_costo_manual * cantidad_vendida)
                subtotal += (precio_venta_final * cantidad_vendida)
                detalles_para_crear.append({
                    'producto_id': None,
                    'variant_id': None,
                    'nombre_manual': nombre_manual,
                    'cantidad': cantidad_vendida,
                    'precio_venta': precio_venta_final
                })
                if precio_costo_manual > 0:
                    db.session.add(Expense(
                        usuario_id=current_user.id,
                        tipo_gasto='Gasto Diario',
                        categoria='Pago Prod. Externo',
                        descripcion=f"Pago prod. externo (Cuenta Cliente #{num_factura}): {nombre_manual}",
                        monto=(precio_costo_manual * cantidad_vendida),
                        fecha_gasto=fecha_obj,
                        sucursal=sede_operativa
                    ))
            else:
                producto = Product.query.with_for_update().get(product_id)
                if not producto:
                    raise ValueError(f'El producto con ID {product_id} no existe.')
                _asignar_imei_si_falta(producto, item)
                if sede_activa != SEDE_GLOBAL and producto.sede != sede_activa:
                    raise ValueError(f"El producto '{producto.nombre}' pertenece a {producto.sede} y estás operando en {sede_activa}.")
                cambio_pend = _cambio_pendiente_producto(producto.id)
                if cambio_pend:
                    raise ValueError(f"El equipo '{producto.nombre}' tiene un Cambio con Aliado pendiente (#{cambio_pend.id}) y no puede venderse.")
                if producto.sede:
                    sedes_items_cta.add(producto.sede)

                # Validar aprobación remota si el vendedor vende por debajo del mínimo (solo admin puede vender bajo costo)
                if current_user.rol != 'admin' and not es_obsequio:
                    costo_check = Decimal(str(producto.precio_costo or 0))
                    if costo_check > 0 and precio_venta_final < costo_check:
                        raise ValueError(f"Solo un administrador puede vender '{producto.nombre}' por debajo de su precio de costo.")
                    if precio_venta_final < producto.precio_minimo:
                        aprobacion = PriceApproval.query.filter_by(
                            vendedor_id=current_user.id,
                            product_id=product_id,
                            variant_id=variant_id,
                            estado='aprobado'
                        ).filter(PriceApproval.precio_aprobado <= precio_venta_final).first()
                        if not aprobacion:
                            raise ValueError(f'El precio de {producto.nombre} (${precio_venta_final}) es inferior al mínimo permitido y no tiene aprobación.')
                        aprobacion.estado = 'completada'

                variante = None
                if variant_id:
                    variante = ProductVariant.query.with_for_update().get(variant_id)
                    if not variante:
                        raise ValueError(f'La variante con ID {variant_id} no existe.')
                    if cantidad_vendida > variante.cantidad_stock:
                        raise ValueError(f"Stock insuficiente para '{variante.nombre_variante}' de '{producto.nombre}'.")
                    s_ant = variante.cantidad_stock
                    variante.cantidad_stock -= cantidad_vendida
                    producto.cantidad_stock -= cantidad_vendida
                    precio_lim = Decimal('0.00') if current_user.rol == 'admin' else variante.precio_minimo
                    costo_ref = Decimal(str((variante.precio_costo if variante.precio_costo is not None else producto.precio_costo) or 0))
                    ajuste = StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Cargo Cuenta Cliente #{num_factura} ({variante.nombre_variante})",
                        stock_anterior=s_ant,
                        stock_nuevo=variante.cantidad_stock
                    )
                    db.session.add(ajuste)
                    ajustes_creados.append(ajuste)
                else:
                    if cantidad_vendida > producto.cantidad_stock:
                        raise ValueError(f"Stock insuficiente para '{producto.nombre}'. Disponible: {producto.cantidad_stock}.")
                    s_ant = producto.cantidad_stock
                    producto.cantidad_stock -= cantidad_vendida
                    precio_lim = Decimal('0.00') if current_user.rol == 'admin' else producto.precio_minimo
                    costo_ref = Decimal(str(producto.precio_costo or 0))
                    ajuste = StockAdjustment(
                        product_id=producto.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f"Cargo Cuenta Cliente #{num_factura}",
                        stock_anterior=s_ant,
                        stock_nuevo=producto.cantidad_stock
                    )
                    db.session.add(ajuste)
                    ajustes_creados.append(ajuste)

                if current_user.rol != 'admin' and not es_obsequio:
                    if costo_ref > 0 and precio_venta_final < costo_ref:
                        raise ValueError(f"Solo un administrador puede vender '{producto.nombre}' por debajo del precio de costo (${costo_ref}).")
                    if precio_venta_final < precio_lim:
                        raise ValueError(f"El precio (${precio_venta_final}) de '{producto.nombre}' está por debajo del límite ({precio_lim}).")

                if current_user.rol == 'admin' and not es_obsequio and costo_ref > 0 and precio_venta_final < costo_ref:
                    perdidas_pendientes.append({
                        'producto': producto,
                        'variante': variante,
                        'cantidad': cantidad_vendida,
                        'precio_venta_final': precio_venta_final,
                        'motivo': item.get('motivo_perdida') or observaciones
                    })

                if producto.proveedor and producto.tipo_inventario in ['celulares', 'tecnologia', 'externos']:
                    provider_obj = Provider.query.filter(Provider.nombre.ilike(producto.proveedor.strip())).first()
                    if provider_obj and producto.precio_costo and producto.precio_costo > 0:
                        from models import ProviderInvoice
                        ref_factura = producto.modelo_celular if producto.modelo_celular else producto.nombre
                        if producto.imei:
                            ref_factura = f"{ref_factura} (IMEI: {producto.imei})"
                        db.session.add(ProviderInvoice(
                            provider_id=provider_obj.id,
                            sale_id=None,
                            monto_total=(producto.precio_costo * cantidad_vendida),
                            numero_factura=ref_factura,
                            descripcion=f"Cuenta Cliente Fac #{num_factura}"
                        ))

                subtotal += (precio_venta_final * cantidad_vendida)
                costo_total_cta += (costo_ref * cantidad_vendida)
                detalles_para_crear.append({
                    'producto_id': producto.id,
                    'variant_id': variant_id,
                    'nombre_manual': None,
                    'cantidad': cantidad_vendida,
                    'precio_venta': precio_venta_final
                })

        # 3. Retomas opcionales
        retoma_data_input = data.get('retoma_data') or []
        retomas_list = retoma_data_input if isinstance(retoma_data_input, list) else [retoma_data_input]
        monto_retomas_total = Decimal('0.00')
        imeis_proc = set()
        for r_item in retomas_list:
            v_ret = Decimal(str(r_item.get('valor_retoma', 0)))
            modelo_val = (r_item.get('modelo') or '').strip()
            imei1_val = (r_item.get('imei1') or '').strip()
            if v_ret <= 0 or not modelo_val or not imei1_val:
                raise ValueError('Cada retoma debe incluir modelo, IMEI 1 y valor mayor a 0.')
            if imei1_val in imeis_proc:
                raise ValueError(f"IMEI '{imei1_val}' duplicado en retomas.")
            imeis_proc.add(imei1_val)
            if Retoma.query.filter_by(imei1=imei1_val, estado='en_evaluacion').first():
                raise ValueError(f"El IMEI '{imei1_val}' ya está en cuarentena pendiente.")
            prod_act = Product.query.filter(((Product.imei == imei1_val) | (Product.imei2 == imei1_val)), Product.cantidad_stock > 0).first()
            if prod_act:
                raise ValueError(f"El IMEI '{imei1_val}' pertenece a un equipo en stock activo.")
            monto_retomas_total += v_ret
            db.session.add(Retoma(
                sale_id=None,
                modelo=modelo_val,
                marca=(r_item.get('marca') or '').strip(),
                proveedor='Cliente',
                valor_retoma=v_ret,
                imei1=imei1_val,
                imei2=(r_item.get('imei2') or '').strip(),
                color=(r_item.get('color') or '').strip(),
                bateria=(r_item.get('bateria') or '').strip(),
                memoria=(r_item.get('memoria') or '').strip(),
                observaciones=f"Cuenta Cliente Fac #{num_factura} ({cliente_obj.nombre_o_razon_social}). " + (r_item.get('observaciones') or '').strip(),
                vendedor_id=current_user.id
            ))

        monto_total = max(Decimal('0.00'), subtotal - monto_retomas_total)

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

        if sede_activa != SEDE_GLOBAL:
            sucursal_cta = sede_activa
        elif len(sedes_items_cta) == 1:
            sucursal_cta = next(iter(sedes_items_cta))
        else:
            sucursal_cta = sede_operativa

        dest_cta, pct_loc_cta, pct_san_cta = normalizar_distribucion_socio(
            data.get('destino_ganancia', 'LOCAL'),
            data.get('porcentaje_local', 100)
        )

        nueva_fact = FacturaBodega(
            cliente_id=cliente_obj.id,
            usuario_id=current_user.id,
            numero_factura=num_factura,
            monto_total=monto_total,
            modalidad=modalidad,
            estado=estado_fact,
            observacion=observaciones,
            sucursal=sucursal_cta,
            fecha_vencimiento=fecha_venc_obj,
            fecha_subida=fecha_obj,
            destino_ganancia=dest_cta,
            porcentaje_local=pct_loc_cta,
            porcentaje_santiago=pct_san_cta,
            costo_total=costo_total_cta
        )
        db.session.add(nueva_fact)
        db.session.flush()

        for det in detalles_para_crear:
            db.session.add(FacturaBodegaDetalle(
                factura_id=nueva_fact.id,
                producto_id=det['producto_id'],
                variant_id=det['variant_id'],
                nombre_manual=det['nombre_manual'],
                cantidad=det['cantidad'],
                precio_venta=det['precio_venta']
            ))

        for lp in perdidas_pendientes:
            registrar_perdida_si_aplica(
                producto=lp['producto'],
                variante=lp['variante'],
                cantidad=lp['cantidad'],
                precio_venta_final=lp['precio_venta_final'],
                usuario=current_user,
                factura_cliente_id=nueva_fact.id,
                fecha_registro=fecha_obj,
                motivo=lp['motivo'],
                es_obsequio=False
            )

        if abono_inicial > 0:
            abono_ini = AbonoBodega(
                cliente_id=cliente_obj.id,
                factura_id=nueva_fact.id,
                usuario_id=current_user.id,
                monto=abono_inicial,
                metodo_pago=metodo_abono,
                observacion=f"Abono inicial Caja Rápida Fac #{num_factura}",
                fecha_abono=fecha_obj
            )
            abono_ini.aplicar_distribucion_socio(dest_cta, pct_loc_cta)
            db.session.add(abono_ini)

        db.session.commit()
        from routes.celulares import construir_whatsapp_cuenta
        wa_info = construir_whatsapp_cuenta(cliente_obj, ultima_factura=nueva_fact)
        return jsonify({
            'success': True,
            'message': f'Factura #{num_factura} cargada a la cuenta de {cliente_obj.nombre_o_razon_social}.',
            'factura_id': nueva_fact.id,
            'numero_factura': num_factura,
            'cliente_id': cliente_obj.id,
            'cliente_nombre': cliente_obj.nombre_o_razon_social,
            'monto_total': float(monto_total),
            'deuda_actual': float(cliente_obj.deuda_total or 0),
            'whatsapp_url': wa_info['whatsapp_url'],
            'cuenta_publica_url': wa_info['public_url'],
            'cuenta_url': url_for('celulares_bp.gestion_cuenta', cliente_id=cliente_obj.id, wa='1')
        }), 201
    except ValueError as ve:
        db.session.rollback()
        return jsonify({'error': str(ve)}), 400
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error en cargar_cliente: {str(e)}", exc_info=True)
        return jsonify({'error': f'Error al cargar factura a cliente: {str(e)}'}), 500


# Endpoint para Editar Métodos de Pago y Valor de Venta
@sales_bp.route('/editar_pago/<int:sale_id>', methods=['POST'])
@login_required
@admin_required
def editar_pago_venta(sale_id):
    venta = Sale.query.get_or_404(sale_id)
    
    try:
        # Extraer listas dinámicas de métodos y montos si se enviaron
        metodos_lista = request.form.getlist('payment_method[]')
        montos_lista = request.form.getlist('payment_amount[]')
        
        pagos_procesados = []
        if metodos_lista and montos_lista:
            for met, mon in zip(metodos_lista, montos_lista):
                met = met.strip() if met else ''
                mon_str = str(mon).replace('$', '').replace(',', '').replace('.', '').strip() if mon else ''
                if met and mon_str:
                    try:
                        mon_val = Decimal(mon_str)
                        if mon_val > 0:
                            pagos_procesados.append((met, mon_val))
                    except:
                        pass
        
        # Si no vino como lista (caso fallback o llamada legacy directa con IDs)
        if not pagos_procesados:
            if venta.pagos:
                for pago in venta.pagos:
                    nuevo_metodo = request.form.get(f'payment_method_{pago.id}') or pago.metodo_pago
                    monto_str = request.form.get(f'payment_amount_{pago.id}')
                    if monto_str is not None and monto_str.strip() != '':
                        monto_limpio = Decimal(str(monto_str).replace('$', '').replace(',', '').replace('.', '').strip())
                    else:
                        monto_limpio = pago.monto
                    if nuevo_metodo and monto_limpio > 0:
                        pagos_procesados.append((nuevo_metodo, monto_limpio))
            else:
                nuevo_metodo_legacy = request.form.get('sale_metodo_pago') or venta.metodo_pago
                monto_str = request.form.get('sale_monto_total')
                if monto_str is not None and monto_str.strip() != '':
                    nuevo_monto = Decimal(str(monto_str).replace('$', '').replace(',', '').replace('.', '').strip())
                else:
                    nuevo_monto = Decimal(str(venta.monto_total))
                if nuevo_metodo_legacy and nuevo_monto > 0:
                    pagos_procesados.append((nuevo_metodo_legacy, nuevo_monto))

        if not pagos_procesados:
            flash('Debes ingresar al menos un método de pago con monto mayor a 0.', 'warning')
            return redirect(url_for('sales_bp.historial'))




        # Limpiar pagos antiguos de la venta y recrearlos con los nuevos datos
        SalePayment.query.filter_by(sale_id=venta.id).delete()
        
        nuevo_total = Decimal('0')
        for met, mon_val in pagos_procesados:
            nuevo_pago = SalePayment(
                sale_id=venta.id,
                metodo_pago=met,
                monto=mon_val
            )
            db.session.add(nuevo_pago)
            nuevo_total += mon_val

        monto_anterior = Decimal(str(venta.monto_total)) if venta.monto_total else Decimal('0')
        venta.monto_total = nuevo_total
        venta.metodo_pago = pagos_procesados[0][0] if len(pagos_procesados) == 1 else 'mixto'

        # Ajustar detalles de venta si cambió el total
        if venta.detalles and nuevo_total != monto_anterior and monto_anterior > 0:
            factor = nuevo_total / monto_anterior
            for d in venta.detalles:
                d.precio_venta_final = (Decimal(str(d.precio_venta_final)) * factor).quantize(Decimal('1'))
        elif venta.detalles and len(venta.detalles) == 1 and nuevo_total != monto_anterior:
            venta.detalles[0].precio_venta_final = nuevo_total

        dest_edit = request.form.get('destino_ganancia') or venta.destino_ganancia or 'LOCAL'
        pct_loc_edit = request.form.get('porcentaje_local')
        if pct_loc_edit is None or str(pct_loc_edit).strip() == '':
            pct_loc_edit = venta.porcentaje_local if venta.porcentaje_local is not None else 100
        db.session.flush()
        venta.aplicar_distribucion_socio(dest_edit, pct_loc_edit)

        db.session.commit()
        flash('Venta y métodos de pago actualizados correctamente.', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error al actualizar la venta: {str(e)}', 'danger')
        
    return redirect(url_for('sales_bp.historial'))




@sales_bp.route('/ventas_hoy/cambiar_metodo/<int:sale_id>', methods=['POST'])
@login_required
def cambiar_metodo_pago_hoy(sale_id):
    if current_user.rol not in ('admin', 'vendedor'):
        abort(403)

    venta = Sale.query.get_or_404(sale_id)
    hoy_bogota = obtener_hora_bogota().date()

    if current_user.rol != 'admin':
        if venta.vendedor_id != current_user.id:
            flash('No tienes permiso para modificar ventas de otro vendedor.', 'danger')
            return redirect(url_for('sales_bp.ventas_hoy'))
        if not venta.fecha_venta or venta.fecha_venta.date() != hoy_bogota:
            flash('Solo puedes cambiar el método de pago de ventas del día de hoy.', 'warning')
            return redirect(url_for('sales_bp.ventas_hoy'))

    total_original = Decimal(str(venta.monto_total or 0)).quantize(Decimal('0.01'))
    if total_original <= 0:
        flash('Esta venta tiene valor $0 y no admite cambio de método de pago.', 'warning')
        return redirect(url_for('sales_bp.ventas_hoy'))

    METODOS_PERMITIDOS = {'efectivo', 'qr', 'datafono', 'cash24_7'}
    metodos_lista = [m.strip().lower() for m in request.form.getlist('payment_method[]') if m and m.strip()]
    montos_lista = request.form.getlist('payment_amount[]')

    if not metodos_lista:
        flash('Debes seleccionar al menos un método de pago.', 'warning')
        return redirect(url_for('sales_bp.ventas_hoy'))

    for met in metodos_lista:
        if met not in METODOS_PERMITIDOS:
            flash(f'Método de pago no válido: {met}.', 'danger')
            return redirect(url_for('sales_bp.ventas_hoy'))

    pagos_finales = []
    if len(metodos_lista) == 1:
        # Un solo método: siempre conserva exactamente el valor total original de la venta
        pagos_finales.append((metodos_lista[0], total_original))
    else:
        if len(metodos_lista) != len(montos_lista):
            flash('Datos de pago dividido incompletos.', 'danger')
            return redirect(url_for('sales_bp.ventas_hoy'))

        suma_nueva = Decimal('0.00')
        for met, mon_raw in zip(metodos_lista, montos_lista):
            mon_clean = str(mon_raw or '').replace('$', '').replace(',', '').replace('.', '').strip()
            try:
                mon_val = Decimal(mon_clean).quantize(Decimal('0.01'))
            except Exception:
                mon_val = Decimal('0.00')
            if mon_val <= 0:
                flash('Cada método de pago dividido debe tener un valor mayor a $0.', 'warning')
                return redirect(url_for('sales_bp.ventas_hoy'))
            pagos_finales.append((met, mon_val))
            suma_nueva += mon_val

        # Bloqueo estricto: NO se permite cambiar el valor total de la venta
        if abs(suma_nueva - total_original) > Decimal('0.01'):
            flash(
                f'Operación rechazada: la suma (${suma_nueva:,.0f}) debe coincidir exactamente con el valor de la venta (${total_original:,.0f}).',
                'danger'
            )
            return redirect(url_for('sales_bp.ventas_hoy'))

    try:
        SalePayment.query.filter_by(sale_id=venta.id).delete()
        for met, mon_val in pagos_finales:
            db.session.add(SalePayment(
                sale_id=venta.id,
                metodo_pago=met,
                monto=mon_val
            ))
        venta.metodo_pago = pagos_finales[0][0] if len(pagos_finales) == 1 else 'mixto'
        db.session.commit()
        flash(f'Método de pago del Ticket #{venta.id:05d} actualizado sin modificar el valor.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar el método de pago: {str(e)}', 'danger')

    return redirect(url_for('sales_bp.ventas_hoy'))

# ==========================================
# SOLICITUD DE VALES (VENDEDORES / CAJEROS)
# ==========================================
@sales_bp.route('/vales', methods=['GET', 'POST'])
@login_required
@permiso_required('vales')
def vales_solicitar():
    if request.method == 'POST':
        asesor_id = request.form.get('asesor_id', type=int)
        monto_raw = request.form.get('monto', '').replace('$', '').replace('.', '').replace(',', '').strip()
        motivo = request.form.get('motivo', '').strip() or None

        if not asesor_id:
            flash('Debes seleccionar un asesor para solicitar el vale.', 'danger')
            return redirect(url_for('sales_bp.vales_solicitar'))

        try:
            monto_val = Decimal(monto_raw)
            if monto_val <= 0:
                raise ValueError()
        except:
            flash('Por favor ingresa un monto válido mayor a 0.', 'danger')
            return redirect(url_for('sales_bp.vales_solicitar'))

        asesor = Asesor.query.get(asesor_id)
        if not asesor:
            flash('El asesor seleccionado no existe.', 'danger')
            return redirect(url_for('sales_bp.vales_solicitar'))

        try:
            nuevo_vale = Vale(
                asesor_id=asesor.id,
                solicitante_id=current_user.id,
                monto=monto_val,
                motivo=motivo,
                estado='pendiente'
            )
            db.session.add(nuevo_vale)
            db.session.commit()
            flash(f"Solicitud de vale por ${float(monto_val):,.0f} para '{asesor.nombre}' enviada al administrador exitosamente.", 'success')
        except Exception as e:
            db.session.rollback()
            flash(f'Error al registrar la solicitud de vale: {str(e)}', 'danger')

        return redirect(url_for('sales_bp.vales_solicitar'))

    # Listar asesores activos y las solicitudes hechas por este usuario (y recientes)
    asesores = Asesor.query.filter_by(activo=True).order_by(Asesor.nombre).all()
    # Si es admin o vendedor, mostramos sus solicitudes o del día
    if current_user.rol == 'admin':
        mis_solicitudes = Vale.query.order_by(Vale.fecha_solicitud.desc()).limit(30).all()
    else:
        mis_solicitudes = Vale.query.filter_by(solicitante_id=current_user.id).order_by(Vale.fecha_solicitud.desc()).limit(30).all()

    return render_template('sales/vales_solicitar.html', asesores=asesores, solicitudes=mis_solicitudes)

