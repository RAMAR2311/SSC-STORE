from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from models import db, Expense, obtener_hora_bogota, obtener_sede_activa, obtener_sede_operativa, SEDE_GLOBAL
from decorators import admin_required, permiso_required
from sqlalchemy import extract
from datetime import datetime

gastos_bp = Blueprint('gastos_bp', __name__)

@gastos_bp.route('/', methods=['GET', 'POST'])
@login_required
@permiso_required('gastos')
def index():
    if request.method == 'POST':
        tipo_gasto = request.form.get('tipo_gasto')
        
        # Restricción de seguridad backend: Vendedores sólo registran gastos operativos
        if current_user.rol != 'admin':
            tipo_gasto = 'Gasto Diario'
            
        categoria = request.form.get('categoria')
        descripcion = request.form.get('descripcion')
        montos = request.form.getlist('monto[]')
        metodos_pago = request.form.getlist('metodo_pago[]')
        
        # Compatibilidad con formulario antiguo (sin arrays)
        if not montos:
            monto_single = request.form.get('monto')
            if monto_single:
                montos = [monto_single]
                metodos_pago = [request.form.get('metodo_pago', 'efectivo')]

        fecha_str = request.form.get('fecha_gasto')

        # Use the provided date or fallback to current datetime
        if fecha_str:
            try:
                fecha_obj = datetime.strptime(fecha_str, '%Y-%m-%d')
            except ValueError:
                fecha_obj = obtener_hora_bogota()
        else:
            fecha_obj = obtener_hora_bogota()

        try:
            for monto, metodo in zip(montos, metodos_pago):
                valor_float = float(monto)
                if valor_float > 0:
                    nuevo_gasto = Expense(
                        usuario_id=current_user.id,
                        tipo_gasto=tipo_gasto,
                        categoria=categoria,
                        descripcion=descripcion,
                        monto=valor_float,
                        metodo_pago=metodo,
                        fecha_gasto=fecha_obj,
                        sucursal=obtener_sede_operativa(current_user)
                    )
                    db.session.add(nuevo_gasto)
            db.session.commit()
            flash('Gasto registrado exitosamente.', 'success')
        except Exception as e:
            db.session.rollback()
            flash('Error al intentar registrar el gasto en la base de datos.', 'danger')
        
        return redirect(url_for('gastos_bp.index'))

    # GET Logic (Filters current month expenses)
    ahora = obtener_hora_bogota()
    mes_actual = ahora.month
    anio_actual = ahora.year

    # Consultamos registros del mes y del año actual
    query = Expense.query.filter(
        extract('month', Expense.fecha_gasto) == mes_actual,
        extract('year', Expense.fecha_gasto) == anio_actual
    )
    
    # Si no es administrador, SOLAMENTE puede ver los gastos que haya registrado él mismo.
    # Si es administrador y está dentro de un local específico, filtra por ese local.
    if current_user.rol != 'admin':
        query = query.filter(Expense.usuario_id == current_user.id)
    else:
        sede_activa = obtener_sede_activa(current_user)
        if sede_activa != SEDE_GLOBAL:
            query = query.filter(Expense.sucursal == sede_activa)
        
    gastos_mes = query.order_by(Expense.fecha_gasto.desc()).all()

    total_diarios = sum((g.monto for g in gastos_mes if g.tipo_gasto == 'Gasto Diario'))
    total_indirectos = sum((g.monto for g in gastos_mes if g.tipo_gasto == 'Costo Indirecto'))

    # Provide today's date formatted for HTML5 <input type="date">
    hoy_str = ahora.strftime('%Y-%m-%d')
    return render_template('gastos/index.html', gastos=gastos_mes, total_diarios=total_diarios, total_indirectos=total_indirectos, hoy=hoy_str)

@gastos_bp.route('/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_gasto(id):
    gasto = Expense.query.get_or_404(id)
    descripcion = gasto.descripcion or gasto.categoria
    try:
        db.session.delete(gasto)
        db.session.commit()
        flash(f'Gasto "{descripcion}" eliminado correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al intentar eliminar el gasto.', 'danger')

    return redirect(url_for('gastos_bp.index'))
