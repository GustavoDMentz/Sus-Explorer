# Notas de versão

Cada versão diz o que muda e, em **Ação necessária**, o que quem já usa o sistema precisa fazer. A versão está em `sus_explorer/__init__.py`, aparece na barra lateral e no `python -m sus_explorer.diagnose`. Depois do merge na `master`, marque a versão com uma tag (`git tag v0.2.0 && git push origin v0.2.0`).

## 0.2.0

Correções da auditoria de engenharia de software (achados SW-xx).

**Ação necessária**
- Acrescente `SUS_CELL_KEY_SECRET` ao `.env` (32 ou mais caracteres aleatórios, `openssl rand -hex 32`). Sem ele, **todo** comando `docker compose` falha. Guarde o segredo junto dos backups.
- `docker compose up -d --build` aplica a migração 020, que remove as tabelas da fase PostgreSQL analítica se estiverem vazias.
- Reimporte as competências quando quiser os números reproduzíveis: a primeira reimportação muda cada contagem exibida em até ±2, uma única vez.

**Correções de resultados**
- Perguntas com intervalo de meses ("segundo semestre", "último trimestre", "de outubro a novembro") contam só o intervalo, e a resposta diz qual foi.
- Campo vazio passa a ser ausente: "homens" com o sexo no campo alternativo deixa de dar 0; a dose vazia não rejeita mais a linha; ausência aparece como "Não informado".
- Municípios são agrupados pelo código IBGE: homônimos de UFs diferentes não se somam.
- "Quais vacinas foram mais aplicadas" e "doses por estado" viram o ranking pedido em vez de serem recusadas.

**Novidades**
- Consulta por filtros na página Explorar, que funciona sem o modelo de linguagem.
- `scripts/acquire_month.sh ANO MES`: baixa, confere e importa uma competência inteira.
- `scripts/setup.sh`: prepara uma instalação nova.
- Aviso na aba Disponibilidade quando o arquivo oficial foi revisado depois da importação.
- Mensagens de serviço indisponível dizem o que fazer; diagnóstico da arquitetura atual.

**Operação e manutenção**
- Workers da ingestão morrem junto com o importador; a trava não fica presa.
- A integridade dos Parquets não é recalculada a cada reinício quando o arquivo não mudou.
- O identificador de cada registro é gravado uma vez só; partições novas ficam até ~45% menores, e as antigas continuam válidas.
- Tema claro fixo e página em pt-BR.
- Vocabulário único de estados e meses; `SUSExplorer.ask` dividido em fluxos; configuração documentada.
- Registro de decisões em `docs/adr/` e modelo de PR.

## 0.1.0

Estado da `master` em `62ad5f7` (16/12/2026), base da auditoria. Parquet + DuckDB, PostgreSQL para metadados e RAG, Ollama atrás do gateway, correções da auditoria de segurança.
