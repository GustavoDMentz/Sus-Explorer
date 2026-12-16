FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# A imagem oficial fixada por digest pode atrasar correções do Debian já publicadas
# (o Trivy do CI barra HIGH/CRITICAL com correção disponível). Os pacotes vêm do
# repositório Debian, com assinatura conferida pelo apt.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Exatamente o conjunto travado, conferido por hash: sem resolução livre no build.
COPY requirements-lock.txt ./requirements-lock.txt
RUN python -m pip install --no-cache-dir --require-hashes -r requirements-lock.txt \
    && useradd --system --uid 10001 --no-create-home app

COPY app.py ./app.py
COPY sus_explorer ./sus_explorer
COPY README.md ./README.md
COPY data/manifests ./data/manifests

USER app

EXPOSE 8501

CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
