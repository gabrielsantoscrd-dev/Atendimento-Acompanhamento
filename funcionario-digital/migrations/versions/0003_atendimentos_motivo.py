"""atendimentos.motivo

Acrescenta a coluna `motivo` (texto curto, anulável) em atendimentos: o motivo do escalonamento
(inclusive os fixos da trava de emergência) passa a ser gravado e mostrado no painel.
Os dados existentes são preservados (motivo fica nulo nas linhas antigas).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-18 20:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('atendimentos', schema=None) as batch_op:
        batch_op.add_column(sa.Column('motivo', sa.String(length=100), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('atendimentos', schema=None) as batch_op:
        batch_op.drop_column('motivo')
