"""
Script de teste de ponta a ponta: envia mensagens de exemplo pelos 3 módulos
(atendimento, vendas, financeiro) e mostra a resposta do sistema.

Rodar com: python -m scripts.testar_fluxo_completo
"""

import time
import traceback
from src.db.connection import SessionLocal, init_db
from src.core.agent import processar_mensagem

MENSAGENS_DE_TESTE = [
    ("atendimento esperado", "Qual o horário de funcionamento de vocês?"),
    ("vendas esperado", "Oi, meu nome é Roberto, quero saber mais sobre os serviços de vocês. Tenho urgência e já tenho orçamento definido. Meu contato é roberto@email.com"),
    ("financeiro esperado", "Lançamento: compra de material de escritório, valor R$ 89,90"),
    ("escalonamento esperado", "Tive uma reação alérgica da última vez, isso é normal? Quero reclamar."),
]


def main():
    init_db()
    db = SessionLocal()

    print("=" * 70)
    print("TESTE DE FLUXO COMPLETO – Funcionário Digital")
    print("=" * 70)

    for rotulo, mensagem in MENSAGENS_DE_TESTE:
        print(f"\n[{rotulo}]")
        print(f"Mensagem: {mensagem}")
        try:
            resultado = processar_mensagem(db, mensagem)
            print(f"Módulo escolhido: {resultado.get('modulo')}")
            print(f"Resposta: {resultado.get('resposta')}")
            if resultado.get("escalado"):
                print("⚠️ Escalado para humano")
        except Exception as exc:
            print(f"❌ Erro ao processar: {exc}")
            traceback.print_exc()

        print("-" * 70)
        time.sleep(5)

    db.close()
    print("\nTeste concluído.")


if __name__ == "__main__":
    main()