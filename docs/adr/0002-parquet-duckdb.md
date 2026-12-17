# ADR-0002: Parquet local por ano/mês/UF consultado com DuckDB

- **Estado:** aceita
- **Data:** 2026-12-03 (escrita depois do fato, em 2026-12-17)
- **PR:** #102

## Contexto

A carga dos microdados no PostgreSQL (ADR-0001) não foi concluída.

## Decisão

Os microdados são publicados em Parquet particionado por `ano/mes/uf`, com publicação atômica e registro `SUCCESS` no PostgreSQL; as consultas quantitativas rodam no DuckDB sobre os arquivos publicados. O PostgreSQL fica com metadados, proveniência, histórico e RAG.

## Evidência

O PR incluiu ferramentas de benchmark, mas nenhum resultado foi guardado, e elas foram removidas no #103. Motivação da troca: não registrada no PR.

Medição posterior, com dados sintéticos (900 mil registros de uma UF, i5-7400 com 4 núcleos, 8 GB, HD): ingestão de 13 a 19 mil linhas/s com pico de ~0,5 GB de RAM; consultas estaduais de 0,04 a 0,2 s. A escala nacional (~2,3 bilhões de registros no histórico, 80–130 GB de Parquet) é **estimada**, não medida.

## Consequências

- Consultas estaduais rápidas num computador pessoal; publicação atômica sobrevive a queda no meio da ingestão.
- Consultas nacionais de um ano inteiro, sem cache, ficam perto do limite de 60 s nesse computador (estimado).
- Os dados ficam inteiramente no disco de quem usa: o backup do PostgreSQL não cobre os Parquets.
- Toda coluna é gravada como texto; campos vazios precisam ser tratados como ausentes nas consultas.
