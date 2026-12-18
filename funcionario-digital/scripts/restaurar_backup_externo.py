"""
Restaura e VERIFICA um backup externo criptografado. Roda no COMPUTADOR DO OPERADOR (nunca na VPS), com a chave PRIVADA do
age, que só o operador tem. O download do objeto (arquivo .age) é feito pelo operador, com a credencial de leitura, fora
deste script.

Uso:
  python scripts/restaurar_backup_externo.py --objeto <arquivo.db.gz.age> --chave-privada <arquivo-da-chave> --saida <pasta>

O que faz: descriptografa (binário age), descompacta, abre o banco em modo SOMENTE LEITURA e roda PRAGMA integrity_check.
Imprime só o resultado da verificação, a lista das tabelas e a contagem de linhas de cada uma: NUNCA o conteúdo. O banco
restaurado fica em --saida, que NÃO pode estar dentro do repositório. Código de saída 0 só se a verificação deu "ok".

Códigos de saída: 0 = restaurado e íntegro; 1 = uso inválido (arquivo ausente, --saida dentro do repositório); 2 = falha ao
descriptografar ou descompactar (chave errada, arquivo corrompido, age ausente); 3 = o banco restaurado NÃO passou na
verificação de integridade.
"""

import argparse
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
RAIZ_DO_REPOSITORIO = RAIZ.parent if (RAIZ.parent / ".git").exists() else RAIZ

SAIDA_OK, SAIDA_USO, SAIDA_RESTAURACAO, SAIDA_INTEGRIDADE = 0, 1, 2, 3
MAXIMO_DE_LINHAS_DA_VERIFICACAO = 5


def dentro_do_repositorio(caminho: Path) -> bool:
    try:
        caminho.resolve().relative_to(RAIZ_DO_REPOSITORIO.resolve())
        return True
    except ValueError:
        return False


def descriptografar(objeto: Path, chave_privada: Path, destino: Path) -> None:
    """Descriptografa com o binário age (sem criptografia própria). Lista de argumentos, sem shell."""
    binario = shutil.which("age")
    if not binario:
        raise RuntimeError("o binário age não foi encontrado no PATH (instale o pacote age)")
    resultado = subprocess.run([binario, "-d", "-i", str(chave_privada), "-o", str(destino), str(objeto)],
                               capture_output=True, check=False)
    if resultado.returncode != 0 or not destino.exists():
        raise RuntimeError(f"não foi possível descriptografar (código {resultado.returncode}): chave errada ou arquivo corrompido")


def descompactar(origem: Path, destino: Path) -> None:
    descritor = os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with gzip.open(origem, "rb") as entrada, os.fdopen(descritor, "wb") as saida:
        shutil.copyfileobj(entrada, saida, length=1024 * 1024)


def verificar(banco: Path) -> tuple[list[str], list[tuple[str, int]]]:
    """(resultado do integrity_check, [(tabela, linhas)]) com o banco aberto em modo SOMENTE LEITURA."""
    conexao = sqlite3.connect(f"{banco.resolve().as_uri()}?mode=ro", uri=True)
    try:
        resultado = [str(l[0]) for l in conexao.execute("PRAGMA integrity_check").fetchall()][:MAXIMO_DE_LINHAS_DA_VERIFICACAO]
        tabelas = [t[0] for t in conexao.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
        contagens = [(t, conexao.execute('SELECT COUNT(*) FROM "' + t.replace('"', '""') + '"').fetchone()[0]) for t in tabelas]
        return resultado, contagens
    finally:
        conexao.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Restaura e verifica um backup externo criptografado (no computador do operador).")
    parser.add_argument("--objeto", required=True, help="caminho local do arquivo .age já baixado")
    parser.add_argument("--chave-privada", required=True, help="caminho do arquivo da chave privada do age")
    parser.add_argument("--saida", required=True, help="diretório (FORA do repositório) onde o banco restaurado será gravado")
    args = parser.parse_args(argv)

    objeto, chave, saida = Path(args.objeto), Path(args.chave_privada), Path(args.saida)
    if dentro_do_repositorio(saida):
        print("Recusado: --saida não pode ficar dentro do repositório.", file=sys.stderr)
        return SAIDA_USO
    if not objeto.is_file():
        print("Recusado: --objeto não é um arquivo.", file=sys.stderr)
        return SAIDA_USO
    if not chave.is_file():
        print("Recusado: --chave-privada não é um arquivo.", file=sys.stderr)
        return SAIDA_USO

    saida.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(saida, 0o700)
    except OSError:
        pass
    base = objeto.name[: -len(".age")] if objeto.name.endswith(".age") else objeto.name  # <nome>.db.gz
    compactado = saida / base
    banco = saida / (base[: -len(".gz")] if base.endswith(".gz") else base + ".db")
    try:
        descriptografar(objeto, chave, compactado)
        descompactar(compactado, banco)
    except (RuntimeError, OSError, EOFError, gzip.BadGzipFile) as exc:
        print(f"Falha ao restaurar: {exc if isinstance(exc, RuntimeError) else type(exc).__name__}", file=sys.stderr)
        return SAIDA_RESTAURACAO
    finally:
        compactado.unlink(missing_ok=True)  # o intermediário compactado não fica em disco

    try:
        resultado, contagens = verificar(banco)
    except sqlite3.DatabaseError as exc:
        print(f"Verificação de integridade: FALHOU ({type(exc).__name__})")
        return SAIDA_INTEGRIDADE
    ok = resultado == ["ok"]
    print("Verificação de integridade (PRAGMA integrity_check): " + ("ok" if ok else "FALHOU: " + "; ".join(resultado)))
    print(f"Tabelas ({len(contagens)}):")
    for tabela, linhas in contagens:
        print(f"  {tabela}: {linhas} linha(s)")
    print("Banco restaurado em modo somente leitura para a verificação; o arquivo restaurado ficou em --saida.")
    return SAIDA_OK if ok else SAIDA_INTEGRIDADE


if __name__ == "__main__":
    sys.exit(main())
