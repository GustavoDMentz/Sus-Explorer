# Registro de decisões de arquitetura (ADR)

Cada decisão que muda a forma de armazenar, adquirir, consultar ou apresentar os dados ganha um arquivo curto aqui, **antes** do merge. O objetivo é que a próxima pessoa saiba o que foi decidido, por quê, com que evidência e o que se perdeu.

## Quando escrever

- Trocar ou acrescentar um componente central (armazenamento, motor de consulta, modelo, fonte de dados).
- Remover uma funcionalidade ou um conjunto de testes.
- Mudar um contrato entre partes (plano de consulta, formato dos dados publicados, resposta ao usuário).

## Regras

1. **Evidência medida.** Uma troca motivada por desempenho ou custo traz um benchmark reproduzível, com hardware, volume de dados e repetições, guardado no PR.
2. **Motivação escrita.** Se não houver, o ADR diz "não registrada"; ninguém a deduz depois.
3. **O que se perde.** Funcionalidades e testes removidos são listados, com o substituto ou "sem substituto".
4. **Estado.** `proposta`, `aceita`, `substituída por ADR-nnnn` ou `revertida`.

Use [0000-modelo.md](0000-modelo.md).

## Índice

| ADR | Decisão | Estado |
|---|---|---|
| [0001](0001-postgresql-analitico.md) | PostgreSQL + pgvector como base analítica | substituída por 0002 |
| [0002](0002-parquet-duckdb.md) | Parquet local por ano/mês/UF consultado com DuckDB | aceita |
| [0003](0003-aquisicao-manual.md) | Remoção da aquisição automática dos dados oficiais | revista por 0006 |
| [0004](0004-modelo-nao-escreve-resposta.md) | O modelo não escreve texto exibido ao usuário | aceita |
| [0005](0005-consulta-sem-modelo.md) | Consulta por filtros sem modelo de linguagem | aceita |
| [0006](0006-aquisicao-assistida.md) | Aquisição assistida de uma competência, em serviço isolado | aceita |

As ADRs 0001 a 0003 foram escritas depois do fato, a partir do histórico do Git e dos PRs; onde o registro não diz o motivo, isso está escrito.
