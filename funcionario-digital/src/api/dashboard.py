"""
Dashboard do cliente — Versão Completa (Lucro + Barras Animadas + CSRF).
"""
import html
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import case
from sqlalchemy.orm import Session

from src.db.connection import get_db
from src.db.models import Atendimento, Contato, Lead, Receita
from src.tools.finance import (
    gerar_relatorio_semanal, gerar_fluxo_caixa_diario,
    categorizar_despesa, registrar_receita,
)
from src.modules.marketing.reports import relatorio_conversao_por_canal
from src.config.business_config import MOTIVO_CRISE, MOTIVO_EMERGENCIA, NOME_EMPRESA
from src.core import fuso
from src.core.auth import comparar_seguro, exigir_login

router = APIRouter()

# --- Funções Auxiliares (Sinalização e Gráficos) ---
def _sinal(cor: str, texto: str) -> str:
    return f'<span class="sinal"><i class="ponto ponto--{cor}"></i>{html.escape(str(texto))}</span>'

def _sinal_status_lead(status: str) -> str:
    mapa = {"convertido": ("teal", "convertido"), "qualificado": ("teal", "qualificado"), "novo": ("ambar", "novo"), "descartado": ("neutro", "descartado")}
    cor, texto = mapa.get(status, ("neutro", status))
    return _sinal(cor, texto)

def _sinal_taxa_conversao(taxa: float) -> str:
    pct = int(taxa * 100)
    cor = "teal" if taxa >= 0.5 else "ambar" if taxa >= 0.2 else "terra"
    return _sinal(cor, f"{pct}%")

def _grafico_linha_lucro_svg(fluxo: list[dict]) -> str:
    if not fluxo: return "<p class='vazio'>Sem dados suficientes ainda.</p>"
    
    valores = [d["saldo"] for d in fluxo]
    max_val = max(valores, default=1)
    min_val = min(valores, default=0)
    
    if min_val > 0: min_val = 0
    if max_val == min_val: max_val = min_val + 1
        
    amplitude = max_val - min_val
    largura, altura = 700, 200
    padding_x, padding_y = 65, 35
    h_util = altura - (2 * padding_y)
    
    def get_y(val):
        return altura - padding_y - ((val - min_val) / amplitude) * h_util

    y_zero = get_y(0)
    w_step = (largura - (2 * padding_x)) / max(len(fluxo) - 1, 1)
    
    points = []
    labels_svg = []
    grid_svg = []
    
    # Linhas de grade e escala de valores no eixo Y
    for val_ref in [min_val, (min_val + max_val)/2, max_val]:
        y_ref = get_y(val_ref)
        grid_svg.append(f'<line x1="{padding_x}" y1="{y_ref}" x2="{largura - padding_x}" y2="{y_ref}" stroke="var(--line)" stroke-dasharray="4" />')
        grid_svg.append(f'<text x="{padding_x - 10}" y="{y_ref + 4}" font-size="10" text-anchor="end" fill="var(--ink-soft)" font-family="monospace">R$ {val_ref:,.0f}</text>')

    for i, d in enumerate(fluxo):
        x = padding_x + i * w_step
        y = get_y(d["saldo"])
        points.append((x, y))
        
        # Rótulo de dia/data no eixo X embaixo de cada ponto
        labels_svg.append(f'<text x="{x}" y="{altura - 8}" font-size="11" text-anchor="middle" fill="var(--ink-soft)" font-family="monospace">{d["dia"]}</text>')
        
    path_d = f"M {points[0][0]} {points[0][1]}"
    for x, y in points[1:]:
        path_d += f" L {x} {y}"
        
    svg_points = "".join(f'<circle cx="{x}" cy="{y}" r="5" fill="var(--teal)" stroke="#fff" stroke-width="2"><title>{d["dia"]} - Lucro: R$ {d["saldo"]:,.2f}</title></circle>' for (x, y), d in zip(points, fluxo))
    
    return f'''
    <div style="background: var(--card); border: 1px solid var(--line); padding: 20px; margin-bottom: 20px;">
      <h4 style="margin: 0 0 4px; font-family: 'Space Grotesk', sans-serif; font-size: 15px; color: var(--ink);">Evolução do Lucro Diário (Entradas - Saídas)</h4>
      <p style="margin: 0 0 15px; font-size: 12px; color: var(--ink-soft);">Acompanhamento do saldo de lucro por dia</p>
      <svg viewBox="0 0 {largura} {altura}" width="100%" style="overflow: visible;">
        {"".join(grid_svg)}
        <line x1="{padding_x}" y1="{y_zero}" x2="{largura - padding_x}" y2="{y_zero}" stroke="var(--ink)" stroke-width="1" opacity="0.3" />
        <path d="{path_d}" fill="none" stroke="var(--teal)" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" />
        {svg_points}
        {"".join(labels_svg)}
      </svg>
    </div>
    '''

def _grafico_linha_lucro_svg(fluxo: list[dict]) -> str:
    if not fluxo: return "<p class='vazio'>Sem dados suficientes ainda.</p>"
    
    valores = [d["saldo"] for d in fluxo]
    max_val = max(valores, default=1)
    min_val = min(valores, default=0)
    
    if min_val > 0: min_val = 0
    if max_val == min_val: max_val = min_val + 1
        
    amplitude = max_val - min_val
    largura, altura = 700, 200
    padding_x, padding_y = 65, 35
    h_util = altura - (2 * padding_y)
    
    def get_y(val):
        return altura - padding_y - ((val - min_val) / amplitude) * h_util

    y_zero = get_y(0)
    w_step = (largura - (2 * padding_x)) / max(len(fluxo) - 1, 1)
    
    points = []
    labels_svg = []
    grid_svg = []
    
    for val_ref in [min_val, (min_val + max_val)/2, max_val]:
        y_ref = get_y(val_ref)
        grid_svg.append(f'<line x1="{padding_x}" y1="{y_ref}" x2="{largura - padding_x}" y2="{y_ref}" stroke="var(--line)" stroke-dasharray="4" />')
        grid_svg.append(f'<text x="{padding_x - 10}" y="{y_ref + 4}" font-size="10" text-anchor="end" fill="var(--ink-soft)" font-family="monospace">R$ {val_ref:,.0f}</text>')

    for i, d in enumerate(fluxo):
        x = padding_x + i * w_step
        y = get_y(d["saldo"])
        points.append((x, y))
        labels_svg.append(f'<text x="{x}" y="{altura - 8}" font-size="11" text-anchor="middle" fill="var(--ink-soft)" font-family="monospace">{d["dia"]}</text>')
        
    path_d = f"M {points[0][0]} {points[0][1]}"
    for x, y in points[1:]:
        path_d += f" L {x} {y}"
        
    svg_points = "".join(f'<circle cx="{x}" cy="{y}" r="5" fill="var(--teal)" stroke="#fff" stroke-width="2"><title>{d["dia"]} - Lucro: R$ {d["saldo"]:,.2f}</title></circle>' for (x, y), d in zip(points, fluxo))
    
    return f'''
    <div style="background: var(--card); border: 1px solid var(--line); padding: 20px; margin-bottom: 20px;">
      <h4 style="margin: 0 0 4px; font-family: 'Space Grotesk', sans-serif; font-size: 15px; color: var(--ink);">Evolução do Lucro Diário (Entradas - Saídas)</h4>
      <p style="margin: 0 0 15px; font-size: 12px; color: var(--ink-soft);">Acompanhamento do saldo de lucro por dia</p>
      <svg viewBox="0 0 {largura} {altura}" width="100%" style="overflow: visible;">
        {"".join(grid_svg)}
        <line x1="{padding_x}" y1="{y_zero}" x2="{largura - padding_x}" y2="{y_zero}" stroke="var(--ink)" stroke-width="1" opacity="0.3" />
        <path d="{path_d}" fill="none" stroke="var(--teal)" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" />
        {svg_points}
        {"".join(labels_svg)}
      </svg>
    </div>
    '''

def _grafico_barras_comparativo_svg(fluxo: list[dict]) -> str:
    if not fluxo: return "<p class='vazio'>Sem dados suficientes ainda.</p>"
    
    maior = max(max((d["entrada"] for d in fluxo), default=0), max((d["saida"] for d in fluxo), default=0), 1)
    if maior == 0: maior = 1
    
    largura, altura = 700, 220
    padding_x, padding_y = 65, 40
    h_util = altura - (2 * padding_y)
    w_col = (largura - (2 * padding_x)) / max(len(fluxo), 1)
    
    grid_svg = []
    for val_ref in [0, maior/2, maior]:
        y_ref = altura - padding_y - (val_ref / maior) * h_util
        grid_svg.append(f'<line x1="{padding_x}" y1="{y_ref}" x2="{largura - padding_x}" y2="{y_ref}" stroke="var(--line)" stroke-dasharray="4" />')
        grid_svg.append(f'<text x="{padding_x - 10}" y="{y_ref + 4}" font-size="10" text-anchor="end" fill="var(--ink-soft)" font-family="monospace">R$ {val_ref:,.0f}</text>')

    barras_svg = []
    for i, d in enumerate(fluxo):
        x_base = padding_x + (i * w_col) + (w_col / 2) - 26
        
        h_ent = (d["entrada"] / maior) * h_util
        h_sai = (d["saida"] / maior) * h_util
        
        y_ent = altura - padding_y - h_ent
        y_sai = altura - padding_y - h_sai
        
        txt_ent = f'R$ {d["entrada"]:.0f}' if d["entrada"] > 0 else ''
        txt_sai = f'R$ {d["saida"]:.0f}' if d["saida"] > 0 else ''
        
        barras_svg.append(f'''
            <g class="grupo-barra" style="animation: fadeInUp 0.8s cubic-bezier(0.16, 1, 0.3, 1) forwards; animation-delay: {i * 0.08}s; opacity: 0;">
                <!-- Barra de Entrada (Verde / Teal) -->
                <rect x="{x_base}" y="{y_ent}" width="22" height="{h_ent}" fill="var(--teal)" rx="3">
                    <title>Entrada ({d["dia"]}): R$ {d["entrada"]:,.2f}</title>
                </rect>
                {f'<text x="{x_base + 11}" y="{y_ent - 5}" font-size="8" text-anchor="middle" fill="var(--teal)" font-family="monospace" font-weight="bold">{txt_ent}</text>' if d["entrada"] > 0 else ''}
                
                <!-- Barra de Saída (Vermelho / Terra) -->
                <rect x="{x_base + 26}" y="{y_sai}" width="22" height="{h_sai}" fill="var(--terra)" rx="3">
                    <title>Saída ({d["dia"]}): R$ {d["saida"]:,.2f}</title>
                </rect>
                {f'<text x="{x_base + 37}" y="{y_sai - 5}" font-size="8" text-anchor="middle" fill="var(--terra)" font-family="monospace" font-weight="bold">{txt_sai}</text>' if d["saida"] > 0 else ''}
                
                <!-- Rótulo do dia no eixo X -->
                <text x="{x_base + 24}" y="{altura - 12}" font-size="11" text-anchor="middle" fill="var(--ink-soft)" font-family="monospace">{d["dia"]}</text>
            </g>
        ''')
        
    return f'''
    <div style="background: var(--card); border: 1px solid var(--line); padding: 20px;">
      <h4 style="margin: 0 0 4px; font-family: 'Space Grotesk', sans-serif; font-size: 15px; color: var(--ink);">Comparativo: Entradas vs Saídas</h4>
      <p style="margin: 0 0 15px; font-size: 12px; color: var(--ink-soft);">Valores detalhados por dia em cima das barras</p>
      <svg viewBox="0 0 {largura} {altura}" width="100%" style="overflow: visible;">
        <style>
          @keyframes fadeInUp {{
            from {{ opacity: 0; transform: translateY(12px); }}
            to {{ opacity: 1; transform: translateY(0); }}
          }}
          .grupo-barra {{ transform-origin: bottom; }}
        </style>
        {"".join(grid_svg)}
        <line x1="{padding_x}" y1="{altura - padding_y}" x2="{largura - padding_x}" y2="{altura - padding_y}" stroke="var(--ink)" stroke-width="1" opacity="0.3" />
        {"".join(barras_svg)}
      </svg>
      <div class="legenda-grafico" style="display: flex; gap: 20px; margin-top: 14px; font-size: 13px; font-weight: 500;">
        <span class="sinal"><i class="ponto ponto--teal"></i> Entrada (Receitas)</span>
        <span class="sinal"><i class="ponto ponto--terra"></i> Saída (Despesas)</span>
      </div>
    </div>
    '''
# --- Rota Principal ---
@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db), _usuario: str = Depends(exigir_login)):
    if "csrf_token" not in request.session:
        request.session["csrf_token"] = secrets.token_urlsafe(32)
    csrf_token = request.session["csrf_token"]

    relatorio = gerar_relatorio_semanal(db)
    fluxo_diario = gerar_fluxo_caixa_diario(db, dias=7)
    inicio = datetime.now(timezone.utc) - timedelta(days=7)

    # emergência e crise primeiro; dentro de cada grupo, os mais recentes
    urgentes = Atendimento.motivo.in_([MOTIVO_EMERGENCIA, MOTIVO_CRISE])
    escalados = db.query(Atendimento).filter(Atendimento.criado_em >= inicio, Atendimento.escalado_para_humano == True).order_by(case((urgentes, 0), else_=1), Atendimento.criado_em.desc()).limit(20).all()
    leads_recentes = db.query(Lead).filter(Lead.criado_em >= inicio).order_by(Lead.criado_em.desc()).limit(20).all()
    receitas_recentes = db.query(Receita).filter(Receita.criado_em >= inicio).order_by(Receita.criado_em.desc()).limit(20).all()
    conversao_canal = relatorio_conversao_por_canal(db, dias=30)["por_canal"]
    # contatos recentes: emergência e crise primeiro; dentro de cada grupo, o último contato mais recente
    contatos_recentes = db.query(Contato).order_by(
        case((Contato.assunto.in_(("emergencia", "crise")), 0), else_=1), Contato.ultimo_contato_em.desc()).limit(20).all()
    contatos_linhas = "".join(
        f"<tr><td>{html.escape(str(c.nome or '—'))}</td><td>{html.escape(str(c.assunto or '—'))}</td>"
        f"<td>{html.escape(str(c.situacao or '—'))}</td>"
        f"<td class='num'>{html.escape(fuso.formatar(c.ultimo_contato_em))}</td>"
        f"<td class='num'>{html.escape(str(c.conversas if c.conversas is not None else '—'))}</td></tr>"
        for c in contatos_recentes
    ) or "<tr><td colspan='5' class='vazio'>Nenhum contato ainda.</td></tr>"

    receitas_linhas = "".join(f"<tr><td>{html.escape(r.descricao_original[:40])}</td><td>{html.escape(r.categoria or '—')}</td><td>{_sinal('teal' if r.origem_lancamento == 'chat' else 'ambar', r.origem_lancamento)}</td><td class='num'>R$ {r.valor:,.2f}</td></tr>" for r in receitas_recentes) or "<tr><td colspan='4' class='vazio'>Nenhuma receita recente.</td></tr>"
    despesas_linhas = "".join(f"<tr><td>{html.escape(str(cat))}</td><td class='num'>R$ {valor:,.2f}</td></tr>" for cat, valor in relatorio["despesas_por_categoria"].items()) or "<tr><td colspan='2' class='vazio'>Nenhuma despesa recente.</td></tr>"
    leads_linhas = "".join(f"<tr><td>{html.escape(str(l.nome))}</td><td>{html.escape(str(l.contato))}</td><td>{_sinal_status_lead(l.status)}</td><td class='num'>{'—' if l.score_qualificacao is None else f'{l.score_qualificacao:.2f}'}</td></tr>" for l in leads_recentes) or "<tr><td colspan='4' class='vazio'>Nenhum lead recente.</td></tr>"
    escalados_linhas = "".join(f"<tr><td class='num'>{html.escape(fuso.formatar(a.criado_em))}</td><td>{html.escape(str(a.motivo or '—'))}</td><td>{html.escape(str(a.pergunta))}</td><td>{_sinal('terra', 'aguardando humano')}</td></tr>" for a in escalados) or "<tr><td colspan='4' class='vazio'>Nenhum atendimento escalado.</td></tr>"
    canal_linhas = "".join(f"<tr><td>{html.escape(str(canal))}</td><td class='num'>{d['total_leads']}</td><td class='num'>{d['convertidos']}</td><td>{_sinal_taxa_conversao(d['taxa_conversao'])}</td></tr>" for canal, d in conversao_canal.items()) or "<tr><td colspan='4' class='vazio'>Sem dados de canais.</td></tr>"

    saldo_cor = "teal" if relatorio["saldo"] >= 0 else "terra"
    rotulo_fuso = html.escape(fuso.rotulo_do_fuso())  # ex.: "horário de Brasília"; nos demais fusos, o nome do fuso
    agora_fmt = f"{fuso.agora().strftime('%d/%m/%Y às %H:%M')} ({rotulo_fuso})"

    return HTMLResponse(content=f"""
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>Painel de operação — {html.escape(NOME_EMPRESA)}</title>
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@700&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@500&display=swap" rel="stylesheet">
<style>
  :root {{ --ink: #1B2430; --ink-soft: #5B6470; --paper: #F1F3ED; --card: #FFFFFF; --line: #DCE1D8; --ambar: #E8A33D; --teal: #2F7864; --terra: #C1503F; --neutro: #9AA3A6; }}
  body {{ margin: 0; background: var(--paper); color: var(--ink); font-family: 'IBM Plex Sans', sans-serif; }}
  .wrap {{ max-width: 1040px; margin: 0 auto; padding: 28px 20px; }}
  .topo {{ display: flex; justify-content: space-between; border-bottom: 2px solid var(--ink); padding-bottom: 16px; margin-bottom: 28px; }}
  .topo h1 {{ margin: 0; font-family: 'Space Grotesk', sans-serif; font-size: 22px; }}
  .ladrilhos {{ display: flex; gap: 1px; background: var(--line); border: 1px solid var(--line); margin-bottom: 40px; }}
  .ladrilho {{ background: var(--card); padding: 18px; flex: 1; border-top: 3px solid var(--borda, var(--teal)); }}
  .ladrilho .valor {{ font-family: 'IBM Plex Mono', monospace; font-size: 28px; font-weight: 600; }}
  .ladrilho .label {{ font-size: 12px; color: var(--ink-soft); margin-top: 4px; text-transform: uppercase; letter-spacing: .05em; }}
  .secao {{ margin-bottom: 36px; }}
  .secao h3 {{ font-family: 'Space Grotesk', sans-serif; font-size: 16px; margin-bottom: 12px; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--card); border: 1px solid var(--line); }}
  th, td {{ padding: 10px 14px; border-bottom: 1px solid var(--line); font-size: 13px; text-align: left; }}
  .num {{ font-family: 'IBM Plex Mono', monospace; text-align: right; }}
  .vazio {{ color: var(--ink-soft); text-align: center; font-style: italic; }}
  .form-lancamento {{ background: var(--card); padding: 20px; border: 1px solid var(--line); display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  .form-lancamento select, .form-lancamento input {{ padding: 10px; border: 1px solid var(--line); font-family: 'IBM Plex Sans', sans-serif; font-size: 14px; background: var(--paper); color: var(--ink); }}
  .form-lancamento button {{ grid-column: 1/-1; padding: 12px; background: var(--ink); color: white; border: none; font-weight: 600; cursor: pointer; }}
  .form-lancamento button:hover {{ background: var(--teal); }}
  .sinal {{ display: inline-flex; align-items: center; gap: 6px; }}
  .ponto {{ width: 8px; height: 8px; border-radius: 50%; display: inline-block; }}
  .ponto--teal {{ background: var(--teal); }} .ponto--terra {{ background: var(--terra); }} .ponto--ambar {{ background: var(--ambar); }} .ponto--neutro {{ background: var(--neutro); }}
  .rodape {{ font-size: 12px; color: var(--ink-soft); border-top: 1px solid var(--line); padding-top: 16px; margin-top: 40px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="topo">
    <h1>{html.escape(NOME_EMPRESA)}</h1>
    <div><a href="/logout" style="color: var(--terra); text-decoration: none; font-weight: 500;">sair</a></div>
  </div>
  <div class="ladrilhos">
    <div class="ladrilho" style="--borda: var(--{saldo_cor})"><div class="valor">R$ {relatorio['saldo']:,.2f}</div><div class="label">Saldo da semana</div></div>
    <div class="ladrilho"><div class="valor">{relatorio['total_atendimentos']}</div><div class="label">Atendimentos</div></div>
    <div class="ladrilho"><div class="valor">{int(relatorio['taxa_resolucao_automatica']*100)}%</div><div class="label">Resolvidos auto</div></div>
    <div class="ladrilho"><div class="valor">{relatorio['leads_qualificados']}</div><div class="label">Leads qualificados</div></div>
  </div>
  
  <div class="secao">
    <h3>Análise de Caixa</h3>
    {_grafico_linha_lucro_svg(fluxo_diario)}
    {_grafico_barras_comparativo_svg(fluxo_diario)}
  </div>

  <div class="secao">
    <h3>Lançamento Manual</h3>
    <form class="form-lancamento" method="post" action="/financeiro/lancamento-manual">
      <input type="hidden" name="csrf_token" value="{csrf_token}">
      <select name="tipo"><option value="entrada">Entrada</option><option value="saida">Saída</option></select>
      <input name="valor" type="number" step="0.01" placeholder="Valor R$" required>
      <input name="categoria" placeholder="Categoria" required>
      <input name="descricao" placeholder="Descrição" required style="grid-column: 1/-1">
      <button type="submit">Registrar Lançamento</button>
    </form>
  </div>

  <div class="secao"><h3>Receitas Recentes</h3><table><tr><th>Descrição</th><th>Categoria</th><th>Origem</th><th class="num">Valor</th></tr>{receitas_linhas}</table></div>
  <div class="secao"><h3>Despesas por Categoria</h3><table><tr><th>Categoria</th><th class="num">Total</th></tr>{despesas_linhas}</table></div>
  <div class="secao"><h3>Leads Recentes</h3><table><tr><th>Nome</th><th>Contato</th><th>Status</th><th class="num">Score</th></tr>{leads_linhas}</table></div>
  <div class="secao"><h3>Contatos recentes</h3><table><tr><th>Nome</th><th>Último assunto</th><th>Situação</th><th class="num">Último contato</th><th class="num">Conversas</th></tr>{contatos_linhas}</table></div>
  <div class="secao"><h3>Atendimentos Escalados para Humano</h3><table><tr><th>Data/Hora ({rotulo_fuso})</th><th>Motivo</th><th>Pergunta</th><th>Status</th></tr>{escalados_linhas}</table></div>
  <div class="secao"><h3>Conversão por Canal (30 dias)</h3><table><tr><th>Canal</th><th class="num">Leads</th><th class="num">Convertidos</th><th>Taxa</th></tr>{canal_linhas}</table></div>

  <div class="rodape">Atualizado em {agora_fmt}</div>
</div>
</body>
</html>
""")

@router.post("/financeiro/lancamento-manual")
def lancamento_manual(
    request: Request,
    csrf_token: str = Form(...),
    tipo: str = Form(...),
    valor: float = Form(...),
    categoria: str = Form(...),
    descricao: str = Form(...),
    db: Session = Depends(get_db),
    _usuario: str = Depends(exigir_login)
):
    session_token = request.session.get("csrf_token")
    if not session_token or not comparar_seguro(csrf_token, session_token):
        return HTMLResponse("Token CSRF inválido ou expirado.", status_code=403)

    dados = {"descricao_original": descricao, "categoria": categoria, "valor": valor, "confianca_categorizacao": 1.0}
    if tipo == "entrada": registrar_receita(db, dados, origem_lancamento="manual")
    else: categorizar_despesa(db, dados, origem_lancamento="manual")
    return RedirectResponse(url="/dashboard", status_code=303)