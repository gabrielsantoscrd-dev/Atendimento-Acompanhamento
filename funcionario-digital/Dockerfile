# Imagem do backend do Funcionário Digital.
# Leve o suficiente para rodar várias instâncias (uma por cliente) no mesmo
# servidor sem consumir muito recurso — não inclui WhatsApp/Postgres/Redis,
# que ficam na infraestrutura compartilhada (veja docker-compose.yml na raiz).

FROM python:3.12-slim

WORKDIR /app

# instala dependências primeiro (aproveita cache do Docker em rebuilds)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# usuário sem privilégios: o processo não roda como root
RUN groupadd --system --gid 1000 app \
    && useradd --system --uid 1000 --gid app --no-create-home app

COPY --chown=app:app . .

# a pasta data/ (banco de dados + base de conhecimento) é montada como volume
# por cliente — veja clientes/docker-compose.cliente.yml.example.
# Com bind mount (./data:/app/data), a pasta no host precisa ser gravável pelo
# uid 1000 (banco SQLite e backups).
RUN mkdir -p /app/data && chown app:app /app/data
VOLUME ["/app/data"]

USER app

EXPOSE 8000

# usa o python da própria imagem (sem curl) e a rota pública "/" da aplicação
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"]

# --proxy-headers só confia em quem estiver em FORWARDED_ALLOW_IPS (endereço do proxy
# reverso). Sem a variável, o valor fica vazio e nenhum proxy é considerado confiável.
CMD ["sh", "-c", "exec uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS-}\""]
