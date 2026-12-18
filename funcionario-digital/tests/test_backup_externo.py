"""
scripts/backup_externo.py e scripts/restaurar_backup_externo.py: backup externo criptografado. SEM rede e SEM credenciais
reais: o cliente S3 é um dublê injetado no nível mais baixo (put_object) e as chaves do age, nos testes que usam o binário,
são geradas em tempo de execução. Sem o binário age na máquina, o teste do ciclo REAL é pulado com um aviso claro; os demais
usam um dublê de cifrar().
"""

import gzip
import hashlib
import logging
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.backup_externo as be
import scripts.restaurar_backup_externo as rest

RAIZ = Path(__file__).resolve().parents[1]
SLUG = "cli-a"
SEGREDO_DO_BANCO = "CONTEUDO-SECRETO-DO-BANCO"
ID_DA_CHAVE = "SENTINELA-ID-DE-ACESSO"
SEGREDO_DA_CHAVE = "SENTINELA-SEGREDO-DE-ACESSO"
DESTINATARIO = "age" + "1" + "q" * 58  # só tem a FORMA de uma chave pública (age1...); gerada aqui, não é uma chave real
CHAVE_PRIVADA_DE_MENTIRA = "AGE-SECRET-" + "KEY-1" + "Q" * 40  # montada em tempo de execução, com a FORMA de uma chave privada
AGORA = datetime(2026, 11, 21, 12, 0, 0, tzinfo=timezone.utc)

TEM_AGE = bool(shutil.which("age") and shutil.which("age-keygen"))
MOTIVO_DO_PULO = ("binário age/age-keygen NÃO encontrado no PATH: o teste do ciclo REAL cifrar, descriptografar, descompactar e "
                  "verificar foi PULADO (instale o pacote age para rodar); os demais testes usam um dublê de cifrar()")


# ---------------------------------------------------------------------------
# Dublês e ajudantes
# ---------------------------------------------------------------------------

class ErroDoCliente(Exception):
    """Imita o erro do cliente S3 (botocore): tem .response com o status HTTP; sem status = erro de rede."""

    def __init__(self, status=None, codigo=""):
        super().__init__("falha simulada")
        if status is not None:
            self.response = {"ResponseMetadata": {"HTTPStatusCode": status}, "Error": {"Code": codigo}}


class ClienteS3Falso:
    """Dublê no nível mais baixo: put_object. Não tem delete, list nem get: se o script usasse, o teste quebraria."""

    def __init__(self, roteiro=None, verificar_diretorio=None):
        self.roteiro = list(roteiro or [])
        self.chamadas = []
        self.corpos = []
        self.verificar_diretorio = verificar_diretorio

    def put_object(self, **kwargs):
        corpo = kwargs["Body"].read()
        self.corpos.append(corpo)
        self.chamadas.append({k: v for k, v in kwargs.items() if k != "Body"} | {"tamanho": len(corpo), "md5": hashlib.md5(corpo).hexdigest()})
        if self.verificar_diretorio:
            self.verificar_diretorio()
        item = self.roteiro.pop(0) if self.roteiro else None
        if isinstance(item, Exception):
            raise item
        etag = item if isinstance(item, str) else hashlib.md5(corpo).hexdigest()
        resposta = {"ResponseMetadata": {"HTTPStatusCode": 200}}
        if etag:
            resposta["ETag"] = f'"{etag}"'
        return resposta


def _config(tmp_path, **extra):
    base = {
        be.V_REGIAO: "regiao-de-teste", be.V_BUCKET: "bucket-de-teste", be.V_ACCESS_KEY_ID: ID_DA_CHAVE,
        be.V_SECRET_ACCESS_KEY: SEGREDO_DA_CHAVE, be.V_AGE_DESTINATARIO: DESTINATARIO,
        be.V_ESTADO: str(tmp_path / "estado" / "estado.json"),
    }
    return base | extra


def _criar_backup(cliente: Path, quando: datetime, nome_do_banco="funcionario_digital") -> Path:
    pasta = cliente / "data" / "backups"
    pasta.mkdir(parents=True, exist_ok=True)
    arquivo = pasta / f"backup_{nome_do_banco}_{quando:%Y%m%d_%H%M%S_%f}.db"
    con = sqlite3.connect(arquivo)
    con.execute("CREATE TABLE mensagens (id INTEGER PRIMARY KEY, texto TEXT)")
    con.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, nome TEXT)")
    con.executemany("INSERT INTO mensagens (texto) VALUES (?)", [(SEGREDO_DO_BANCO,), (SEGREDO_DO_BANCO,), ("outra",)])
    con.execute("INSERT INTO leads (nome) VALUES (?)", (SEGREDO_DO_BANCO,))
    con.commit()
    con.close()
    return arquivo


@pytest.fixture
def cliente(tmp_path):
    pasta = tmp_path / "clientes" / SLUG
    pasta.mkdir(parents=True)
    return pasta


@pytest.fixture(autouse=True)
def _dubles(monkeypatch, tmp_path):
    """Sem esperas reais e com um cifrar() falso (o ciclo com o age de verdade tem o seu próprio teste). O "home" vai
    para a pasta temporária: o estado padrão (~/.local/state/...) nunca é tocado pelos testes."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    esperas = []
    monkeypatch.setattr(be, "_esperar", esperas.append)

    def cifrar_falso(entrada, saida, destinatario):
        saida.write_bytes(b"CIFRADO-FALSO:" + Path(entrada).read_bytes())

    monkeypatch.setattr(be, "cifrar", cifrar_falso)
    monkeypatch.setattr(be, "ESPERAS_REGISTRADAS", esperas, raising=False)
    return esperas


def _rodar(cliente, ambiente, s3=None, agora=AGORA, simular=False, slug=SLUG):
    s3 = s3 if s3 is not None else ClienteS3Falso()
    codigo = be.executar(SimpleNamespace(cliente=str(cliente), slug=slug, simular=simular), ambiente=ambiente, agora=agora,
                         criar_cliente=lambda config: s3)
    return codigo, s3


# ---------------------------------------------------------------------------
# Escolha do backup e nome do objeto
# ---------------------------------------------------------------------------

def test_escolhe_o_backup_mais_recente_e_so_arquivos_da_aplicacao(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=50))
    recente = _criar_backup(cliente, AGORA - timedelta(hours=2))
    _criar_backup(cliente, AGORA - timedelta(hours=26))
    (recente.parent / (recente.name + ".tmp")).write_bytes(b"copia em andamento")  # a aplicação deixa .tmp durante a cópia
    (recente.parent / "anotacao.txt").write_text("nada a ver")
    (recente.parent / "backup_outro_20991231_235959_000000.db.bak").write_bytes(b"x")

    escolhido, criado = be.escolher_backup(cliente / "data" / "backups")

    assert escolhido == recente and criado == AGORA - timedelta(hours=2)


def test_so_o_backup_mais_recente_e_enviado_e_o_nome_do_objeto_tem_slug_e_carimbo(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=30))
    _criar_backup(cliente, datetime(2026, 11, 21, 9, 45, 12, 345678, tzinfo=timezone.utc))

    codigo, s3 = _rodar(cliente, _config(tmp_path))

    assert codigo == 0 and len(s3.chamadas) == 1
    chamada = s3.chamadas[0]
    assert chamada["Key"] == "cli-a/2026/11/cli-a_20261121T094512Z.db.gz.age" and chamada["Bucket"] == "bucket-de-teste"
    assert be.nome_do_objeto("x", datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-3)))) == "x/2026/01/x_20260102T060405Z.db.gz.age"


def test_a_pasta_dos_backups_e_data_backups_dentro_da_pasta_do_cliente(cliente, tmp_path):
    _criar_backup(tmp_path, AGORA - timedelta(hours=1))  # backup na pasta ERRADA (fora de <cliente>/data/backups)

    codigo, s3 = _rodar(cliente, _config(tmp_path))

    assert codigo == be.SAIDA_BACKUP and s3.chamadas == []


def test_o_envio_e_uma_unica_parte_com_content_md5_do_arquivo_cifrado(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    _, s3 = _rodar(cliente, _config(tmp_path))

    corpo = s3.corpos[0]
    assert corpo.startswith(b"CIFRADO-FALSO:") and len(s3.chamadas) == 1
    import base64
    assert s3.chamadas[0]["ContentMD5"] == base64.b64encode(hashlib.md5(corpo).digest()).decode()


# ---------------------------------------------------------------------------
# Idade do backup e reenvio
# ---------------------------------------------------------------------------

def test_recusa_backup_com_mais_de_26_horas_e_sai_com_codigo_diferente_de_zero(cliente, tmp_path, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=26, minutes=1))
    caplog.set_level(logging.INFO)

    codigo, s3 = _rodar(cliente, _config(tmp_path))

    assert codigo == be.SAIDA_BACKUP != 0 and s3.chamadas == []
    erros = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1 and "pode estar parada" in erros[0].getMessage() and SLUG in erros[0].getMessage()
    assert not (tmp_path / "estado" / "estado.json").exists()


def test_backup_de_ate_26_horas_ainda_e_enviado(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=25, minutes=59))

    codigo, s3 = _rodar(cliente, _config(tmp_path))

    assert codigo == 0 and len(s3.chamadas) == 1


def test_sem_nenhum_backup_sai_com_erro(cliente, tmp_path, caplog):
    codigo, s3 = _rodar(cliente, _config(tmp_path))

    assert codigo == be.SAIDA_BACKUP and s3.chamadas == []


def test_nao_reenvia_o_mesmo_arquivo(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    config = _config(tmp_path)

    codigo1, s3 = _rodar(cliente, config)
    codigo2, s3_depois = _rodar(cliente, config, agora=AGORA + timedelta(hours=1))

    assert (codigo1, codigo2) == (0, 0) and len(s3.chamadas) == 1 and s3_depois.chamadas == []


def test_um_backup_novo_e_enviado_depois_do_anterior(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    config = _config(tmp_path)
    _rodar(cliente, config)
    _criar_backup(cliente, AGORA + timedelta(hours=23))

    codigo, s3 = _rodar(cliente, config, agora=AGORA + timedelta(hours=24))

    assert codigo == 0 and len(s3.chamadas) == 1


def test_o_estado_so_e_gravado_depois_do_envio_conferido(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    config = _config(tmp_path)

    _rodar(cliente, config, ClienteS3Falso([ErroDoCliente(403, "AccessDenied")]))
    assert not Path(config[be.V_ESTADO]).exists()  # falhou: não marca como enviado

    codigo, s3 = _rodar(cliente, config)  # o próximo ciclo reenvia
    assert codigo == 0 and len(s3.chamadas) == 1 and Path(config[be.V_ESTADO]).exists()


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

def test_recusa_chave_privada_sem_repetir_o_valor(cliente, tmp_path, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    codigo, s3 = _rodar(cliente, _config(tmp_path, **{be.V_AGE_DESTINATARIO: CHAVE_PRIVADA_DE_MENTIRA}))

    assert codigo == be.SAIDA_CONFIGURACAO and s3.chamadas == []
    assert "PRIVADA" in caplog.text and CHAVE_PRIVADA_DE_MENTIRA not in caplog.text and "QQQQ" not in caplog.text


@pytest.mark.parametrize("valor", ["abc", "AGE1" + "q" * 58, "ssh-ed25519 AAAA", "agx1", "age1 com espaco", "age2" + "q" * 58])
def test_recusa_chave_sem_o_prefixo_age1_ou_malformada(cliente, tmp_path, caplog, valor):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    codigo, s3 = _rodar(cliente, _config(tmp_path, **{be.V_AGE_DESTINATARIO: valor}))

    assert codigo == be.SAIDA_CONFIGURACAO and s3.chamadas == []
    assert be.V_AGE_DESTINATARIO in caplog.text and valor not in caplog.text


def test_aceita_a_chave_publica_com_a_forma_age1_e_recusa_so_o_prefixo():
    be.validar_destinatario(DESTINATARIO)
    for invalido in ("age", "age1", ""):
        with pytest.raises(be.ErroDeConfiguracao):
            be.validar_destinatario(invalido)


def test_credenciais_ausentes_citam_so_os_nomes(cliente, tmp_path, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    ambiente = {be.V_REGIAO: "regiao-de-teste", be.V_ACCESS_KEY_ID: ID_DA_CHAVE, be.V_ESTADO: str(tmp_path / "e.json")}

    codigo, s3 = _rodar(cliente, ambiente)

    assert codigo == be.SAIDA_CONFIGURACAO and s3.chamadas == []
    for nome in (be.V_BUCKET, be.V_SECRET_ACCESS_KEY, be.V_AGE_DESTINATARIO):
        assert nome in caplog.text
    for nome_presente in (be.V_REGIAO, be.V_ACCESS_KEY_ID):
        assert nome_presente not in caplog.text.split("ausentes ou vazias:")[1]
    assert ID_DA_CHAVE not in caplog.text and "regiao-de-teste" not in caplog.text


def test_o_arquivo_de_ambiente_fora_do_repositorio_e_lido_e_o_caminho_nao_vai_ao_log(cliente, tmp_path, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    escondido = tmp_path / "segredos-do-operador" / "backup.env"
    escondido.parent.mkdir()
    escondido.write_text("# comentario\n" + "\n".join(f'{k}="{v}"' for k, v in _config(tmp_path).items()) + "\n", encoding="utf-8")
    caplog.set_level(logging.DEBUG)

    codigo, s3 = _rodar(cliente, {be.V_ENV: str(escondido)})

    assert codigo == 0 and len(s3.chamadas) == 1
    assert Path(_config(tmp_path)[be.V_ESTADO]).exists()  # o estado vem do arquivo de ambiente (não do padrão em ~/.local)
    assert "segredos-do-operador" not in caplog.text and "backup.env" not in caplog.text
    assert ID_DA_CHAVE not in caplog.text and SEGREDO_DA_CHAVE not in caplog.text


def test_o_arquivo_de_ambiente_dentro_do_repositorio_e_recusado(cliente, tmp_path, caplog):
    dentro = RAIZ / "backup-externo-teste.env"  # nunca é criado: a recusa vem antes de ler

    codigo, s3 = _rodar(cliente, {be.V_ENV: str(dentro)})

    assert codigo == be.SAIDA_CONFIGURACAO and "dentro do repositório" in caplog.text and not dentro.exists()


def test_o_arquivo_de_estado_dentro_do_repositorio_e_recusado(cliente, tmp_path, caplog):
    codigo, _ = _rodar(cliente, _config(tmp_path, **{be.V_ESTADO: str(RAIZ / "estado-externo.json")}))

    assert codigo == be.SAIDA_CONFIGURACAO and "dentro do repositório" in caplog.text


@pytest.mark.parametrize("slug", ["", "Cli A", "../x", "a/b", "A", "-x"])
def test_slug_invalido_e_recusado(cliente, tmp_path, slug):
    codigo, s3 = _rodar(cliente, _config(tmp_path), slug=slug)

    assert codigo == be.SAIDA_CONFIGURACAO and s3.chamadas == []


# ---------------------------------------------------------------------------
# Envio: tentativas e erros
# ---------------------------------------------------------------------------

def test_erro_4xx_e_definitivo_e_nao_repete(cliente, tmp_path, _dubles, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    codigo, s3 = _rodar(cliente, _config(tmp_path), ClienteS3Falso([ErroDoCliente(403, "AccessDenied")] * 3))

    assert codigo == be.SAIDA_ENVIO and len(s3.chamadas) == 1 and _dubles == []
    assert "HTTP 403" in caplog.text and "definitivo" in caplog.text


@pytest.mark.parametrize("erro", [ErroDoCliente(500, "InternalError"), ErroDoCliente(503, "SlowDown"), ErroDoCliente(None)],
                         ids=["500", "503", "rede"])
def test_erro_5xx_e_de_rede_repetem_tres_vezes_com_espera_crescente(cliente, tmp_path, _dubles, erro):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    codigo, s3 = _rodar(cliente, _config(tmp_path), ClienteS3Falso([erro] * 3))

    assert codigo == be.SAIDA_ENVIO and len(s3.chamadas) == 3
    assert _dubles == [2.0, 6.0] and _dubles == sorted(_dubles)  # esperas crescentes entre as 3 tentativas


def test_5xx_seguido_de_sucesso_conclui(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    codigo, s3 = _rodar(cliente, _config(tmp_path), ClienteS3Falso([ErroDoCliente(503, "SlowDown")]))

    assert codigo == 0 and len(s3.chamadas) == 2


def test_etag_diferente_do_md5_nao_conta_como_conferido(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    codigo, s3 = _rodar(cliente, _config(tmp_path), ClienteS3Falso(["0" * 32] * 3))

    assert codigo == be.SAIDA_ENVIO and len(s3.chamadas) == 3
    assert not Path(_config(tmp_path)[be.V_ESTADO]).exists()


@pytest.mark.parametrize("etag", ["", "abc-def-multipart", "n" * 40])
def test_sem_etag_de_md5_vale_o_content_md5_aceito_pelo_servidor(cliente, tmp_path, caplog, etag):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    caplog.set_level(logging.INFO)

    codigo, s3 = _rodar(cliente, _config(tmp_path), ClienteS3Falso([etag]))

    assert codigo == 0 and len(s3.chamadas) == 1 and "md5-aceito" in caplog.text


def test_resposta_que_nao_e_200_nao_conta(cliente, tmp_path):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    class Cliente204:
        chamadas = 0

        def put_object(self, **kw):
            Cliente204.chamadas += 1
            return {"ResponseMetadata": {"HTTPStatusCode": 204}}

    codigo, _ = _rodar(cliente, _config(tmp_path), Cliente204())

    assert codigo == be.SAIDA_ENVIO and Cliente204.chamadas == 3


def test_sem_o_boto3_instalado_a_falha_e_clara_e_sem_envio(cliente, tmp_path, monkeypatch, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    monkeypatch.setitem(sys.modules, "boto3", None)  # import boto3 passa a falhar

    codigo = be.executar(SimpleNamespace(cliente=str(cliente), slug=SLUG, simular=False), ambiente=_config(tmp_path), agora=AGORA)

    assert codigo == be.SAIDA_ENVIO and "ModuleNotFoundError" in caplog.text


# ---------------------------------------------------------------------------
# Temporários, apagamento e simulação
# ---------------------------------------------------------------------------

@pytest.fixture
def temporarios(monkeypatch):
    criados = []
    original = be.tempfile.mkdtemp

    def registra(*a, **k):
        criados.append(Path(original(*a, **k)))
        return str(criados[-1])

    monkeypatch.setattr(be.tempfile, "mkdtemp", registra)
    return criados


def test_temporarios_sao_removidos_em_sucesso_e_o_compactado_nao_cifrado_some_antes_do_envio(cliente, tmp_path, temporarios):
    _criar_backup(cliente, AGORA - timedelta(hours=1))

    def sem_compactado_em_claro():
        assert list(temporarios[0].glob("*.gz")) == [], "o compactado NÃO cifrado ficou em disco durante o envio"

    codigo, _ = _rodar(cliente, _config(tmp_path), ClienteS3Falso(verificar_diretorio=sem_compactado_em_claro))

    assert codigo == 0 and len(temporarios) == 1 and not temporarios[0].exists()


@pytest.mark.parametrize("cenario", ["cifrar_falha", "envio_4xx", "envio_5xx", "excecao_inesperada"])
def test_temporarios_sao_removidos_mesmo_em_erro(cliente, tmp_path, temporarios, monkeypatch, cenario):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    s3 = ClienteS3Falso([ErroDoCliente(403)] if cenario == "envio_4xx" else [ErroDoCliente(500)] * 3)
    if cenario == "cifrar_falha":
        monkeypatch.setattr(be, "cifrar", lambda *a: (_ for _ in ()).throw(be.ErroDePreparo("falha do age")))
    if cenario == "excecao_inesperada":
        monkeypatch.setattr(be, "md5_do_arquivo", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))

    try:
        codigo, _ = _rodar(cliente, _config(tmp_path), s3)
        assert codigo != 0
    except RuntimeError:
        pass  # uma exceção inesperada pode subir; o que importa é limpar

    assert len(temporarios) == 1 and not temporarios[0].exists()


def test_o_diretorio_temporario_e_privado(cliente, tmp_path, temporarios):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    modos = []
    ClienteS3Falso.verificar = None

    def anota_modo():
        modos.append(temporarios[0].stat().st_mode & 0o777)

    _rodar(cliente, _config(tmp_path), ClienteS3Falso(verificar_diretorio=anota_modo))

    if sys.platform != "win32":  # no Windows o modo POSIX não se aplica
        assert modos == [0o700]


def test_nada_e_apagado_no_destino_nem_localmente(cliente, tmp_path):
    arquivos = [_criar_backup(cliente, AGORA - timedelta(hours=h)) for h in (1, 30, 60)]
    antes = {a.name: hashlib.md5(a.read_bytes()).hexdigest() for a in arquivos}
    s3 = ClienteS3Falso()
    assert not any(hasattr(s3, nome) for nome in ("delete_object", "delete_objects", "list_objects_v2", "get_object"))

    codigo, _ = _rodar(cliente, _config(tmp_path), s3)

    depois = {a.name: hashlib.md5(a.read_bytes()).hexdigest() for a in (cliente / "data" / "backups").iterdir()}
    assert codigo == 0 and depois == antes  # nenhum backup local apagado ou alterado


def test_simular_nao_envia_nem_grava_estado_mas_cifra_e_limpa(cliente, tmp_path, temporarios, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    config = _config(tmp_path)
    caplog.set_level(logging.INFO)

    codigo, s3 = _rodar(cliente, config, simular=True)

    assert codigo == 0 and s3.chamadas == [] and not Path(config[be.V_ESTADO]).exists()
    assert "simulado" in caplog.text and "cli-a_20261121T" in caplog.text
    assert len(temporarios) == 1 and not temporarios[0].exists()


def test_simular_exige_o_age(cliente, tmp_path, monkeypatch):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    monkeypatch.undo()  # volta ao cifrar() de verdade
    monkeypatch.setattr(be.shutil, "which", lambda nome: None)

    codigo = be.executar(SimpleNamespace(cliente=str(cliente), slug=SLUG, simular=True), ambiente=_config(tmp_path), agora=AGORA)

    assert codigo == be.SAIDA_PREPARO


def test_o_age_e_chamado_com_a_chave_publica_e_sem_shell(monkeypatch, tmp_path):
    monkeypatch.undo()
    chamadas = []
    monkeypatch.setattr(be.shutil, "which", lambda nome: "/usr/bin/age")

    def falso(argumentos, **kwargs):
        chamadas.append((argumentos, kwargs))
        Path(argumentos[argumentos.index("-o") + 1]).write_bytes(b"x")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(be.subprocess, "run", falso)

    be.cifrar(tmp_path / "entrada.gz", tmp_path / "saida.age", DESTINATARIO)

    argumentos, kwargs = chamadas[0]
    assert argumentos == ["/usr/bin/age", "-r", DESTINATARIO, "-o", str(tmp_path / "saida.age"), str(tmp_path / "entrada.gz")]
    assert isinstance(argumentos, list) and not kwargs.get("shell")  # sem shell: o valor da chave nunca é interpretado


# ---------------------------------------------------------------------------
# Logs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cenario", ["sucesso", "4xx", "5xx", "chave_privada", "ausentes", "velho", "simulado"])
def test_nenhum_log_nem_saida_traz_credenciais_chaves_ou_conteudo(cliente, tmp_path, caplog, capsys, cenario):
    _criar_backup(cliente, AGORA - timedelta(hours=27 if cenario == "velho" else 1))
    config = _config(tmp_path)
    if cenario == "chave_privada":
        config[be.V_AGE_DESTINATARIO] = CHAVE_PRIVADA_DE_MENTIRA
    if cenario == "ausentes":
        del config[be.V_BUCKET]
    s3 = ClienteS3Falso({"4xx": [ErroDoCliente(403, "AccessDenied")], "5xx": [ErroDoCliente(500)] * 3}.get(cenario, []))
    caplog.set_level(logging.DEBUG)

    _rodar(cliente, config, s3, simular=(cenario == "simulado"))

    saida = caplog.text + capsys.readouterr().out + capsys.readouterr().err
    for proibido in (ID_DA_CHAVE, SEGREDO_DA_CHAVE, DESTINATARIO, CHAVE_PRIVADA_DE_MENTIRA, SEGREDO_DO_BANCO, "bucket-de-teste",
                     str(tmp_path / "estado")):
        assert proibido not in saida, proibido


def test_o_log_de_sucesso_traz_so_slug_objeto_tamanho_e_resultado(cliente, tmp_path, caplog):
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    caplog.set_level(logging.INFO)

    _rodar(cliente, _config(tmp_path))

    mensagem = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO][-1]
    assert mensagem.startswith(f"slug={SLUG} objeto={SLUG}/2026/11/") and "tamanho=" in mensagem and "resultado=enviado e conferido" in mensagem


# ---------------------------------------------------------------------------
# main (linha de comando) e imagem de produção
# ---------------------------------------------------------------------------

def test_a_linha_de_comando_exige_cliente_e_slug():
    for argv in ([], ["--slug", "x"], ["--cliente", "pasta"]):
        with pytest.raises(SystemExit) as saida:
            be.main(argv)
        assert saida.value.code == 2


def test_main_le_o_ambiente_do_processo_e_devolve_o_codigo(cliente, tmp_path, monkeypatch):
    monkeypatch.delenv(be.V_REGIAO, raising=False)
    for nome in be.VARIAVEIS_OBRIGATORIAS + (be.V_ENV,):
        monkeypatch.delenv(nome, raising=False)

    assert be.main(["--cliente", str(cliente), "--slug", SLUG]) == be.SAIDA_CONFIGURACAO


def test_as_dependencias_de_operacao_ficam_fora_da_imagem_de_producao():
    ops = (RAIZ / "requirements-ops.txt").read_text(encoding="utf-8")
    producao = (RAIZ / "requirements.txt").read_text(encoding="utf-8")
    dockerfile = (RAIZ / "Dockerfile").read_text(encoding="utf-8")
    ignorados = (RAIZ / ".dockerignore").read_text(encoding="utf-8").splitlines()

    assert any(l.startswith("boto3==") for l in ops.splitlines())
    assert "boto3" not in producao.lower() and "botocore" not in producao.lower() and "boto3" not in (RAIZ / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "requirements-ops" not in dockerfile
    for caminho in ("requirements-ops.txt", "scripts/backup_externo.py", "scripts/restaurar_backup_externo.py"):
        assert caminho in ignorados, f"{caminho} entraria na imagem"


def test_o_script_so_depende_da_biblioteca_padrao_e_do_boto3_tardio():
    codigo = (RAIZ / "scripts" / "backup_externo.py").read_text(encoding="utf-8")

    assert "from src" not in codigo and "import src" not in codigo and "sqlalchemy" not in codigo
    assert codigo.count("import boto3") == 1 and "def criar_cliente_s3" in codigo.split("import boto3")[0].rsplit("\n\n\n", 1)[-1]


# ---------------------------------------------------------------------------
# O restaurador (computador do operador)
# ---------------------------------------------------------------------------

def _objeto_falso(tmp_path, banco: Path, nome="cli-a_20261121T094512Z.db.gz.age") -> Path:
    """Um 'objeto .age' cujo conteúdo é o banco compactado: o descriptografar() falso devolve o compactado direto."""
    objeto = tmp_path / "baixados" / nome
    objeto.parent.mkdir(exist_ok=True)
    with gzip.open(objeto, "wb") as f:
        f.write(banco.read_bytes())
    return objeto


@pytest.fixture
def descriptografar_falso(monkeypatch):
    monkeypatch.setattr(rest, "descriptografar", lambda objeto, chave, destino: shutil.copyfile(objeto, destino))


def _chave_de_mentira(tmp_path) -> Path:
    arquivo = tmp_path / "chave-do-operador.txt"
    arquivo.write_text("conteudo qualquer: o descriptografar e falso neste teste\n")
    return arquivo


def test_o_restaurador_imprime_so_verificacao_tabelas_e_contagens(cliente, tmp_path, capsys, descriptografar_falso):
    banco = _criar_backup(cliente, AGORA - timedelta(hours=1))
    objeto = _objeto_falso(tmp_path, banco)
    saida = tmp_path / "restaurado"

    codigo = rest.main(["--objeto", str(objeto), "--chave-privada", str(_chave_de_mentira(tmp_path)), "--saida", str(saida)])

    texto = capsys.readouterr()
    assert codigo == 0
    assert "integrity_check): ok" in texto.out and "leads: 1 linha(s)" in texto.out and "mensagens: 3 linha(s)" in texto.out
    assert SEGREDO_DO_BANCO not in texto.out + texto.err and "outra" not in texto.out  # nunca o conteúdo
    assert (saida / "cli-a_20261121T094512Z.db").is_file() and not list(saida.glob("*.gz"))  # o intermediário não fica


def test_o_restaurador_abre_o_banco_somente_para_leitura(cliente, tmp_path):
    banco = _criar_backup(cliente, AGORA - timedelta(hours=1))
    antes = hashlib.md5(banco.read_bytes()).hexdigest()

    resultado, contagens = rest.verificar(banco)

    assert resultado == ["ok"] and dict(contagens) == {"leads": 1, "mensagens": 3}
    assert hashlib.md5(banco.read_bytes()).hexdigest() == antes
    con = sqlite3.connect(f"{banco.resolve().as_uri()}?mode=ro", uri=True)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("INSERT INTO leads (nome) VALUES ('x')")
    con.close()


def test_o_restaurador_recusa_saida_dentro_do_repositorio(cliente, tmp_path, capsys, descriptografar_falso):
    banco = _criar_backup(cliente, AGORA - timedelta(hours=1))
    objeto = _objeto_falso(tmp_path, banco)
    dentro = RAIZ / "restaurado-de-teste"

    codigo = rest.main(["--objeto", str(objeto), "--chave-privada", str(_chave_de_mentira(tmp_path)), "--saida", str(dentro)])

    assert codigo == rest.SAIDA_USO and "dentro do repositório" in capsys.readouterr().err
    assert not dentro.exists()  # nada foi criado


def test_o_restaurador_acusa_banco_corrompido(cliente, tmp_path, capsys, descriptografar_falso):
    objeto = tmp_path / "baixados" / "x.db.gz.age"
    objeto.parent.mkdir()
    with gzip.open(objeto, "wb") as f:
        f.write(b"SQLite format 3\x00" + b"\xff" * 200)  # cabeçalho de SQLite com lixo

    codigo = rest.main(["--objeto", str(objeto), "--chave-privada", str(_chave_de_mentira(tmp_path)), "--saida", str(tmp_path / "r")])

    assert codigo == rest.SAIDA_INTEGRIDADE and "FALHOU" in capsys.readouterr().out


def test_o_restaurador_falha_se_nao_descriptografa(cliente, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(rest, "descriptografar", lambda *a: (_ for _ in ()).throw(RuntimeError("chave errada ou arquivo corrompido")))
    objeto = tmp_path / "x.db.gz.age"
    objeto.write_bytes(b"qualquer")

    codigo = rest.main(["--objeto", str(objeto), "--chave-privada", str(_chave_de_mentira(tmp_path)), "--saida", str(tmp_path / "r")])

    assert codigo == rest.SAIDA_RESTAURACAO and "chave errada" in capsys.readouterr().err


@pytest.mark.parametrize("faltando", ["objeto", "chave"])
def test_o_restaurador_exige_os_arquivos(tmp_path, capsys, faltando):
    existente = tmp_path / "existe"
    existente.write_bytes(b"x")
    argv = ["--objeto", str(existente if faltando != "objeto" else tmp_path / "nao"),
            "--chave-privada", str(existente if faltando != "chave" else tmp_path / "nao"), "--saida", str(tmp_path / "r")]

    assert rest.main(argv) == rest.SAIDA_USO


def test_o_restaurador_nao_cita_a_chave_nem_imprime_o_caminho_dela(cliente, tmp_path, capsys, descriptografar_falso):
    banco = _criar_backup(cliente, AGORA - timedelta(hours=1))
    objeto = _objeto_falso(tmp_path, banco)
    chave = _chave_de_mentira(tmp_path)

    rest.main(["--objeto", str(objeto), "--chave-privada", str(chave), "--saida", str(tmp_path / "r")])

    saida = capsys.readouterr()
    assert chave.name not in saida.out + saida.err and str(chave.parent) not in saida.out + saida.err and "operador" not in saida.out + saida.err


# ---------------------------------------------------------------------------
# O ciclo REAL com o binário age (pulado, com aviso claro, se o age não existir)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not TEM_AGE, reason=MOTIVO_DO_PULO)
def test_ciclo_real_cifrar_enviar_descriptografar_descompactar_e_verificar(cliente, tmp_path, monkeypatch, capsys):
    monkeypatch.undo()  # cifrar() e descriptografar() de verdade, com o binário age
    monkeypatch.setattr(be, "_esperar", lambda s: None)
    chave = tmp_path / "chaves" / "operador.txt"  # par gerado AGORA, só para este teste; nada disto vai para o repositório
    chave.parent.mkdir()
    subprocess.run(["age-keygen", "-o", str(chave)], check=True, capture_output=True)
    publica = subprocess.run(["age-keygen", "-y", str(chave)], check=True, capture_output=True, text=True).stdout.strip()
    assert publica.startswith("age1")
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    s3 = ClienteS3Falso()

    codigo = be.executar(SimpleNamespace(cliente=str(cliente), slug=SLUG, simular=False),
                         ambiente=_config(tmp_path, **{be.V_AGE_DESTINATARIO: publica}), agora=AGORA, criar_cliente=lambda c: s3)

    assert codigo == 0 and len(s3.corpos) == 1
    assert SEGREDO_DO_BANCO.encode() not in s3.corpos[0] and b"SQLite format" not in s3.corpos[0]  # o que sobe é ilegível
    objeto = tmp_path / "baixados" / "cli-a_20261121T110000Z.db.gz.age"
    objeto.parent.mkdir()
    objeto.write_bytes(s3.corpos[0])

    codigo = rest.main(["--objeto", str(objeto), "--chave-privada", str(chave), "--saida", str(tmp_path / "restaurado")])

    saida = capsys.readouterr().out
    assert codigo == 0 and "integrity_check): ok" in saida and "mensagens: 3 linha(s)" in saida and SEGREDO_DO_BANCO not in saida


@pytest.mark.skipif(not TEM_AGE, reason=MOTIVO_DO_PULO)
def test_ciclo_real_com_a_chave_errada_nao_restaura(cliente, tmp_path, monkeypatch, capsys):
    monkeypatch.undo()
    monkeypatch.setattr(be, "_esperar", lambda s: None)
    certa, errada = tmp_path / "certa.txt", tmp_path / "errada.txt"
    for arquivo in (certa, errada):
        subprocess.run(["age-keygen", "-o", str(arquivo)], check=True, capture_output=True)
    publica = subprocess.run(["age-keygen", "-y", str(certa)], check=True, capture_output=True, text=True).stdout.strip()
    _criar_backup(cliente, AGORA - timedelta(hours=1))
    s3 = ClienteS3Falso()
    be.executar(SimpleNamespace(cliente=str(cliente), slug=SLUG, simular=False), ambiente=_config(tmp_path, **{be.V_AGE_DESTINATARIO: publica}),
                agora=AGORA, criar_cliente=lambda c: s3)
    objeto = tmp_path / "o.db.gz.age"
    objeto.write_bytes(s3.corpos[0])

    codigo = rest.main(["--objeto", str(objeto), "--chave-privada", str(errada), "--saida", str(tmp_path / "r")])

    assert codigo == rest.SAIDA_RESTAURACAO


def test_este_ambiente_diz_se_o_ciclo_real_roda_ou_foi_pulado():
    """Documenta qual caso ocorreu nesta máquina (aparece com `pytest -rs` e no resumo do commit)."""
    print("ciclo real com o age:", "EXECUTADO" if TEM_AGE else "PULADO (binário age ausente)")
    assert isinstance(TEM_AGE, bool)


# ---------------------------------------------------------------------------
# Documentação
# ---------------------------------------------------------------------------

def _secao_do_readme() -> str:
    texto = (RAIZ / "README.md").read_text(encoding="utf-8")
    return " ".join(texto.split("## Backup externo criptografado")[1].split("## HTTPS em produção")[0].split())


def test_o_readme_documenta_o_backup_externo_passo_a_passo_e_os_limites():
    secao = _secao_do_readme()

    for trecho in ("fora do container da aplicação", "não entra na imagem", "não apaga nada", "ciclo de vida", "[7] dias",
                   "acesso público bloqueado", "só **gravação**", "**leitura**", "age-keygen", "offline, em duas cópias",
                   "A perda da chave privada torna todos os backups ilegíveis", "systemd timer", "cron", "a cada quinzena",
                   "scripts/restaurar_backup_externo.py", "prefixo do cliente", "permissão de **exclusão**", "26 horas",
                   "O que este script NÃO confere", "<chave-publica-age>", "requirements-ops.txt", "Não testado com um provedor real"):
        assert trecho in secao, trecho


def test_a_documentacao_do_backup_nao_cita_provedores_nem_traz_chaves_de_exemplo():
    secao = _secao_do_readme().lower()

    for provedor in ("aws", "amazon", "backblaze", "wasabi", "digitalocean", "hetzner", "cloudflare", "oracle", "azure", "minio.io",
                     "contabo", "vultr", "linode", "scaleway", "ovh"):
        assert provedor not in secao, provedor
    assert "age1" in secao and "<chave-publica-age>" in secao
    import re
    assert not re.search(r"age1[0-9a-z]{20,}", secao)  # só o marcador, nunca uma chave de exemplo literal


def test_o_onboarding_cobre_o_backup_externo_a_restauracao_e_o_encerramento_do_contrato():
    onboarding = " ".join((RAIZ / "ONBOARDING_CLIENTE.md").read_text(encoding="utf-8").split())

    for trecho in ("Backup externo criptografado", "chave privada offline, em duas cópias", "restauração testada",
                   "eliminar o prefixo `<slug>/` do backup externo", "perdida, os backups externos ficam ilegíveis"):
        assert trecho in onboarding, trecho
