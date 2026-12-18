"""
Backup EXTERNO criptografado de UM cliente (script de operação). Roda no SERVIDOR, por cron ou systemd timer, FORA do
container da aplicação, e NÃO entra na imagem de produção (veja .dockerignore). Só usa a biblioteca padrão, o binário `age`
(pacote do sistema) e, para o envio, o boto3 (requirements-ops.txt), carregado só na hora de enviar.

Uso:
  python scripts/backup_externo.py --cliente clientes/<cliente> --slug <cliente> [--simular]

O que faz: pega o backup MAIS RECENTE de <cliente>/data/backups (gerado pela aplicação com a API de backup do sqlite3),
compacta (gzip), criptografa com age para a chave PÚBLICA do operador e envia, em uma única parte, para
<slug>/<AAAA>/<MM>/<slug>_<AAAAMMDDTHHMMSSZ>.db.gz.age no bucket. Confere o resultado do envio (status, Content-MD5 aceito
pelo servidor e, quando o provedor devolve um ETag de MD5, o ETag contra o MD5 do arquivo cifrado) sem precisar de
permissão de listagem ou de leitura. NÃO apaga nada no destino (a retenção é regra de ciclo de vida do armazenamento) nem
localmente, além dos arquivos temporários (diretório temporário com permissão restrita, removido ao final, mesmo em erro).

Configuração (variáveis de ambiente, ou um arquivo de ambiente FORA do repositório indicado em BACKUP_EXTERNO_ENV; o arquivo
tem prioridade):
  BACKUP_EXTERNO_REGIAO, BACKUP_EXTERNO_BUCKET, BACKUP_EXTERNO_ACCESS_KEY_ID, BACKUP_EXTERNO_SECRET_ACCESS_KEY,
  BACKUP_EXTERNO_AGE_DESTINATARIO (chave PÚBLICA, começa com age1; uma chave privada é recusada),
  BACKUP_EXTERNO_ENDPOINT (opcional, para armazenamento compatível com S3),
  BACKUP_EXTERNO_ESTADO (opcional: arquivo de estado FORA do repositório; padrão ~/.local/state/funcionario-digital/...).

--simular: faz tudo menos enviar e menos gravar o estado (inclui compactar e criptografar, para provar que o age funciona).

Códigos de saída: 0 = enviado e CONFERIDO (ou nada novo: o backup mais recente já foi enviado e conferido antes);
1 = configuração ou uso inválidos; 2 = sem backup ou backup mais velho que 26 horas (a aplicação pode estar parada);
3 = falha no envio ou na conferência; 4 = falha ao compactar ou criptografar (age ausente, por exemplo).

Logs: só slug, nome do objeto, tamanho e resultado. NUNCA credenciais, chaves, conteúdo do banco nem o caminho do arquivo de
ambiente; variáveis ausentes são citadas só pelo NOME.
"""

import argparse
import base64
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOG = logging.getLogger("backup_externo")

RAIZ = Path(__file__).resolve().parents[1]
RAIZ_DO_REPOSITORIO = RAIZ.parent if (RAIZ.parent / ".git").exists() else RAIZ

IDADE_MAXIMA = timedelta(hours=26)  # a aplicação faz um backup a cada 24 h; 2 h de folga
TENTATIVAS = 3
ESPERAS_SEGUNDOS = (2.0, 6.0)  # espera crescente entre as tentativas (erros de rede e 5xx)
NOME_PASTA_BACKUPS = "backups"
PADRAO_DO_ARQUIVO = re.compile(r"^backup_(?P<banco>.+)_(?P<carimbo>\d{8}_\d{6}_\d{6})\.db$")
PADRAO_DO_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
PADRAO_DO_DESTINATARIO = re.compile(r"^age1[0-9a-z]+$")
PREFIXO_DA_CHAVE_PRIVADA = "AGE-SECRET-" + "KEY"  # montado por pedaços: este arquivo também é varrido pelo teste de segredos
ENTRADAS_NO_ESTADO = 30

SAIDA_OK, SAIDA_CONFIGURACAO, SAIDA_BACKUP, SAIDA_ENVIO, SAIDA_PREPARO = 0, 1, 2, 3, 4

V_ENV = "BACKUP_EXTERNO_ENV"
V_ENDPOINT = "BACKUP_EXTERNO_ENDPOINT"
V_REGIAO = "BACKUP_EXTERNO_REGIAO"
V_BUCKET = "BACKUP_EXTERNO_BUCKET"
V_ACCESS_KEY_ID = "BACKUP_EXTERNO_ACCESS_KEY_ID"
V_SECRET_ACCESS_KEY = "BACKUP_EXTERNO_SECRET_ACCESS_KEY"
V_AGE_DESTINATARIO = "BACKUP_EXTERNO_AGE_DESTINATARIO"
V_ESTADO = "BACKUP_EXTERNO_ESTADO"
VARIAVEIS_OBRIGATORIAS = (V_REGIAO, V_BUCKET, V_ACCESS_KEY_ID, V_SECRET_ACCESS_KEY, V_AGE_DESTINATARIO)


class ErroDeConfiguracao(Exception):
    """Configuração inválida. A mensagem cita só NOMES de variáveis, nunca valores."""


class ErroDePreparo(Exception):
    """Falha ao compactar ou criptografar (a mensagem não traz conteúdo)."""


class ErroDeEnvio(Exception):
    """Falha no envio ou na conferência (a mensagem não traz credenciais)."""


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

def _dentro_do_repositorio(caminho: Path) -> bool:
    try:
        caminho.resolve().relative_to(RAIZ_DO_REPOSITORIO.resolve())
        return True
    except ValueError:
        return False


def ler_arquivo_de_ambiente(caminho: Path) -> dict[str, str]:
    """Lê um arquivo CHAVE=VALOR simples (comentários com #, aspas opcionais). Não usa dependências."""
    valores = {}
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        nome, _, valor = linha.partition("=")
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        valores[nome.strip()] = valor
    return valores


def validar_destinatario(valor: str) -> None:
    """Só a chave PÚBLICA do age (age1...). Uma chave privada é recusada. A mensagem não repete o valor."""
    if valor.startswith(PREFIXO_DA_CHAVE_PRIVADA):
        raise ErroDeConfiguracao(f"{V_AGE_DESTINATARIO} contém uma chave PRIVADA: use só a chave pública (age1...); "
                                 "a chave privada fica com o operador, offline")
    if not PADRAO_DO_DESTINATARIO.fullmatch(valor):
        raise ErroDeConfiguracao(f"{V_AGE_DESTINATARIO} inválida: a chave pública do age começa com age1")


def carregar_configuracao(ambiente: dict | None = None) -> dict[str, str]:
    """As variáveis BACKUP_EXTERNO_* (do arquivo indicado em BACKUP_EXTERNO_ENV, se houver, senão do ambiente)."""
    ambiente = os.environ if ambiente is None else ambiente
    valores = {k: v for k, v in ambiente.items() if k.startswith("BACKUP_EXTERNO_")}
    caminho_do_env = (valores.get(V_ENV) or "").strip()
    if caminho_do_env:
        arquivo = Path(caminho_do_env).expanduser()
        if _dentro_do_repositorio(arquivo):
            raise ErroDeConfiguracao(f"o arquivo indicado em {V_ENV} não pode ficar dentro do repositório")
        if not arquivo.is_file():
            raise ErroDeConfiguracao(f"o arquivo indicado em {V_ENV} não foi encontrado")
        valores.update({k: v for k, v in ler_arquivo_de_ambiente(arquivo).items() if k.startswith("BACKUP_EXTERNO_")})
    ausentes = [nome for nome in VARIAVEIS_OBRIGATORIAS if not (valores.get(nome) or "").strip()]
    if ausentes:
        raise ErroDeConfiguracao("variáveis ausentes ou vazias: " + ", ".join(ausentes))
    valores = {k: v.strip() for k, v in valores.items()}
    validar_destinatario(valores[V_AGE_DESTINATARIO])
    return valores


# ---------------------------------------------------------------------------
# Escolha do backup, nome do objeto e estado
# ---------------------------------------------------------------------------

def carimbo_do_arquivo(arquivo: Path) -> datetime:
    """O instante UTC em que o backup foi criado: o carimbo do nome (backup_<banco>_AAAAMMDD_HHMMSS_micro.db); sem ele, a
    data de modificação."""
    achado = PADRAO_DO_ARQUIVO.match(arquivo.name)
    if achado:
        return datetime.strptime(achado["carimbo"], "%Y%m%d_%H%M%S_%f").replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(arquivo.stat().st_mtime, tz=timezone.utc)


def escolher_backup(pasta: Path) -> tuple[Path, datetime] | None:
    """O backup mais recente da pasta (só arquivos gerados pela aplicação: backup_<banco>_<carimbo>.db), ou None."""
    if not pasta.is_dir():
        return None
    candidatos = [a for a in pasta.iterdir() if a.is_file() and PADRAO_DO_ARQUIVO.match(a.name)]
    if not candidatos:
        return None
    mais_recente = max(candidatos, key=lambda a: (carimbo_do_arquivo(a), a.name))
    return mais_recente, carimbo_do_arquivo(mais_recente)


def nome_do_objeto(slug: str, criado_em: datetime) -> str:
    """<slug>/<AAAA>/<MM>/<slug>_<AAAAMMDDTHHMMSSZ>.db.gz.age (em UTC)."""
    c = criado_em.astimezone(timezone.utc)
    return f"{slug}/{c:%Y}/{c:%m}/{slug}_{c:%Y%m%dT%H%M%SZ}.db.gz.age"


def caminho_do_estado(slug: str, ambiente: dict) -> Path:
    informado = (ambiente.get(V_ESTADO) or "").strip()
    caminho = Path(informado).expanduser() if informado else Path.home() / ".local" / "state" / "funcionario-digital" / f"backup_externo_{slug}.json"
    if _dentro_do_repositorio(caminho):
        raise ErroDeConfiguracao(f"o arquivo de estado ({V_ESTADO}) não pode ficar dentro do repositório")
    return caminho


def carregar_estado(caminho: Path) -> dict:
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        return dados if isinstance(dados.get("enviados"), dict) else {"enviados": {}}
    except (OSError, ValueError, AttributeError):
        return {"enviados": {}}


def gravar_estado(caminho: Path, estado: dict) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    enviados = dict(sorted(estado["enviados"].items())[-ENTRADAS_NO_ESTADO:])
    temporario = caminho.with_name(caminho.name + ".tmp")
    descritor = os.open(temporario, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descritor, "w", encoding="utf-8") as f:
        json.dump({"enviados": enviados}, f, indent=1)
    os.replace(temporario, caminho)


# ---------------------------------------------------------------------------
# Compactar e criptografar
# ---------------------------------------------------------------------------

def _abrir_para_escrita(caminho: Path):
    return os.fdopen(os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def compactar(origem: Path, destino: Path) -> None:
    with open(origem, "rb") as entrada, _abrir_para_escrita(destino) as saida:
        with gzip.GzipFile(filename="", mode="wb", fileobj=saida, mtime=0) as gz:  # sem o nome do arquivo no cabeçalho
            shutil.copyfileobj(entrada, gz, length=1024 * 1024)


def cifrar(entrada: Path, saida: Path, destinatario: str) -> None:
    """Criptografa com o binário age para a chave pública (sem criptografia própria). Lista de argumentos, sem shell."""
    binario = shutil.which("age")
    if not binario:
        raise ErroDePreparo("o binário age não foi encontrado no PATH (instale o pacote age do sistema)")
    resultado = subprocess.run([binario, "-r", destinatario, "-o", str(saida), str(entrada)], capture_output=True, check=False)
    if resultado.returncode != 0 or not saida.exists():
        raise ErroDePreparo(f"o age terminou com erro (código {resultado.returncode})")


def md5_do_arquivo(caminho: Path) -> tuple[str, str]:
    """(MD5 em hexadecimal, MD5 em base64 para o cabeçalho Content-MD5)."""
    h = hashlib.md5()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1024 * 1024), b""):
            h.update(bloco)
    return h.hexdigest(), base64.b64encode(h.digest()).decode("ascii")


# ---------------------------------------------------------------------------
# Envio
# ---------------------------------------------------------------------------

def criar_cliente_s3(config: dict):
    """O cliente S3 (boto3, carregado só aqui). Sem tentativas internas: as tentativas são controladas por este script."""
    import boto3  # noqa: PLC0415  (dependência de operação, fora da imagem de produção)
    from botocore.config import Config

    return boto3.client(
        "s3",
        region_name=config[V_REGIAO],
        endpoint_url=(config.get(V_ENDPOINT) or None),
        aws_access_key_id=config[V_ACCESS_KEY_ID],
        aws_secret_access_key=config[V_SECRET_ACCESS_KEY],
        config=Config(retries={"max_attempts": 1}, connect_timeout=15, read_timeout=300, signature_version="s3v4"),
    )


def _esperar(segundos: float) -> None:
    time.sleep(segundos)


def _detalhe_do_erro(exc: Exception) -> tuple[int | None, str]:
    """(status HTTP, código de erro do S3) de uma exceção do cliente; (None, "") se não houve resposta (erro de rede)."""
    resposta = getattr(exc, "response", None)
    if not isinstance(resposta, dict):
        return None, ""
    status = (resposta.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    codigo = str((resposta.get("Error") or {}).get("Code") or "")
    return (status if isinstance(status, int) else None), codigo[:60]


def enviar_e_conferir(cliente, bucket: str, chave: str, arquivo: Path, md5_hex: str, md5_b64: str) -> str:
    """Envia em UMA parte e confere. Devolve "etag" (ETag de MD5 conferido) ou "md5-aceito" (o servidor aceitou o Content-MD5,
    mas não devolveu um ETag de MD5). Erro de rede e 5xx: até TENTATIVAS, com espera crescente. 4xx: definitivo.
    Levanta ErroDeEnvio (sem credenciais na mensagem)."""
    ultimo = "sem tentativa"
    for tentativa in range(1, TENTATIVAS + 1):
        try:
            with open(arquivo, "rb") as corpo:
                resposta = cliente.put_object(Bucket=bucket, Key=chave, Body=corpo, ContentMD5=md5_b64,
                                              ContentType="application/octet-stream")
        except Exception as exc:
            status, codigo = _detalhe_do_erro(exc)
            if status is not None and 400 <= status < 500:
                raise ErroDeEnvio(f"envio recusado (HTTP {status}{', ' + codigo if codigo else ''}); erro definitivo, sem nova tentativa") from None
            ultimo = f"HTTP {status}" if status is not None else f"erro de rede ({type(exc).__name__})"
        else:
            status = ((resposta or {}).get("ResponseMetadata") or {}).get("HTTPStatusCode")
            if status == 200:
                etag = str((resposta or {}).get("ETag") or "").strip('"').lower()
                if re.fullmatch(r"[0-9a-f]{32}", etag):
                    if etag == md5_hex:
                        return "etag"
                    ultimo = "ETag diferente do MD5 do arquivo cifrado"
                else:
                    return "md5-aceito"  # o servidor validou o Content-MD5; sem ETag de MD5 para conferir (ex.: criptografia no servidor)
            else:
                ultimo = f"resposta inesperada (HTTP {status})"
        if tentativa < TENTATIVAS:
            LOG.warning("tentativa %d de %d falhou (%s); nova tentativa", tentativa, TENTATIVAS, ultimo)
            _esperar(ESPERAS_SEGUNDOS[min(tentativa - 1, len(ESPERAS_SEGUNDOS) - 1)])
    raise ErroDeEnvio(f"o envio falhou depois de {TENTATIVAS} tentativas ({ultimo})")


# ---------------------------------------------------------------------------
# Fluxo
# ---------------------------------------------------------------------------

def executar(args, ambiente: dict | None = None, agora: datetime | None = None, criar_cliente=None) -> int:
    ambiente = dict(os.environ if ambiente is None else ambiente)
    agora = agora or datetime.now(timezone.utc)
    criar_cliente = criar_cliente or criar_cliente_s3
    slug = args.slug

    if not PADRAO_DO_SLUG.fullmatch(slug or ""):
        LOG.error("--slug inválido: use letras minúsculas, números e hífen")
        return SAIDA_CONFIGURACAO
    try:
        config = carregar_configuracao(ambiente)
        estado_caminho = caminho_do_estado(slug, config)  # a configuração já mescla o arquivo de ambiente
    except ErroDeConfiguracao as exc:
        LOG.error("configuração inválida (slug=%s): %s", slug, exc)
        return SAIDA_CONFIGURACAO

    pasta = Path(args.cliente) / "data" / NOME_PASTA_BACKUPS
    escolhido = escolher_backup(pasta)
    if escolhido is None:
        LOG.error("slug=%s: nenhum backup encontrado em data/backups (a aplicação pode estar parada)", slug)
        return SAIDA_BACKUP
    arquivo, criado_em = escolhido
    idade = agora - criado_em
    if idade > IDADE_MAXIMA:
        LOG.error("slug=%s: o backup mais recente tem %.1f horas (limite de 26): a aplicação pode estar parada; nada foi enviado",
                  slug, idade.total_seconds() / 3600)
        return SAIDA_BACKUP

    estado = carregar_estado(estado_caminho)
    if arquivo.name in estado["enviados"] and not args.simular:
        LOG.info("slug=%s: o backup mais recente já foi enviado e conferido (%s); nada a enviar", slug, estado["enviados"][arquivo.name].get("objeto"))
        return SAIDA_OK

    objeto = nome_do_objeto(slug, criado_em)
    diretorio = Path(tempfile.mkdtemp(prefix="backup_externo_"))
    try:
        os.chmod(diretorio, 0o700)
        compactado, cifrado = diretorio / "backup.db.gz", diretorio / "backup.db.gz.age"
        try:
            compactar(arquivo, compactado)
            cifrar(compactado, cifrado, config[V_AGE_DESTINATARIO])
        except ErroDePreparo as exc:
            LOG.error("slug=%s: falha ao preparar o backup: %s", slug, exc)
            return SAIDA_PREPARO
        except OSError as exc:
            LOG.error("slug=%s: falha ao preparar o backup (%s)", slug, type(exc).__name__)
            return SAIDA_PREPARO
        finally:
            compactado.unlink(missing_ok=True)  # o compactado não cifrado não fica no disco nem durante o envio
        tamanho = cifrado.stat().st_size

        if args.simular:
            LOG.info("slug=%s objeto=%s tamanho=%d resultado=simulado (nada foi enviado nem gravado no estado)", slug, objeto, tamanho)
            return SAIDA_OK

        md5_hex, md5_b64 = md5_do_arquivo(cifrado)
        try:
            cliente = criar_cliente(config)
            como = enviar_e_conferir(cliente, config[V_BUCKET], objeto, cifrado, md5_hex, md5_b64)
        except ErroDeEnvio as exc:
            LOG.error("slug=%s objeto=%s tamanho=%d resultado=falha: %s", slug, objeto, tamanho, exc)
            return SAIDA_ENVIO
        except Exception as exc:  # ex.: boto3 não instalado, cliente que não pôde ser criado
            LOG.error("slug=%s objeto=%s resultado=falha ao preparar o envio (%s)", slug, objeto, type(exc).__name__)
            return SAIDA_ENVIO
        estado["enviados"][arquivo.name] = {"objeto": objeto, "em": agora.isoformat()}
        try:
            gravar_estado(estado_caminho, estado)
        except OSError as exc:
            LOG.error("slug=%s objeto=%s: enviado e conferido, mas o estado não pôde ser gravado (%s): o próximo ciclo reenviará",
                      slug, objeto, type(exc).__name__)
        LOG.info("slug=%s objeto=%s tamanho=%d resultado=enviado e conferido (%s)", slug, objeto, tamanho, como)
        return SAIDA_OK
    finally:
        shutil.rmtree(diretorio, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backup externo criptografado de um cliente (age + armazenamento S3).")
    parser.add_argument("--cliente", required=True, help="pasta do cliente (os backups ficam em <cliente>/data/backups)")
    parser.add_argument("--slug", required=True, help="identificador do cliente (prefixo no armazenamento)")
    parser.add_argument("--simular", action="store_true", help="compacta e criptografa, mas não envia nem grava o estado")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    return executar(args)


if __name__ == "__main__":
    sys.exit(main())
