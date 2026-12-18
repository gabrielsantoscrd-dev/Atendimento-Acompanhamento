"""contato em atendimentos e logs_decisao

Acrescenta a coluna `contato` (texto, anulável, indexada) em atendimentos e em logs_decisao, para que o pedido de um
titular (scripts/dados_do_contato.py) e a retenção por prazo alcancem essas linhas sem depender só do lead_id.
O contato é sempre o REMETENTE da conversa, injetado pelo código (nunca escolhido pelo modelo).

ATENÇÃO: as linhas gravadas ANTES desta migração ficam com contato nulo (não há como saber de quem eram). Elas só
saem pela retenção por prazo (RETENCAO_ATENDIMENTOS_DIAS e RETENCAO_LOGS_DECISAO_DIAS), ou, no caso de atendimentos,
pelo vínculo antigo via lead_id. Os dados existentes são preservados.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-19 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('atendimentos', schema=None) as batch_op:
        batch_op.add_column(sa.Column('contato', sa.String(length=200), nullable=True))
        batch_op.create_index(batch_op.f('ix_atendimentos_contato'), ['contato'], unique=False)

    with op.batch_alter_table('logs_decisao', schema=None) as batch_op:
        batch_op.add_column(sa.Column('contato', sa.String(length=200), nullable=True))
        batch_op.create_index(batch_op.f('ix_logs_decisao_contato'), ['contato'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('logs_decisao', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_logs_decisao_contato'))
        batch_op.drop_column('contato')

    with op.batch_alter_table('atendimentos', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_atendimentos_contato'))
        batch_op.drop_column('contato')
