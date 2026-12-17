# ADR-0001: PostgreSQL + pgvector como base analítica

- **Estado:** substituída por [ADR-0002](0002-parquet-duckdb.md)
- **Data:** 2026-11-14 (escrita depois do fato, em 2026-12-17)
- **PR:** #66 (reaplicação de `4b3c8e8`, revertido antes em `f301d3c`)

## Contexto

Até outubro de 2026 o sistema montava um cubo Parquet local a partir de um espelho de terceiros (R2 `healthbr-data`) e usava o Gemini.

## Decisão

Microdados de vacinação passam a ser carregados no PostgreSQL 17, com pgvector para o RAG e Ollama local no lugar do Gemini; os ZIPs oficiais do OpenDataSUS são ingeridos em streaming.

## Evidência

O PR registra o estado ("migração não concluída: 2 de 2.187 partições ingeridas") e diz não haver estimativa comprovada de armazenamento. **Nenhuma medição comparativa foi registrada.** Motivação da troca: não registrada.

## Consequências

- Ingestão a partir da fonte oficial, sem depender do espelho de terceiros.
- A carga nacional não chegou a ser concluída nessa arquitetura; 19 dias depois ela foi substituída (ADR-0002).
- As tabelas desta fase (`datasus_raw_records`, revisões, observações, `immunization_records`, `acquisition_jobs`) ficaram no esquema sem uso. A migração 020 as remove quando estão vazias; um banco com linhas dessa fase as mantém e recebe um aviso.
