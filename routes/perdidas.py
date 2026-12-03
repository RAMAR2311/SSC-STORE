from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required
from sqlalchemy.orm import joinedload
from datetime import datetime, timedelta
from decimal import Decimal
from decorators import admin_required
from models import db, PerdidaVenta, obtener_hora_bogota, obtener_sedes_sistema

perdidas_bp = Blueprint('perdidas_bp', __name__)


@perdidas_bp.route('/', methods=['GET'])
@login_required
@admin_required
def index():
    fecha_inicio_str = (request.args.get('fecha_inicio') or '').strip()
    fecha_fin_str = (request.args.get('fecha_fin') or '').strip()
    categoria_filtro = (request.args.get('categoria') or 'todos').strip()
    sede_filtro = (request.args.get('sede') or 'todas').strip()

    query = PerdidaVenta.query.options(
        joinedload(PerdidaVenta.venta),
        joinedload(PerdidaVenta.factura_cliente),
        joinedload(PerdidaVenta.usuario)
    )

    if fecha_inicio_str:
        try:
            fi = datetime.strptime(fecha_inicio_str, '%Y-%m-%d')
            query = query.filter(PerdidaVenta.fecha_registro >= fi)
        except ValueError:
            fecha_inicio_str = ''

    if fecha_fin_str:
        try:
            ff = datetime.strptime(fecha_fin_str, '%Y-%m-%d') + timedelta(days=1)
            query = query.filter(PerdidaVenta.fecha_registro < ff)
        except ValueError:
            fecha_fin_str = ''

    if categoria_filtro and categoria_filtro != 'todos':
        if categoria_filtro == 'tienda':
            query = query.filter(PerdidaVenta.tipo_inventario.in_(['tienda', 'externos']))
        else:
            query = query.filter(PerdidaVenta.tipo_inventario == categoria_filtro)

    if sede_filtro and sede_filtro != 'todas':
        query = query.filter(PerdidaVenta.sede == sede_filtro)

    perdidas = query.order_by(PerdidaVenta.fecha_registro.desc(), PerdidaVenta.id.desc()).all()

    total_perdida = sum((Decimal(str(p.perdida_total or 0)) for p in perdidas), Decimal('0'))
    total_unidades = sum((int(p.cantidad or 0) for p in perdidas))
    perdida_celulares_tec = sum(
        (Decimal(str(p.perdida_total or 0)) for p in perdidas if p.tipo_inventario in ('celulares', 'tecnologia')),
        Decimal('0')
    )
    perdida_accesorios = sum(
        (Decimal(str(p.perdida_total or 0)) for p in perdidas if p.tipo_inventario not in ('celulares', 'tecnologia')),
        Decimal('0')
    )

    return render_template(
        'perdidas/index.html',
        perdidas=perdidas,
        sedes=obtener_sedes_sistema(),
        fecha_inicio=fecha_inicio_str,
        fecha_fin=fecha_fin_str,
        categoria_filtro=categoria_filtro,
        sede_filtro=sede_filtro,
        total_perdida=total_perdida,
        total_unidades=total_unidades,
        perdida_celulares_tec=perdida_celulares_tec,
        perdida_accesorios=perdida_accesorios
    )


@perdidas_bp.route('/<int:id>/motivo', methods=['POST'])
@login_required
@admin_required
def actualizar_motivo(id):
    perdida = PerdidaVenta.query.get_or_404(id)
    motivo = (request.form.get('motivo') or '').strip() or None
    try:
        perdida.motivo = motivo
        db.session.commit()
        flash(f'Motivo actualizado para "{perdida.producto_nombre}".', 'success')
    except Exception:
        db.session.rollback()
        flash('No se pudo actualizar el motivo.', 'danger')
    return redirect(request.referrer or url_for('perdidas_bp.index'))
