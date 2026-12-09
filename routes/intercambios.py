from datetime import datetime
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from sqlalchemy.orm import joinedload
from models import (
    db, Product, Asesor, Maneo, SoporteTecnico, StockAdjustment,
    ExchangePartner, DeviceExchange, DeviceExchangeAudit,
    SEDE_GLOBAL, obtener_sedes_sistema, obtener_sede_activa,
    obtener_sede_operativa, obtener_hora_bogota, resolver_precio_maneo
)

intercambios_bp = Blueprint('intercambios_bp', __name__)

_SOPORTE_ACTIVOS = ('EN_SOPORTE', 'EN_REPARACION', 'LISTO', 'NO_REPARABLE')


def _verificar_acceso():
    return current_user.rol == 'admin' or current_user.tiene_permiso('cambios')


def _clean_money(val):
    raw = str(val or '0').replace('$', '').replace(',', '').replace('.', '').strip()
    try:
        return Decimal(raw) if raw else Decimal('0.00')
    except Exception:
        return Decimal('0.00')


def _ids_bloqueados_en_intercambio():
    pendientes = DeviceExchange.query.filter_by(estado='PENDIENTE').all()
    ids = set()
    for ex in pendientes:
        if ex.product_salida_id:
            ids.add(ex.product_salida_id)
        if ex.product_entrada_id:
            ids.add(ex.product_entrada_id)
    return ids


def _validar_equipo_disponible_salida(producto, sede_esperada=None):
    if not producto:
        raise ValueError("El equipo seleccionado no existe.")
    if producto.tipo_inventario not in ('celulares', 'tecnologia') and not producto.imei:
        raise ValueError("Solo se pueden intercambiar celulares o dispositivos de tecnología.")
    if (producto.cantidad_stock or 0) <= 0:
        raise ValueError(f"El equipo '{producto.nombre}' no tiene stock disponible.")
    if sede_esperada and sede_esperada != SEDE_GLOBAL and producto.sede != sede_esperada:
        raise ValueError(f"El equipo '{producto.nombre}' pertenece a {producto.sede}, no a {sede_esperada}.")

    if SoporteTecnico.query.filter(
        SoporteTecnico.product_id == producto.id,
        SoporteTecnico.estado.in_(_SOPORTE_ACTIVOS)
    ).first():
        raise ValueError(f"El equipo '{producto.nombre}' está actualmente en Soporte Técnico.")

    if Maneo.query.filter_by(product_id=producto.id, estado='PENDIENTE').first():
        raise ValueError(f"El equipo '{producto.nombre}' está actualmente prestado en Maneos.")

    cambio_pend = DeviceExchange.query.filter(
        DeviceExchange.estado == 'PENDIENTE',
        or_(
            DeviceExchange.product_salida_id == producto.id,
            DeviceExchange.product_entrada_id == producto.id
        )
    ).first()
    if cambio_pend:
        raise ValueError(f"El equipo '{producto.nombre}' ya tiene un cambio pendiente (#{cambio_pend.id}).")


def _reingresar_equipo_inteligente(
    imei1, imei2, marca, modelo, color, memoria,
    costo, precio_min, precio_sug, sede_destino, observacion_extra
):
    imei1 = (imei1 or '').strip()
    imei2 = (imei2 or '').strip() or None
    if not imei1:
        raise ValueError("El IMEI 1 del equipo entrante es obligatorio.")

    # Verificar que el IMEI no esté bloqueado en otro cambio pendiente, soporte o maneo
    cambio_imei = DeviceExchange.query.filter(
        DeviceExchange.estado == 'PENDIENTE',
        or_(
            DeviceExchange.imei1_entrada == imei1,
            DeviceExchange.imei_salida == imei1
        )
    ).first()
    if cambio_imei:
        raise ValueError(f"El IMEI {imei1} ya está vinculado al cambio pendiente #{cambio_imei.id}.")

    sop_imei = SoporteTecnico.query.filter(
        SoporteTecnico.imei == imei1,
        SoporteTecnico.estado.in_(_SOPORTE_ACTIVOS)
    ).first()
    if sop_imei:
        raise ValueError(f"El IMEI {imei1} se encuentra actualmente en Soporte Técnico (#{sop_imei.id}).")

    existente = Product.query.with_for_update().filter(
        or_(Product.imei == imei1, Product.imei2 == imei1)
    ).first()

    maneo_val = Decimal(str(resolver_precio_maneo(None, float(costo))))
    nombre_completo = f"Celular {marca} {modelo} {color} {memoria}".strip()

    if existente:
        if (existente.cantidad_stock or 0) > 0:
            raise ValueError(f"El IMEI {imei1} ya tiene stock activo ({existente.cantidad_stock} ud.) en {existente.sede}.")
        if Maneo.query.filter_by(product_id=existente.id, estado='PENDIENTE').first():
            raise ValueError(f"El IMEI {imei1} está actualmente en Maneo pendiente.")
        if SoporteTecnico.query.filter(
            SoporteTecnico.product_id == existente.id,
            SoporteTecnico.estado.in_(_SOPORTE_ACTIVOS)
        ).first():
            raise ValueError(f"El IMEI {imei1} está actualmente en Soporte Técnico.")

        stock_ant = existente.cantidad_stock or 0
        existente.nombre = nombre_completo
        existente.marca = marca
        existente.modelo_celular = modelo
        existente.color = color
        existente.memoria = memoria
        existente.imei2 = imei2
        existente.tipo_inventario = 'celulares'
        existente.sede = sede_destino
        existente.inventario = sede_destino
        existente.precio_costo = costo
        existente.precio_minimo = precio_min
        existente.precio_maneo = maneo_val
        existente.precio_sugerido = precio_sug
        existente.cantidad_stock = stock_ant + 1
        existente.observacion = observacion_extra
        return existente, stock_ant, True

    sku_nuevo = f"CMB-{obtener_hora_bogota().strftime('%Y%m%d%H%M%S%f')[:18]}"
    nuevo = Product(
        nombre=nombre_completo,
        sku=sku_nuevo,
        tipo_inventario='celulares',
        sede=sede_destino,
        inventario=sede_destino,
        cantidad_stock=1,
        precio_costo=costo,
        precio_minimo=precio_min,
        precio_maneo=maneo_val,
        precio_sugerido=precio_sug,
        marca=marca,
        modelo_celular=modelo,
        color=color,
        memoria=memoria,
        imei=imei1,
        imei2=imei2,
        estado_celular='Usado',
        observacion=observacion_extra
    )
    db.session.add(nuevo)
    db.session.flush()
    return nuevo, 0, False


def _registrar_auditoria(exchange_id, accion, branch_id, detalle):
    db.session.add(DeviceExchangeAudit(
        exchange_id=exchange_id,
        user_id=current_user.id,
        accion=accion,
        branch_id=branch_id,
        detalle=detalle,
        fecha=obtener_hora_bogota()
    ))


@intercambios_bp.route('/', methods=['GET'])
@login_required
def index():
    if not _verificar_acceso():
        abort(403)

    sede_activa = obtener_sede_activa(current_user)
    estado_filtro = (request.args.get('estado') or 'TODOS').strip().upper()
    flujo_filtro = (request.args.get('flujo') or 'TODOS').strip().upper()
    q = (request.args.get('q') or '').strip()

    base_q = DeviceExchange.query.options(
        joinedload(DeviceExchange.partner),
        joinedload(DeviceExchange.usuario),
        joinedload(DeviceExchange.asesor),
        joinedload(DeviceExchange.resolved_by),
        joinedload(DeviceExchange.producto_salida),
        joinedload(DeviceExchange.producto_entrada),
        joinedload(DeviceExchange.auditorias).joinedload(DeviceExchangeAudit.usuario),
    )
    if sede_activa != SEDE_GLOBAL:
        base_q = base_q.filter(DeviceExchange.branch_id == sede_activa)

    todos_en_sede = base_q.all()
    pendientes_count = sum(1 for x in todos_en_sede if x.estado == 'PENDIENTE')
    completados_count = sum(1 for x in todos_en_sede if x.estado == 'COMPLETADO')
    devueltos_count = sum(1 for x in todos_en_sede if x.estado == 'DEVUELTO')

    query = base_q
    if estado_filtro in ('PENDIENTE', 'COMPLETADO', 'DEVUELTO'):
        query = query.filter(DeviceExchange.estado == estado_filtro)
    if flujo_filtro in ('SALIDA_PRIMERO', 'ENTRADA_PRIMERO'):
        query = query.filter(DeviceExchange.tipo_flujo == flujo_filtro)
    if q:
        term = f"%{q}%"
        query = query.join(ExchangePartner).filter(
            or_(
                ExchangePartner.nombre.ilike(term),
                DeviceExchange.imei_salida.ilike(term),
                DeviceExchange.modelo_salida.ilike(term),
                DeviceExchange.imei1_entrada.ilike(term),
                DeviceExchange.modelo_entrada.ilike(term),
            )
        )

    intercambios = query.order_by(DeviceExchange.fecha_salida.desc()).limit(200).all()
    partners = ExchangePartner.query.filter_by(activo=True).order_by(ExchangePartner.nombre.asc()).all()
    asesores = Asesor.query.filter_by(activo=True).order_by(Asesor.nombre.asc()).all()

    # Equipos disponibles para entregar (excluyendo soporte, maneo y otros cambios pendientes)
    bloqueados_soporte = {
        r[0] for r in db.session.query(SoporteTecnico.product_id).filter(
            SoporteTecnico.product_id.isnot(None),
            SoporteTecnico.estado.in_(_SOPORTE_ACTIVOS)
        ).all()
    }
    bloqueados_maneo = {
        r[0] for r in db.session.query(Maneo.product_id).filter(Maneo.estado == 'PENDIENTE').all()
    }
    bloqueados_cambio = _ids_bloqueados_en_intercambio()
    bloqueados_all = bloqueados_soporte | bloqueados_maneo | bloqueados_cambio

    q_equipos = Product.query.filter(
        Product.tipo_inventario.in_(['celulares', 'tecnologia']),
        Product.cantidad_stock > 0
    )
    if sede_activa != SEDE_GLOBAL:
        q_equipos = q_equipos.filter(Product.sede == sede_activa)
    equipos_raw = q_equipos.order_by(Product.fecha_creacion.desc()).all()
    equipos_disponibles = [p for p in equipos_raw if p.id not in bloqueados_all]

    auditorias_q = DeviceExchangeAudit.query.options(joinedload(DeviceExchangeAudit.usuario))
    if sede_activa != SEDE_GLOBAL:
        auditorias_q = auditorias_q.filter(DeviceExchangeAudit.branch_id == sede_activa)
    auditorias = auditorias_q.order_by(DeviceExchangeAudit.fecha.desc()).limit(40).all()

    return render_template(
        'intercambios/index.html',
        intercambios=intercambios,
        partners=partners,
        asesores=asesores,
        equipos_disponibles=equipos_disponibles,
        auditorias=auditorias,
        sedes=obtener_sedes_sistema(),
        sede_operativa=obtener_sede_operativa(current_user),
        pendientes_count=pendientes_count,
        completados_count=completados_count,
        devueltos_count=devueltos_count,
        estado_filtro=estado_filtro,
        flujo_filtro=flujo_filtro,
        q=q
    )


@intercambios_bp.route('/aliados/crear', methods=['POST'])
@login_required
def crear_aliado():
    if not _verificar_acceso():
        abort(403)

    data = request.get_json(silent=True) if request.is_json else request.form
    nombre = (data.get('nombre') or '').strip()
    contacto = (data.get('contacto') or '').strip() or None
    documento_o_nit = (data.get('documento_o_nit') or '').strip() or None
    direccion = (data.get('direccion') or '').strip() or None

    if not nombre:
        if request.is_json:
            return jsonify({'error': 'El nombre del aliado es obligatorio.'}), 400
        flash('El nombre del aliado comercial es obligatorio.', 'danger')
        return redirect(url_for('intercambios_bp.index'))

    existente = ExchangePartner.query.filter(db.func.lower(ExchangePartner.nombre) == nombre.lower()).first()
    if existente:
        if request.is_json:
            return jsonify({'error': f"Ya existe el aliado '{existente.nombre}'."}), 400
        flash(f"Ya existe un aliado llamado '{existente.nombre}'.", 'warning')
        return redirect(url_for('intercambios_bp.index'))

    try:
        nuevo = ExchangePartner(
            nombre=nombre,
            contacto=contacto,
            documento_o_nit=documento_o_nit,
            direccion=direccion,
            activo=True
        )
        db.session.add(nuevo)
        db.session.commit()
        if request.is_json:
            return jsonify({
                'success': True,
                'partner': {
                    'id': nuevo.id,
                    'nombre': nuevo.nombre,
                    'contacto': nuevo.contacto or ''
                }
            }), 201
        flash(f"Aliado '{nuevo.nombre}' registrado exitosamente.", 'success')
    except Exception as e:
        db.session.rollback()
        if request.is_json:
            return jsonify({'error': str(e)}), 500
        flash(f'Error al crear aliado: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))


@intercambios_bp.route('/salida-primero', methods=['POST'])
@login_required
def registrar_salida_primero():
    if not _verificar_acceso():
        abort(403)

    partner_id = request.form.get('partner_id', type=int)
    product_id = request.form.get('product_salida_id', type=int)
    asesor_id = request.form.get('asesor_id', type=int) or None
    motivo = (request.form.get('motivo_salida') or '').strip() or None

    if not partner_id or not product_id:
        flash('Debes seleccionar un aliado comercial y el equipo que sale.', 'danger')
        return redirect(url_for('intercambios_bp.index'))

    partner = ExchangePartner.query.get_or_404(partner_id)
    sede_activa = obtener_sede_activa(current_user)

    try:
        producto = Product.query.with_for_update().get(product_id)
        _validar_equipo_disponible_salida(producto, sede_esperada=sede_activa)

        stock_ant = producto.cantidad_stock
        producto.cantidad_stock -= 1
        branch_id = producto.sede or obtener_sede_operativa(current_user)

        ex = DeviceExchange(
            partner_id=partner.id,
            user_id=current_user.id,
            asesor_id=asesor_id,
            branch_id=branch_id,
            product_salida_id=producto.id,
            imei_salida=producto.imei or producto.sku,
            modelo_salida=producto.modelo_celular or producto.nombre,
            costo_salida=Decimal(str(producto.precio_costo or 0)),
            tipo_flujo='SALIDA_PRIMERO',
            estado='PENDIENTE',
            motivo_salida=motivo,
            fecha_salida=obtener_hora_bogota()
        )
        db.session.add(ex)
        db.session.flush()

        db.session.add(StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio Aliado #{ex.id} (Salida Primero -> {partner.nombre})",
            stock_anterior=stock_ant,
            stock_nuevo=producto.cantidad_stock
        ))
        _registrar_auditoria(
            ex.id,
            'SALIDA_REGISTRADA',
            branch_id,
            f"Salió '{producto.nombre}' (IMEI: {ex.imei_salida}) hacia {partner.nombre}."
        )
        db.session.commit()
        flash(f"Cambio #{ex.id} (Salida Primero) registrado. Stock descontado en {branch_id}.", 'success')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar la salida: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))


@intercambios_bp.route('/<int:id>/completar-salida', methods=['POST'])
@login_required
def completar_salida_primero(id):
    if not _verificar_acceso():
        abort(403)

    ex = DeviceExchange.query.get_or_404(id)
    if ex.tipo_flujo != 'SALIDA_PRIMERO' or ex.estado != 'PENDIENTE':
        flash('Este cambio no está pendiente para recibir equipo.', 'warning')
        return redirect(url_for('intercambios_bp.index'))

    marca = (request.form.get('marca_entrada') or '').strip().upper()
    modelo = (request.form.get('modelo_entrada') or '').strip()
    color = (request.form.get('color_entrada') or '').strip()
    memoria = (request.form.get('memoria_entrada') or '').strip()
    imei1 = (request.form.get('imei1_entrada') or '').strip()
    imei2 = (request.form.get('imei2_entrada') or '').strip() or None
    costo = _clean_money(request.form.get('costo_entrada'))
    p_min = _clean_money(request.form.get('precio_minimo_entrada'))
    p_sug = _clean_money(request.form.get('precio_sugerido_entrada'))
    sede_destino = (request.form.get('sede_destino') or ex.branch_id or obtener_sede_operativa(current_user)).strip()
    obs_res = (request.form.get('observacion_resolucion') or '').strip() or None

    if not marca or not modelo or not imei1:
        flash('Marca, Modelo e IMEI 1 del equipo entrante son obligatorios.', 'danger')
        return redirect(url_for('intercambios_bp.index'))

    try:
        obs_prod = f"Ingreso por Cambio Aliado #{ex.id} ({ex.partner.nombre}). {obs_res or ''}".strip()
        prod_in, stock_ant, es_reingreso = _reingresar_equipo_inteligente(
            imei1, imei2, marca, modelo, color, memoria,
            costo, p_min, p_sug, sede_destino, obs_prod
        )
        ahora = obtener_hora_bogota()
        ex.product_entrada_id = prod_in.id
        ex.marca_entrada = marca
        ex.modelo_entrada = modelo
        ex.color_entrada = color
        ex.memoria_entrada = memoria
        ex.imei1_entrada = imei1
        ex.imei2_entrada = imei2
        ex.costo_entrada = costo
        ex.precio_minimo_entrada = p_min
        ex.precio_sugerido_entrada = p_sug
        ex.observacion_resolucion = obs_res
        ex.resolved_by_id = current_user.id
        ex.fecha_resolucion = ahora
        ex.estado = 'COMPLETADO'

        etiqueta_reing = "Reingreso IMEI" if es_reingreso else "Nuevo IMEI"
        db.session.add(StockAdjustment(
            product_id=prod_in.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio Aliado #{ex.id} Completado ({etiqueta_reing} desde {ex.partner.nombre})",
            stock_anterior=stock_ant,
            stock_nuevo=prod_in.cantidad_stock
        ))
        _registrar_auditoria(
            ex.id,
            'CAMBIO_COMPLETADO',
            sede_destino,
            f"Recibido '{prod_in.nombre}' (IMEI: {imei1}, {etiqueta_reing}) en {sede_destino}."
        )
        db.session.commit()
        flash(f"Cambio #{ex.id} completado. '{prod_in.nombre}' ingresado a {sede_destino}.", 'success')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al completar el cambio: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))


@intercambios_bp.route('/<int:id>/devolver-salida', methods=['POST'])
@login_required
def devolver_salida_primero(id):
    if not _verificar_acceso():
        abort(403)

    ex = DeviceExchange.query.get_or_404(id)
    if ex.tipo_flujo != 'SALIDA_PRIMERO' or ex.estado != 'PENDIENTE':
        flash('Este cambio no está pendiente para devolución.', 'warning')
        return redirect(url_for('intercambios_bp.index'))

    obs_res = (request.form.get('observacion_resolucion') or '').strip() or 'Equipo devuelto sin concretar cambio'
    try:
        prod = Product.query.with_for_update().get(ex.product_salida_id)
        if not prod:
            raise ValueError('No se encontró el producto original de salida.')

        stock_ant = prod.cantidad_stock or 0
        prod.cantidad_stock = stock_ant + 1
        ex.estado = 'DEVUELTO'
        ex.resolved_by_id = current_user.id
        ex.fecha_resolucion = obtener_hora_bogota()
        ex.observacion_resolucion = obs_res

        db.session.add(StockAdjustment(
            product_id=prod.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio Aliado #{ex.id} Devuelto (Retorno desde {ex.partner.nombre})",
            stock_anterior=stock_ant,
            stock_nuevo=prod.cantidad_stock
        ))
        _registrar_auditoria(
            ex.id,
            'CAMBIO_DEVUELTO',
            ex.branch_id,
            f"Aliado {ex.partner.nombre} devolvió '{prod.nombre}' (IMEI: {ex.imei_salida}) a {ex.branch_id}."
        )
        db.session.commit()
        flash(f"Cambio #{ex.id} devuelto. Stock restaurado en {ex.branch_id}.", 'info')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al devolver equipo: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))


@intercambios_bp.route('/entrada-primero', methods=['POST'])
@login_required
def registrar_entrada_primero():
    if not _verificar_acceso():
        abort(403)

    partner_id = request.form.get('partner_id', type=int)
    asesor_id = request.form.get('asesor_id', type=int) or None
    marca = (request.form.get('marca_entrada') or '').strip().upper()
    modelo = (request.form.get('modelo_entrada') or '').strip()
    color = (request.form.get('color_entrada') or '').strip()
    memoria = (request.form.get('memoria_entrada') or '').strip()
    imei1 = (request.form.get('imei1_entrada') or '').strip()
    imei2 = (request.form.get('imei2_entrada') or '').strip() or None
    costo = _clean_money(request.form.get('costo_entrada'))
    p_min = _clean_money(request.form.get('precio_minimo_entrada'))
    p_sug = _clean_money(request.form.get('precio_sugerido_entrada'))
    sede_destino = (request.form.get('sede_destino') or obtener_sede_operativa(current_user)).strip()
    motivo = (request.form.get('motivo_salida') or '').strip() or None

    if not partner_id or not marca or not modelo or not imei1:
        flash('Aliado, Marca, Modelo e IMEI 1 son obligatorios.', 'danger')
        return redirect(url_for('intercambios_bp.index'))

    partner = ExchangePartner.query.get_or_404(partner_id)
    try:
        obs_prod = f"Entrada Primero Cambio Aliado ({partner.nombre}). {motivo or ''}".strip()
        prod_in, stock_ant, es_reingreso = _reingresar_equipo_inteligente(
            imei1, imei2, marca, modelo, color, memoria,
            costo, p_min, p_sug, sede_destino, obs_prod
        )

        ex = DeviceExchange(
            partner_id=partner.id,
            user_id=current_user.id,
            asesor_id=asesor_id,
            branch_id=sede_destino,
            product_entrada_id=prod_in.id,
            marca_entrada=marca,
            modelo_entrada=modelo,
            color_entrada=color,
            memoria_entrada=memoria,
            imei1_entrada=imei1,
            imei2_entrada=imei2,
            costo_entrada=costo,
            precio_minimo_entrada=p_min,
            precio_sugerido_entrada=p_sug,
            tipo_flujo='ENTRADA_PRIMERO',
            estado='PENDIENTE',
            motivo_salida=motivo,
            fecha_salida=obtener_hora_bogota()
        )
        db.session.add(ex)
        db.session.flush()

        etiqueta_reing = "Reingreso IMEI" if es_reingreso else "Nuevo IMEI"
        db.session.add(StockAdjustment(
            product_id=prod_in.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio Aliado #{ex.id} (Entrada Primero {etiqueta_reing} <- {partner.nombre})",
            stock_anterior=stock_ant,
            stock_nuevo=prod_in.cantidad_stock
        ))
        _registrar_auditoria(
            ex.id,
            'ENTRADA_REGISTRADA',
            sede_destino,
            f"Ingresó '{prod_in.nombre}' (IMEI: {imei1}) desde {partner.nombre} en {sede_destino}."
        )
        db.session.commit()
        flash(f"Cambio #{ex.id} (Entrada Primero) registrado en {sede_destino}. Queda pendiente entregar nuestro equipo.", 'success')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar entrada: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))


@intercambios_bp.route('/<int:id>/completar-entrada', methods=['POST'])
@login_required
def completar_entrada_primero(id):
    if not _verificar_acceso():
        abort(403)

    ex = DeviceExchange.query.get_or_404(id)
    if ex.tipo_flujo != 'ENTRADA_PRIMERO' or ex.estado != 'PENDIENTE':
        flash('Este cambio no está pendiente de entrega de equipo.', 'warning')
        return redirect(url_for('intercambios_bp.index'))

    product_id = request.form.get('product_salida_id', type=int)
    obs_res = (request.form.get('observacion_resolucion') or '').strip() or None
    if not product_id:
        flash('Debes seleccionar el equipo que entregas a cambio.', 'danger')
        return redirect(url_for('intercambios_bp.index'))

    sede_activa = obtener_sede_activa(current_user)
    try:
        prod_out = Product.query.with_for_update().get(product_id)
        _validar_equipo_disponible_salida(prod_out, sede_esperada=sede_activa)

        stock_ant = prod_out.cantidad_stock
        prod_out.cantidad_stock -= 1
        ahora = obtener_hora_bogota()

        ex.product_salida_id = prod_out.id
        ex.imei_salida = prod_out.imei or prod_out.sku
        ex.modelo_salida = prod_out.modelo_celular or prod_out.nombre
        ex.costo_salida = Decimal(str(prod_out.precio_costo or 0))
        ex.observacion_resolucion = obs_res
        ex.resolved_by_id = current_user.id
        ex.fecha_resolucion = ahora
        ex.estado = 'COMPLETADO'

        db.session.add(StockAdjustment(
            product_id=prod_out.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio Aliado #{ex.id} Completado (Entregado a {ex.partner.nombre})",
            stock_anterior=stock_ant,
            stock_nuevo=prod_out.cantidad_stock
        ))
        _registrar_auditoria(
            ex.id,
            'CAMBIO_COMPLETADO',
            prod_out.sede or ex.branch_id,
            f"Entregado '{prod_out.nombre}' (IMEI: {ex.imei_salida}) a {ex.partner.nombre}."
        )
        db.session.commit()
        flash(f"Cambio #{ex.id} completado. '{prod_out.nombre}' descontado de {prod_out.sede}.", 'success')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al entregar equipo en cambio: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))


@intercambios_bp.route('/<int:id>/cancelar-entrada', methods=['POST'])
@login_required
def cancelar_entrada_primero(id):
    if not _verificar_acceso():
        abort(403)

    ex = DeviceExchange.query.get_or_404(id)
    if ex.tipo_flujo != 'ENTRADA_PRIMERO' or ex.estado != 'PENDIENTE':
        flash('Este cambio no está pendiente para cancelar.', 'warning')
        return redirect(url_for('intercambios_bp.index'))

    obs_res = (request.form.get('observacion_resolucion') or '').strip() or 'Entrada cancelada / equipo devuelto al aliado'
    try:
        prod_in = Product.query.with_for_update().get(ex.product_entrada_id)
        if not prod_in or (prod_in.cantidad_stock or 0) < 1:
            raise ValueError('No se puede cancelar la entrada: el equipo recibido ya no tiene stock disponible (posiblemente fue vendido).')

        stock_ant = prod_in.cantidad_stock
        prod_in.cantidad_stock = stock_ant - 1
        ex.estado = 'DEVUELTO'
        ex.resolved_by_id = current_user.id
        ex.fecha_resolucion = obtener_hora_bogota()
        ex.observacion_resolucion = obs_res

        db.session.add(StockAdjustment(
            product_id=prod_in.id,
            admin_id=current_user.id,
            tipo_movimiento=f"Cambio Aliado #{ex.id} Cancelado (Devuelto a {ex.partner.nombre})",
            stock_anterior=stock_ant,
            stock_nuevo=prod_in.cantidad_stock
        ))
        _registrar_auditoria(
            ex.id,
            'ENTRADA_CANCELADA',
            ex.branch_id,
            f"Cancelada entrada de '{prod_in.nombre}' (IMEI: {ex.imei1_entrada}) y devuelto a {ex.partner.nombre}."
        )
        db.session.commit()
        flash(f"Cambio #{ex.id} cancelado y stock descontado en {ex.branch_id}.", 'info')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al cancelar entrada: {str(e)}', 'danger')

    return redirect(url_for('intercambios_bp.index'))
