from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from decimal import Decimal
from decorators import admin_required
from models import db, ComboRegalo, ComboRegaloItem, Product, ProductVariant, obtener_sedes_sistema

combos_bp = Blueprint('combos_bp', __name__)


@combos_bp.route('/', methods=['GET'])
@login_required
@admin_required
def index():
    combos = ComboRegalo.query.options(
        joinedload(ComboRegalo.items).joinedload(ComboRegaloItem.producto),
        joinedload(ComboRegalo.items).joinedload(ComboRegaloItem.variante),
        joinedload(ComboRegalo.usuario)
    ).order_by(ComboRegalo.id.desc()).all()

    accesorios = Product.query.options(
        joinedload(Product.variantes)
    ).filter_by(tipo_inventario='tienda').order_by(Product.nombre.asc()).all()

    return render_template(
        'combos/index.html',
        combos=combos,
        accesorios=accesorios,
        sedes=obtener_sedes_sistema()
    )


@combos_bp.route('/crear', methods=['POST'])
@login_required
@admin_required
def crear():
    nombre = (request.form.get('nombre') or '').strip()
    codigo = (request.form.get('codigo') or '').strip().upper() or None
    sede = (request.form.get('sede') or 'TODAS').strip() or 'TODAS'
    descripcion = (request.form.get('descripcion') or '').strip() or None
    precio_raw = (request.form.get('precio_venta') or '0').replace('.', '').replace(',', '').strip()

    try:
        precio_venta = Decimal(precio_raw or '0')
    except Exception:
        precio_venta = Decimal('0')
    if precio_venta < 0:
        precio_venta = Decimal('0')

    productos_ids = request.form.getlist('producto_id[]')
    variantes_ids = request.form.getlist('variant_id[]')
    cantidades = request.form.getlist('cantidad[]')

    if not nombre:
        flash('El nombre del combo de regalo es obligatorio.', 'danger')
        return redirect(url_for('combos_bp.index'))

    if not productos_ids or len(productos_ids) != len(cantidades):
        flash('Debes agregar al menos un accesorio al combo.', 'danger')
        return redirect(url_for('combos_bp.index'))

    if codigo and ComboRegalo.query.filter_by(codigo=codigo).first():
        flash(f'Ya existe un combo con el código "{codigo}".', 'warning')
        return redirect(url_for('combos_bp.index'))

    try:
        items_validados = []
        for idx, p_id_str in enumerate(productos_ids):
            if not p_id_str:
                continue
            p_id = int(p_id_str)
            cant = int(cantidades[idx] or 1)
            if cant <= 0:
                raise ValueError('La cantidad por accesorio debe ser mayor a 0.')

            prod = Product.query.get(p_id)
            if not prod or prod.tipo_inventario != 'tienda':
                raise ValueError('Solo se pueden agregar productos del inventario de Accesorios.')

            v_id_str = variantes_ids[idx] if idx < len(variantes_ids) else ''
            var_id = int(v_id_str) if v_id_str and str(v_id_str).strip() else None
            if var_id:
                var = ProductVariant.query.get(var_id)
                if not var or var.product_id != prod.id:
                    raise ValueError(f'Variante inválida para {prod.nombre}.')

            items_validados.append({
                'product_id': prod.id,
                'variant_id': var_id,
                'cantidad': cant
            })

        if not items_validados:
            raise ValueError('Agrega al menos un accesorio válido al combo.')

        if not codigo:
            ult = ComboRegalo.query.order_by(ComboRegalo.id.desc()).first()
            sig = (ult.id + 1) if ult else 1
            codigo = f"CMB-{sig:04d}"

        nuevo_combo = ComboRegalo(
            nombre=nombre,
            codigo=codigo,
            descripcion=descripcion,
            precio_venta=precio_venta,
            sede=sede,
            activo=True,
            usuario_id=current_user.id
        )
        db.session.add(nuevo_combo)
        db.session.flush()

        for iv in items_validados:
            db.session.add(ComboRegaloItem(
                combo_id=nuevo_combo.id,
                product_id=iv['product_id'],
                variant_id=iv['variant_id'],
                cantidad=iv['cantidad']
            ))

        db.session.commit()
        flash(f'Combo "{nuevo_combo.nombre}" creado correctamente.', 'success')
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al crear combo: {str(e)}', 'danger')

    return redirect(url_for('combos_bp.index'))


@combos_bp.route('/<int:id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle(id):
    combo = ComboRegalo.query.get_or_404(id)
    combo.activo = not combo.activo
    db.session.commit()
    estado_txt = 'activado' if combo.activo else 'pausado'
    flash(f'Combo "{combo.nombre}" {estado_txt}.', 'success')
    return redirect(url_for('combos_bp.index'))


@combos_bp.route('/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar(id):
    combo = ComboRegalo.query.get_or_404(id)
    try:
        db.session.delete(combo)
        db.session.commit()
        flash(f'Combo "{combo.nombre}" eliminado.', 'success')
    except Exception:
        db.session.rollback()
        flash('Error al eliminar el combo.', 'danger')
    return redirect(url_for('combos_bp.index'))
