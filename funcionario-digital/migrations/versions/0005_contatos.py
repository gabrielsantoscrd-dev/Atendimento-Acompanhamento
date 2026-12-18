"""contatos (ficha do contato)

Cria a tabela `contatos`: uma ficha curta por contato (o número como vem do webhook), mantida POR CÓDIGO a cada
mensagem processada com sucesso (nome, assunto, situação do pedido, detalhe curto, datas e número de conversas).
Não guarda texto de mensagens. Emergência e crise guardam só o código do assunto, nunca detalhe. A migração só cria
a tabela: nenhum dado existente é alterado.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-19 20:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('contatos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('contato', sa.String(length=200), nullable=False),
    sa.Column('nome', sa.String(length=60), nullable=True),
    sa.Column('assunto', sa.String(length=20), nullable=True),
    sa.Column('situacao', sa.String(length=30), nullable=False),
    sa.Column('detalhe', sa.String(length=80), nullable=True),
    sa.Column('primeiro_contato_em', sa.DateTime(), nullable=True),
    sa.Column('ultimo_contato_em', sa.DateTime(), nullable=True),
    sa.Column('conversas', sa.Integer(), nullable=True),
    sa.Column('atualizado_em', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('contatos', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_contatos_contato'), ['contato'], unique=True)


def downgrade() -> None:
    with op.batch_alter_table('contatos', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_contatos_contato'))

    op.drop_table('contatos')
