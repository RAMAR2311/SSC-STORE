"""Add precio_maneo to products and product_variants

Revision ID: a1b2c3d4e5f6
Revises: 0efadbc94b52
Create Date: 2026-12-04 12:15:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a1b2c3d4e5f6'
down_revision = '0efadbc94b52'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.add_column(sa.Column('precio_maneo', sa.Numeric(10, 2), nullable=False, server_default='0.00'))

    with op.batch_alter_table('product_variants', schema=None) as batch_op:
        batch_op.add_column(sa.Column('precio_maneo', sa.Numeric(10, 2), nullable=True))

    op.execute("UPDATE products SET precio_maneo = precio_costo WHERE precio_maneo IS NULL OR precio_maneo = 0")
    op.execute("UPDATE product_variants SET precio_maneo = precio_costo WHERE precio_maneo IS NULL AND precio_costo IS NOT NULL")


def downgrade():
    with op.batch_alter_table('product_variants', schema=None) as batch_op:
        batch_op.drop_column('precio_maneo')

    with op.batch_alter_table('products', schema=None) as batch_op:
        batch_op.drop_column('precio_maneo')
